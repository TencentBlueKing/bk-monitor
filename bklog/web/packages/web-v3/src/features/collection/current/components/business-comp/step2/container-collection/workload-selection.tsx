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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, reactive, watch, computed, onMounted, onUnmounted, type PropType } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import type { IContainerConfigItem } from '../../../../type';

import './workload-selection.scss';

export default defineComponent({
  name: 'WorkloadSelection',
  props: {
    conItem: {
      type: Object as PropType<IContainerConfigItem>,
      required: true,
    },
    container: {
      type: Object as PropType<IContainerConfigItem['container']>,
      required: true,
    },
    bcsClusterId: {
      type: String,
      required: true,
    },
  },
  emits: ['update'],
  setup(props, { emit }) {
    const { t } = useLocale();
    const store = useApplicationStore();
    const formData = reactive({
      workload_type: '',
      workload_name: '',
      container_name: '',
    });
    const nameListLoading = ref(false);
    const typeList = ref<IContainerConfigItem['typeList']>([]);

    const timer = ref<(NodeJS.Timeout) | null>(null);
    const isOptionOpen = ref(false);
    const nameCannotClick = ref(false);
    const nameList = ref<Array<{ id: string; name: string }>>([]);
    let nameRequestId = 0;
    let isUnmounted = false;
    // const placeHolderStr = ref(`${t('请输入应用名称')}, ${t('支持正则匹配')}`);

    const bkBizId = computed(() => store.bkBizId);

    const typeListIDStrList = computed(() => typeList.value.map(item => item.id));

    // 初始化表单数据
    Object.assign(formData, props.container);

    onMounted(() => {
      getWorkLoadTypeList();
    });
    onUnmounted(() => {
      isUnmounted = true;
      nameRequestId += 1;
      clearTimeout(timer.value);
    });

    // 监听工作负载类型变化
    watch(
      () => formData.workload_type,
      (val: string) => {
        nameRequestId += 1;
        nameList.value = [];
        nameListLoading.value = false;
        nameCannotClick.value = false;
        if (val) {
          getWorkLoadNameList();
        }
      },
    );

    // 监听命名空间变化
    watch(
      [
        () => props.conItem.noQuestParams.namespaceStr,
        () => props.conItem.noQuestParams.namespacesExclude,
        () => props.bcsClusterId,
        () => bkBizId.value,
      ],
      () => {
        nameRequestId += 1;
        nameList.value = [];
        nameListLoading.value = false;
        nameCannotClick.value = false;
        if (timer.value) {
          clearTimeout(timer.value);
        }
        timer.value = setTimeout(() => {
          getWorkLoadNameList();
        }, 1000);
      },
      { immediate: true },
    );

    // 监听表单数据变化，同步到父组件
    watch(
      formData,
      val => {
        emit('update', val);
      },
      { deep: true },
    );

    // 获取工作负载类型列表
    const getWorkLoadTypeList = async () => {
      try {
        const res = await ServicesInstance.container.getWorkLoadType();
        if (!isUnmounted && res.code === 0) {
          typeList.value = res.data.map((item: string) => ({ id: item, name: item }));
          // 编辑态：typeList 加载完成后，如果已有 workload_type，主动请求名称列表
          if (formData.workload_type) {
            getWorkLoadNameList();
          }
        }
      } catch (err) {
        console.log(err);
      }
    };

    // 获取工作负载名称列表
    const getWorkLoadNameList = () => {
      if (!typeListIDStrList.value.includes(formData.workload_type)) {
        return;
      }
      nameListLoading.value = true;
      nameRequestId += 1;
      const requestId = nameRequestId;
      nameList.value = [];

      nameCannotClick.value = true;
      const { namespaceStr, namespacesExclude } = props.conItem.noQuestParams;
      const namespaceKey = namespacesExclude === '!=' ? 'namespaces_exclude' : 'namespace';
      const query = {
        type: formData.workload_type,
        bk_biz_id: bkBizId.value,
        [namespaceKey]: namespaceStr === '*' ? undefined : namespaceStr,
        bcs_cluster_id: props.bcsClusterId,
      };

      ServicesInstance.container.getWorkLoadName({ query })
        .then(res => {
          if (requestId === nameRequestId && res.code === 0) {
            nameList.value = res.data.map((item: unknown) => ({ id: item, name: item }));
          }
        })
        .catch(err => {
          console.log(err);
        })
        .finally(() => {
          if (requestId === nameRequestId) {
            nameCannotClick.value = false;
            nameListLoading.value = false;
          }
        });
    };

    return () => (
      <div class='workload-selection-box'>
        <div class='flex-space-box'>
          <span class='space-item-label'>{t('应用类型')}</span>
          <t-select
            popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
            class='workload-type-select'
            value={formData.workload_type}
            creatable
            clearable
            filterable
            onChange={(val: string) => {
              formData.workload_type = val;
            }}
          >
            {() => typeList.value.map((option, index) => (
              <t-option
                value={option.id}
                key={index}
                class='space-type-select'
                label={String(option.name ?? option.id ?? '')}
              />
            ))}
          </t-select>
        </div>

        <div class='flex-space-item'>
          <span class='space-item-label'>{t('应用名称')}</span>
          <t-select
            clearable
            popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
            class={[
              'workload-name-select',
              formData.workload_name ? 'application' : '',
              nameCannotClick.value ? 'no-click' : '',
            ].join(' ')}
            disabled={nameCannotClick.value}
            loading={nameListLoading.value}
            // placeholder={placeHolderStr.value}
            value={formData.workload_name}
            creatable={!nameListLoading.value}
            filterable
            onPopupVisibleChange={(status: boolean) => {
              isOptionOpen.value = status;
            }}
            onChange={(val: string) => {
              formData.workload_name = val;
            }}
            onClear={() => {
              formData.workload_name = '';
            }}
          >
            {() => nameList.value.map((option, index) => (
              <t-option
                value={option.id}
                key={`${option.name}_${index}`}
                label={String(option.name ?? option.id ?? '')}
              />
            ))}
          </t-select>
          {/* <span class={['bk-icon', 'icon-angle-down', isOptionOpen.value ? 'angle-rotate' : ''].join(' ')} /> */}
        </div>
      </div>
    );
  },
});
