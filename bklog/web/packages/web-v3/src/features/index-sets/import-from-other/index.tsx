/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */


import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';
import { assertValidForm } from '@/shared/ui/form/validate';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Button as TButton, RadioGroup as TRadioGroup, Radio as TRadio } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { defineComponent, ref, watch, computed } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import { base64Decode } from '@/shared/lib/util';
import useLocale from '@/shared/composables/use-locale';
import { renderDropdownListSkeleton } from '@/shared/ui/loading/list-skeleton';




import './index.scss';

interface IndexSet {
  name: string;
  id: string;
}

export default defineComponent({
  emits: ["show-change","showChange","success"],

  name: 'OtherImport',
  props: {
    isShow: {
      type: Boolean,
      default: false,
    },
  },
  setup(props, { emit }) {
    const { t } = useLocale();
    const store = useApplicationStore();

    const formRef = ref(null);
    const indexSetList = ref<IndexSet[]>([]);
    const isShow = ref(false);
    const confirmLoading = ref(false);
    const indexSetLoading = ref(false);
    const indexSetFailed = ref(false);
    let indexSetRequestId = 0;
    const indexSetData = ref({
      index_set_id: '',
      export_type: 'replace',
    });
    const indexSetRules = {
      index_set_id: [
        {
          validator: (value: string) => !!value,
          message: t('不能为空'),
          trigger: 'blur',
        },
      ],
    };

    const configId = computed(() => store.indexSetFieldConfig.clean_config?.extra.collector_config_id);

    let rulesList: Record<string, any>[] = [];

    watch(
      () => props.isShow,
      () => {
        isShow.value = props.isShow;
      },
      {
        immediate: true,
      },
    );

    const base64ToRuleArr = (str: string) => {
      if (!str) {
        return [];
      }

      try {
        const ruleList = JSON.parse(base64Decode(str));
        const ruleNewList = ruleList.reduce((pre: unknown[], cur: string, index: unknown) => {
          const itemObj = {} as any;
          const matchVal = cur.match(/:(.*)/);
          const key = cur.substring(0, matchVal.index);
          itemObj[key] = matchVal[1];
          itemObj.__Index__ = index;
          pre.push(itemObj);
          return pre;
        }, []);
        return ruleNewList;
      } catch {
        return [];
      }
    };

    const requestIndexSetList = () => {
      const requestId = ++indexSetRequestId;
      indexSetLoading.value = true;
      indexSetFailed.value = false;
      ServicesInstance.retrieve.getIndexSetList({
          query: {
            space_uid: store.spaceUid,
          },
        })
        .then(res => {
          if (requestId === indexSetRequestId) {
            const list: IndexSet[] = [];
            for (const item of res.data ?? []) {
              if (
                item.permission?.[authorityMap.SEARCH_LOG_AUTH] &&
                item.tags.map((newItem: { tag_id: any; }) => newItem.tag_id).includes(8)
              ) {
                list.push({
                  name: item.index_set_name,
                  id: item.index_set_id,
                });
              }
            }
            indexSetList.value = list;
          }
        })
        .catch(() => {
          if (requestId === indexSetRequestId) indexSetFailed.value = true;
        })
        .finally(() => {
          if (requestId === indexSetRequestId) indexSetLoading.value = false;
        });
    };

    watch(isShow, (visible, _previous, onCleanup) => {
      if (visible) {
        onCleanup(() => { indexSetRequestId += 1; });
        requestIndexSetList();
      } else {
        indexSetData.value.index_set_id = '';
        indexSetData.value.export_type = 'replace';
        indexSetList.value = [];
      }
    }, { immediate: true });

    const handleOpenToggle = (visible: boolean) => {
      isShow.value = visible;
      emit('show-change', visible);
    };

    const getClusterConfig = (indexSetID: string) => {
      try {
        const params = { index_set_id: indexSetID };
        const data = { collector_config_id: configId.value };
        return ServicesInstance.logClustering.getConfig({ params, data });
      } catch (e) {
        console.warn(e);
      }
    };

    const mergeAndDeduplicate = (arr1: number[], arr2: number[]) => {
      // 合并两个数组
      const combinedArray = [...arr1, ...arr2];
      // 创建一个集合用于去重
      const uniqueSet = new Set();
      // 结果数组
      const resultArray: any[] = [];
      for (const item of combinedArray) {
        // 将对象转换为字符串进行比较，忽略 __Index__
        const key = Object.entries(item)
          .filter(([k]) => k !== '__Index__')
          .map(([k, v]) => `${k}:${v}`)
          .sort()
          .join('|');

        if (!uniqueSet.has(key)) {
          // 如果集合中没有该字符串，则添加到结果数组和集合中
          uniqueSet.add(key);
          resultArray.push(item);
        }
      }
      return resultArray;
    };

    const handleConfirm = () => {
      assertValidForm(formRef.value)
        .then(async () => {
          confirmLoading.value = true;
          const { index_set_id, export_type: exportType } = indexSetData.value;
          const res = await getClusterConfig(index_set_id);
          const importRuleArr = base64ToRuleArr(res.data.predefined_varibles);
          rulesList = exportType === 'replace' ? importRuleArr : mergeAndDeduplicate(importRuleArr, rulesList);
          isShow.value = false;
          emit('success', rulesList);
        })
        .catch((e: unknown) => console.error(e))
        .finally(() => {
          confirmLoading.value = false;
        });
    };

    return () => (
      <t-dialog
        closeOnOverlayClick={false}
        closeOnEscKeydown={true}
        dialogClassName={'add-rule'}
        width={640}
        footer={true}
        attach={'body'}
        visible={isShow.value}
        header={t('其他索引集导入')}
        onClose={() => { (handleOpenToggle)(false); }}
        confirmLoading={confirmLoading.value || isDialogConfirming(handleConfirm)}
        onConfirm={() => !confirmLoading.value && runDialogConfirmation(handleConfirm)}
      >
        <t-form required-mark-position='right'
          ref={formRef}
          label-width={90}
          {...{
            ...{
              data: indexSetData.value,
              rules: indexSetRules,
            },
          }}
        >
          <t-form-item
            label={t('选择索引集')}
            name='index_set_id'
            required-mark
          >
            <t-select
              popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
              style='width: 100%'
              v-slots={{
                default: () => indexSetList.value.map(option => (
                  <t-option
                    value={option.id}
                    key={option.id}
                    label={String(option.name ?? option.id ?? '')}
                  />
                )),
                empty: () => {
                  if (indexSetLoading.value) return renderDropdownListSkeleton();
                  if (indexSetFailed.value) {
                    return (
                      <TButton variant='text' theme='primary' onClick={requestIndexSetList}>
                        {t('刷新')}
                      </TButton>
                    );
                  }
                  return t('暂无数据');
                },
              }}
              clearable={false}
              value={indexSetData.value.index_set_id}
              filterable
              onChange={(value: string) => (indexSetData.value.index_set_id = value)}
            />
          </t-form-item>
          <t-form-item
            class='bk-form-control'
            label={t('导入模式')}
            required-mark
          >
            <TRadioGroup
              value={indexSetData.value.export_type}
              onChange={(value) => { if (typeof value === 'string') ((value: string) => (indexSetData.value.export_type = value))(value); }}
            >
              <TRadio value='replace'> {t('替换')} </TRadio>
              <TRadio value='assign'> {t('补齐')} </TRadio>
            </TRadioGroup>
          </t-form-item>
        </t-form>
      </t-dialog>
    );
  },
});
