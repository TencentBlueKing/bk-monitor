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


import { assertValidForm } from '@/shared/ui/form/validate';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Alert as TAlert } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { computed, defineComponent, ref, watch } from 'vue';
import useLocale from '@/shared/composables/use-locale';


import FilterRule from '@/features/collection/filter-rule/index';
import PreviewResult from './preview-result/index';

import './index.scss';

export default defineComponent({
  emits: ["success","close"],

  name: 'QuickOpenCluster',
  components: {
    FilterRule,
    PreviewResult,
  },
  props: {
    isShow: {
      type: Boolean,
      default: false,
    },
    indexSetId: {
      type: String,
      default: '',
    },
    totalFields: {
      type: Array<any>,
      required: true,
    },
  },
  setup(props, { emit }) {
    const initFormData = {
      clustering_fields: '',
      filter_rules: [] as any[],
    };
    let isInit = false;

    const formRules = {
      clustering_fields: [
        {
          required: true,
          trigger: 'blur',
        },
      ],
    };

    const { t } = useLocale();
    const store = useApplicationStore();

    const previewResultRef = ref();
    const quickClusterFromRef = ref();
    const filterRuleRef = ref();
    const isShowDialog = ref(false);
    const confirmLoading = ref(false);
    const isPreviewed = ref(false);
    const isConfigChanged = ref(false);
    const isRecordEmpty = ref(false);
    const formData = ref(structuredClone(initFormData));

    const clusterField = computed(() =>
      props.totalFields
        .filter(item => item.is_analyzed)
        .map(el => {
          const { field_name: id, field_alias: alias } = el;
          return { id, name: alias ? `${id}(${alias})` : id };
        }),
    );

    watch(
      () => props.isShow,
      () => {
        isShowDialog.value = props.isShow;
      },
      {
        immediate: true,
      },
    );

    watch(
      formData,
      () => {
        if (isInit) {
          isInit = false;
          return;
        }
        isConfigChanged.value = true;
        handleSetPreviewWarn();
      },
      { deep: true },
    );

    const handleSetPreviewWarn = () => {
      previewResultRef.value.setWarn(true);
    };

    const handleConfirmSubmit = async () => {
      assertValidForm(quickClusterFromRef.value).then(async () => {
        confirmLoading.value = true;
        try {
          const rules = filterRuleRef.value.getValue();
          const data = {
            bk_biz_id: store.bkBizId,
            clustering_fields: formData.value.clustering_fields,
            filter_rules: rules.map((item: { field_name: any; logic_operator: any; op: any; value: any; }) => ({
              fields_name: item.field_name,
              logic_operator: item.logic_operator,
              op: item.op,
              value: item.value,
            })),
          };
          const result = await ServicesInstance.retrieve.createClusteringConfig({
            params: {
              index_set_id: props.indexSetId,
            },
            data,
          });
          if (result.code === 0) {
            isShowDialog.value = false;
            emit('success');
          }
        } catch (error) {
          console.error(error);
        } finally {
          confirmLoading.value = false;
        }
      });
    };

    const handleOpenDialog = (isOpen: boolean) => {
      if (isOpen) {
        if (clusterField.value[0]?.id) {
          isInit = true;
          formData.value.clustering_fields = clusterField.value[0]?.id || '';
          const targetField = props.totalFields.find(f => f.field_name === clusterField.value[0]?.id);
          formData.value.filter_rules.push({
            ...targetField,
            op: 'contains',
            value: ['ERROR'],
            field_name: targetField.field_name,
          });
        }
      } else {
        formData.value = structuredClone(initFormData);
        emit('close');
      }
    };

    const handlePreviewSuccess = () => {
      isConfigChanged.value = false;
      isPreviewed.value = true;
    };

    const handleBeforeClose = () => {
      handleOpenDialog(false);
    };

    return () => (
      <t-drawer
        v-slots={{
          body: () => (isShowDialog.value) ? (
            <div class='cluster-access-content'>
              <div class='cluster-access-main'>
                <TAlert
                  class='cluster-access-alert'
                  theme={'info'}
                  message={t('大量的日志会导致聚类结果过多，建议使用过滤规则将重要日志进行聚类；如：仅聚类 warn 日志')} data-v2-display='alert'
                />
                <t-form required-mark-position='right'
                  class='cluster-access-form'
                  ref={quickClusterFromRef}
                  label-align='top'
                  {...{
                    ...{
                      data: formData.value,
                      rules: formRules,
                    },
                  }}
                >
                  <t-form-item
                    label={t('聚类字段')}
                    name='clustering_fields'
                    required-mark
                  >
                    <div class='setting-item'>
                      <t-select
                        popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                        style='width: min(482px, 100%)'
                        value={formData.value.clustering_fields}
                        clearable={false}
                        onChange={(value: string) => (formData.value.clustering_fields = value)}
                      >
                        {() => clusterField.value.map(option => (
                          <t-option
                            value={option.id}
                            label={String(option.name ?? option.id ?? '')}
                          ></t-option>
                        ))}
                      </t-select>
                      <span class='field-tip-main'>
                        <log-icon
                          common
                          style='color: var(--td-text-color-secondary)'
                          type='info'
                        />
                        <span class='tip'>
                          {t('只能基于 1 个字段进行聚类，并且字段是为 text 的分词类型，默认为 log 字段')}
                        </span>
                      </span>
                    </div>
                  </t-form-item>
                  <t-form-item required-mark={false}
                    label={t('过滤规则')}
                    name='filter_rules'
                  >
                    <filter-rule
                      ref={filterRuleRef}
                      data={formData.value.filter_rules}
                    />
                  </t-form-item>
                </t-form>
                <PreviewResult
                  ref={previewResultRef}
                  indexSetId={props.indexSetId}
                  ruleList={formData.value.filter_rules}
                  fieldName={formData.value.clustering_fields}
                  class='preview-wraper-main'
                  onPreviewSuccess={handlePreviewSuccess}
                  onRecordEmpty={(value: boolean) => (isRecordEmpty.value = value)}
                />
              </div>
              <div class='bottom-operate'>
                <span
                  v-log-tooltip={{
                    placement: 'bottom',
                    content: !isPreviewed.value
                      ? t('请先完成预览，才可提交')
                      : isConfigChanged.value
                        ? t('配置有更新，请重新预览，才可提交')
                        : t('预览结果无数据，无法提交'),
                    disabled: isPreviewed.value && !isConfigChanged.value && !isRecordEmpty.value,
                  }}
                >
                  <TButton
                    theme='primary'
                    disabled={!isPreviewed.value || isConfigChanged.value || isRecordEmpty.value}
                    loading={confirmLoading.value}
                    onClick={handleConfirmSubmit}
                  >
                    {t('提交')}
                  </TButton>
                </span>
                <TButton theme="default" onClick={() => (isShowDialog.value = false)}>{t('取消')}</TButton>
              </div>
            </div>
          ) : null,
        }}
        theme='primary'
        size={typeof (1028) === 'number' ? (1028) + 'px' : (1028)}
        drawerClassName={['bklog-compat-drawer', 'cluster-access-slider-main'].filter(Boolean).join(' ')}
        closeOnOverlayClick={false}
        closeOnEscKeydown={true}
        closeBtn={true}
        footer={false}
        attach={'body'}
        visible={isShowDialog.value}
        header={t('日志聚类接入')}
        onClose={() => (handleBeforeClose)()}
        onBeforeOpen={() => handleOpenDialog(true)}
        onBeforeClose={() => handleOpenDialog(false)}
      ></t-drawer>
    );
  },
});
