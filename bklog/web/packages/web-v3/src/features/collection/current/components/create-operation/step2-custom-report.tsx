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
import { renderCollectionFormSkeleton } from './form-skeleton';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';

import { Loading as TLoading } from '@/shared/ui/loading/native';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';


import { createChangeDetector } from '@/shared/lib/change-detector';
import { Alert as TAlert } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, computed, onBeforeUnmount, onMounted } from 'vue';

import useLocale from '@/shared/composables/use-locale';
import { useRoute } from 'vue-router';

import { useOperation } from '../../hook/useOperation';
import BaseInfo from '../business-comp/step2/base-info';
import DragTag from '../common-comp/drag-tag';
import InfoTips from '../common-comp/info-tips';

import { showMessage } from '../../utils';
import { isCollectionEditRoute } from './route-utils';
import type { ISubmitOptions } from '../../type';

import './step2-custom-report.scss';

export default defineComponent({
  name: 'StepCustomReport',
  props: {
    isEdit: {
      type: Boolean,
      default: false,
    },
  },

  emits: ['next', 'prev', 'cancel', 'detail'],

  setup(props, { emit, expose }) {
    const { t } = useLocale();
    const store = useApplicationStore();
    const route = useRoute();
    const { cardRender } = useOperation();
    const baseInfoRef = ref();
    const loading = ref(false);
    const submitLoading = ref(false);
    const bkBizId = computed(() => store.bkBizId);
    const configData = ref({
      collector_config_name_en: '',
      custom_type: 'log',
      retention: 7,
      allocation_min_days: 0,
      storage_replies: 1,
      description: '',
      es_shards: 3,
      parent_index_set_ids: [],
      target_fields: [],
      sort_fields: [],
      index_set_id: '',
      data_link_id: '',
    });
    let disposed = false;
    onBeforeUnmount(() => { disposed = true; });
    let changeDetector = createChangeDetector(() => configData.value);
    const hasConfigChanged = (leavingPage = false) =>
      (leavingPage && submitLoading.value) || changeDetector.hasChanges();
    /** 目标字段选择列表 */
    const targetFieldSelectList = ref<{ id: string; name: string }[]>([]);
    const targetFieldSelectMap = computed(() => new Set(targetFieldSelectList.value.map(item => item.id)));
    /**
     * 接口详情中的 target_fields 可能已经不在当前字段列表中。
     * 这里把已选但缺失的字段补充为临时 option，确保 select tag 可以展示并支持删除。
     */
    const targetFieldOptions = computed(() => {
      const options = [...targetFieldSelectList.value];
      const optionSet = new Set(options.map(item => item.id));

      for (const field of configData.value.target_fields || []) {
        if (field && !optionSet.has(field)) {
          optionSet.add(field);
          options.push({
            id: field,
            name: field,
          });
        }
      }

      return options;
    });
    const globalsData = computed(() => useGlobalsStore().globalsData);

    /**
     * 链路配置列表
     */
    const linkConfigurationList = ref<{ data_link_id: string; link_group_name?: string }[]>([]);
    const linkListLoading = ref(false);

    /**
     * 当前采集id
     */
    const collectorId = computed(() => route.params.collectorId);
    const defaultRetention = computed(() => {
      const { storage_duration_time: storageDurationTime } = globalsData.value;

      return storageDurationTime?.filter((item: { default: boolean; }) => item.default === true)[0].id;
    });

    // 防止重复调用的标志
    const isInitializing = ref(false);

    onMounted(() => {
      // this.containerLoading = true;
      getLinkData();
      initFormData();
    });
    const initFormData = async () => {
      // 防止重复调用：如果正在初始化，直接返回
      if (isInitializing.value) {
        return;
      }
      isInitializing.value = true;
      try {
        if (props.isEdit) {
          loading.value = true;
          const res = await ServicesInstance.collect.details({
            params: {
              collector_config_id: collectorId.value,
            },
          });
          if (disposed) return;
          const responseData = res?.data ?? {};
          const {
            collector_config_name: collectorConfigName,
            index_set_id: indexSetId,
            target_fields: targetFields,
            sort_fields: sortFields,
          } = responseData;
          configData.value = {
            ...configData.value,
            ...responseData,
            index_set_name: collectorConfigName,
            target_fields: targetFields || [],
            sort_fields: sortFields || [],
            index_set_id: indexSetId || '',
          };
          useCollectionStore().setCurCollect(responseData);
          // 保存初始表单数据快照
          if (res?.data) changeDetector.captureBaseline();
          emit('detail', configData.value);
          // 编辑模式下初始化字段选择列表
          if (indexSetId) {
            initTargetFieldSelectList(indexSetId);
          }
        } else {
          const { retention } = configData.value;
          Object.assign(configData.value, {
            retention: retention ? `${retention}` : defaultRetention.value,
          });
          changeDetector.captureBaseline();
        }
      } finally {
        loading.value = false;
        isInitializing.value = false;
      }
    };

    /**
     * 初始化字段选择列表
     * 通过 index_set_id 获取字段表头信息
     */
    const initTargetFieldSelectList = async (indexSetId: string | number) => {
      try {
        const res = await ServicesInstance.retrieve.getLogTableHead({
          params: {
            index_set_id: indexSetId,
          },
          query: {
            is_realtime: 'True',
          },
        });
        targetFieldSelectList.value = (res?.data?.fields || []).map((item: { field_name: any; }) => ({
          id: item.field_name,
          name: item.field_name,
        }));
      } catch (error) {
        console.log('初始化字段选择列表失败:', error);
        targetFieldSelectList.value = [];
      }
    };

    /**
     * 是否为编辑
     */
    const isUpdate = computed(() => isCollectionEditRoute(route.name) && props.isEdit);

    /**
     * 获取链路配置列表
     */
    const getLinkData = async () => {
      try {
        linkListLoading.value = true;
        const res = await ServicesInstance.linkConfiguration.getLinkList({
          query: {
            bk_biz_id: bkBizId.value,
          },
        });
        linkConfigurationList.value = res.data.filter((item: { is_active: any; }) => item.is_active);
        if (linkConfigurationList.value.length && !isUpdate.value) {
          changeDetector.applyDefault('data_link_id', linkConfigurationList.value[0].data_link_id);
        }
      } catch (e) {
        console.log(e);
      } finally {
        linkListLoading.value = false;
      }
    };

    /**
     * 链路配置卡片
     */
    const renderLinkConfig = () => (
      <div class='align-help-col'>
        <div class='link-config label-form-box'>
          <span class='label-title'>{t('上报链路')}</span>
          <t-select
            popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
            class='form-box'
            clearable={false}
            disabled={isUpdate.value}
            loading={linkListLoading.value}
            value={configData.value.data_link_id}
            onChange={(val: string) => {
              configData.value.data_link_id = val;
            }}
          >
            {() => linkConfigurationList.value.map(item => (
              <t-option
                value={item.data_link_id}
                key={item.data_link_id}
                label={String(item.link_group_name ?? item.data_link_id ?? '')}
              />
            ))}
          </t-select>
        </div>
      </div>
    );

    /** 基本信息 */
    const renderBaseInfo = () => (
      <BaseInfo
        ref={baseInfoRef}
        data={configData.value}
        typeKey='custom'
        isEdit={props.isEdit}
        onChange={data => {
          // 采集名输入框绑定的是 index_set_name，需要同步回真实后端字段 collector_config_name
          configData.value = { ...configData.value, ...data, collector_config_name: data.index_set_name };
        }}
      />
    );

    /** 字段设置 */
    const renderFieldSetting = () => (
      <div class='field-setting-box'>
        <TAlert
          class='field-setting-alert'
          message={t('未匹配到对应字段，请手动指定字段后提交。')}
          theme={'warning'} data-v2-display='alert'
        />
        <div class='align-help-col'>
          <div class='align-help-col-main'>
            {/* 目标字段选择 */}
            <div class='label-form-box'>
              <span class='label-title no-require'>{t('目标字段')}</span>
              <div class='form-box'>
                <bk-select
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  class='select-sort'
                  clearable={false}
                  value={configData.value.target_fields}
                  collapseTags
                  multiple
                  creatable
                  filterable
                  onChange={(value: string[]) => {
                    configData.value.target_fields = value;
                  }}
                >
                  {() => targetFieldOptions.value.map(option => (
                    <t-option
                      class={{ 'is-missing-target-field': !targetFieldSelectMap.value.has(option.id) }}
                      value={option.id}
                      key={option.id}
                      label={String(option.name ?? option.id ?? '')}
                    />
                  ))}
                </bk-select>
                <InfoTips
                  class='block'
                  tips={t('用于标识日志文件来源及唯一性')}
                />
              </div>
            </div>
            {/* 排序字段设置 */}
            <div class='label-form-box'>
              <span class='label-title no-require'>{t('排序字段')}</span>
              <div class='form-box'>
                <DragTag
                  addType='select'
                  selectList={targetFieldSelectList.value}
                  value={configData.value.sort_fields}
                  onChange={(value: string[]) => {
                    configData.value.sort_fields = value;
                  }}
                />
                <InfoTips
                  class='block'
                  tips={t('用于控制日志排序的字段')}
                />
              </div>
            </div>
          </div>
        </div>
      </div>
    );

    const submitConfig = () => {
      const {
        collector_config_name: collectorConfigName,
        collector_config_name_en,
        index_set_name: indexSetName,
        bk_data_id,
        custom_type,
        retention,
        allocation_min_days,
        storage_replies,
        category_id,
        description,
        storage_cluster_id,
        es_shards,
        parent_index_set_ids,
        storage_cluster_type: storageClusterType,
        data_link_id,
      } = configData.value as { [key: string]: unknown };

      const submitData = {
        bk_data_id,
        custom_type,
        storage_cluster_id,
        retention: Number(retention),
        allocation_min_days: Number(allocation_min_days),
        storage_replies: Number(storage_replies),
        category_id,
        description,
        es_shards: Number(es_shards),
        parent_index_set_ids,
        collector_config_name_en,
        collector_config_name: collectorConfigName || indexSetName,
        bk_biz_id: Number(bkBizId.value),
        target_fields: configData.value.target_fields || [],
        sort_fields: configData.value.sort_fields || [],
        data_link_id,
      };

      // 根据 storage_cluster_type 判断是否需要移除字段
      if (storageClusterType === 'doris') {
        delete submitData.es_shards;
        delete submitData.storage_replies;
        delete submitData.allocation_min_days;
      }

      return ServicesInstance.custom.setCustom({
        params: { collector_config_id: collectorId.value },
        data: submitData,
      });
    };

    const handleSubmitSave = async ({ action = 'saveOnly', callback }: ISubmitOptions = {}) => {
      if (disposed || loading.value || submitLoading.value || (action !== 'next' && !props.isEdit)) {
        callback?.(false);
        return;
      }
      submitLoading.value = true;
      try {
        await baseInfoRef.value.validate();
        if (disposed) return;
        // 下一步只校验，交给存储步骤统一提交，不能提前更新已保存基线。
        if (action === 'next') {
          emit('next', configData.value);
          return;
        }
        const submitted = createChangeDetector(() => configData.value);
        submitted.captureBaseline();
        const res = await submitConfig();
        if (disposed) return;
        if (!res?.result) {
          callback?.(false);
          return;
        }
        changeDetector = submitted;
        if (submitted.hasChanges()) {
          callback?.(false);
          return;
        }
      } catch {
        callback?.(false);
        return;
      } finally {
        submitLoading.value = false;
      }
      showMessage(t('保存成功'));
      emit('detail', configData.value);
      callback?.(true);
      if (action === 'back') emit('cancel');
    };

    const cardConfig = computed(() => {
      const cards = [
        {
          title: t('基础信息'),
          key: 'baseInfo',
          renderFn: renderBaseInfo,
        },
      ];
      // 编辑模式下显示字段设置
      if (props.isEdit) {
        cards.push({
          title: t('字段设置'),
          key: 'fieldSetting',
          renderFn: renderFieldSetting,
        });
      }
      // 只有在有可上报的链路且 data_link_id 不为 0 或 null 时才显示链路配置卡片
      if (linkConfigurationList.value.length > 0 && configData.value.data_link_id) {
        cards.push({
          title: t('链路配置'),
          key: 'linkConfig',
          renderFn: renderLinkConfig,
        });
      }
      return cards;
    });

    expose({
      hasConfigChanged,
      handleSubmitSave,
      isSubmitting: () => submitLoading.value,
    });

    return () => (
      <TLoading
        class='operation-step2-custom-report-loading'
        data-testid='collection-custom-report-loading'
        loading={loading.value || submitLoading.value}
        indicator={renderCollectionFormSkeleton}
        showOverlay
        size='large'
        zIndex={Z_INDEX_LAYERS.PAGE_TOP}
      >
        <div class='operation-step2-custom-report'>
          {cardRender(cardConfig.value)}
          <div class='classify-btns'>
            {!props.isEdit && (
              <TButton theme='default' variant='outline'
                class='mr-8'
                onClick={() => {
                  emit('prev');
                }}
              >
                {t('上一步')}
              </TButton>
            )}
            <TButton
              class='width-88 mr-8'
              theme='primary'
              variant='outline'
              onClick={() => handleSubmitSave({ action: 'next' })}
            >
              {t('下一步')}
            </TButton>
            {props.isEdit && (
              <TButton
                class='width-88 mr-8'
                theme='primary'
                onClick={() => {
                  handleSubmitSave({ action: 'back' });
                }}
              >
                {t('提交')}
              </TButton>
            )}
            <TButton theme="default"
              onClick={() => {
                emit('cancel');
              }}
            >
              {t('取消')}
            </TButton>
          </div>
        </div>
      </TLoading>
    );
  },
});
