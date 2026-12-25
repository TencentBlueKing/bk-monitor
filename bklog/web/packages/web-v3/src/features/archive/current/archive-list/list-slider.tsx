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


import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { assertValidForm } from '@/shared/ui/form/validate';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import { MessagePlugin as TDesignMessage, Button as TButton, TreeSelect as TTreeSelect } from 'tdesign-vue-next';
import type { TreeNodeValue } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, reactive, computed, watch, onMounted, nextTick } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import { createChangeDetector } from '@/shared/lib/change-detector';
import useLocale from '@/shared/composables/use-locale';





import './list-slider.scss';

export default defineComponent({
  name: 'ListSlider',
  props: {
    // 是否显示侧滑
    showSlider: {
      type: Boolean,
      default: false,
    },
    // 编辑归档数据
    editArchive: {
      type: Object,
      default: null,
    },
    onHandleCancelSlider: { type: Function },
    onHandleUpdatedTable: { type: Function },
  },
  emits: ['handleCancelSlider', 'handleUpdatedTable'],

  setup(props, { emit }) {
    const store = useApplicationStore();
    const { t } = useLocale(); // 获取国际化函数
    const validateForm = ref<any>(null); // 表单验证引用

    const confirmLoading = ref(false); // 确认按钮加载状态
    const sliderLoading = ref(false);
    const initializationFailed = ref(false);
    let initializationRequest = 0;
    const customRetentionDay = ref(''); // 自定义过期天数
    const collectorList = ref([
      { id: 'collector_config', name: t('采集项'), list: [] }, // 采集项列表
      { id: 'collector_plugin', name: t('采集插件'), list: [] }, // 采集插件列表
    ]);
    const expandedCollectorGroups = ref<TreeNodeValue[]>(collectorList.value.map(item => item.id));
    const repositoryOriginList = ref<any[]>([]); // 仓库列表
    const retentionDaysList = ref<any[]>([]); // 过期天数列表
    const collectorType = ref('collector_config'); // 采集类型

    // 表单数据
    const formData = reactive({
      snapshot_days: '',
      instance_id: '' as string | number,
      target_snapshot_repository_name: '',
    });
    const detector = createChangeDetector(() => ({
      ...formData,
      snapshot_days: String(formData.snapshot_days ?? ''),
      collectorType: collectorType.value,
      customRetentionDay: customRetentionDay.value,
    }));

    // 表单验证规则
    const basicRules = reactive({});
    const requiredRules = {
      required: true,
      trigger: 'all',
    };

    const bkBizId = computed(() => store.bkBizId); // 业务ID
    const globalsData = computed(() => useGlobalsStore().globalsData); // 全局数据
    const authorityMapComputed = computed(() => authorityMap); // 权限映射

    // 是否为编辑模式
    const isEdit = computed(() => props.editArchive !== null);

    // 仓库渲染列表 - 根据采集项关联的仓库列表
    const repositoryRenderList = computed(() => {
      let list: any[] = [];
      const collectorId = formData.instance_id;
      if (collectorId && collectorList.value.length && repositoryOriginList.value.length) {
        const targetList = collectorList.value.find(item => item.id === collectorType.value)?.list || [];
        const curCollector = targetList.find((collect: any) => collect.id === collectorId);
        const clusterId = curCollector?.storage_cluster_id;
        list = repositoryOriginList.value.filter(item => item.cluster_id === clusterId);
      }
      return list;
    });

    // 获取过期时间
    const getDaysStr = computed(() => {
      if (String(formData.snapshot_days) === '0') {
        return t('永久');
      }
      return formData.snapshot_days ? formData.snapshot_days + t('天') : '';
    });

    // 获取采集项列表
    const getCollectorList = async (request: number) => {
      const query = {
        bk_biz_id: bkBizId.value,
        have_data_id: 1,
      };

      // 获取采集项配置列表
      const collectorConfigRes = await ServicesInstance.collect.getAllCollectors({ query });
      if (request !== initializationRequest) return;
      collectorList.value[0].list =
        collectorConfigRes.data.map((item: any) => ({
          id: item.collector_config_id,
          name: item.collector_config_name,
          ...item,
        })) || [];

      // 获取采集插件列表
      const collectorPluginRes = await ServicesInstance.collect.getCollectorPlugins({ query });
      if (request !== initializationRequest) return;
      collectorList.value[1].list =
        collectorPluginRes.data.map((item: any) => ({
          id: item.collector_plugin_id,
          name: item.collector_plugin_name,
          ...item,
        })) || [];
    };

    // 获取归档仓库列表
    const getRepoList = async (request: number) => {
      const res = await ServicesInstance.archive.getRepositoryList({
        query: {
          bk_biz_id: bkBizId.value,
        },
      });
      if (request !== initializationRequest) return;
      const { data } = res;
      repositoryOriginList.value = data || [];
    };

    // 采集项变更处理
    const handleCollectorChange = (value: any) => {
      collectorType.value = collectorList.value.find(item => item.list.some((val: any) => val.id === value))?.id || '';
      formData.target_snapshot_repository_name = '';
    };

    // 取消处理
    const handleCancel = () => {
      if (!detector.hasChanges()) {
        emit('handleCancelSlider');
        return;
      }
      showConfirmation({
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        cancelText: t('取消'),
        confirmFn: () => emit('handleCancelSlider'),
      });
    };

    // 更新天数列表
    const updateDaysList = () => {
      const retentionDaysListData = [...(globalsData.value.storage_duration_time ?? [])].filter(item => {
        return item.id;
      });
      retentionDaysListData.push({
        default: false,
        id: '0',
        name: t('永久'),
      });
      retentionDaysList.value = retentionDaysListData;
    };

    // 输入自定义过期天数
    const enterCustomDay = (val: string | number | undefined) => {
      const numberVal = Number.parseInt(String(val ?? '').trim(), 10);
      const stringVal = numberVal.toString();
      if (numberVal) {
        if (!retentionDaysList.value.some(item => item.id === stringVal)) {
          retentionDaysList.value.push({
            id: stringVal,
            name: stringVal + t('天'),
          });
        }
        formData.snapshot_days = stringVal;
        customRetentionDay.value = '';
        document.body.click();
      } else {
        customRetentionDay.value = '';
        TDesignMessage("error", { content: t('请输入有效数值') });
      }
    };

    // 确认提交表单逻辑
    const handleConfirm = async () => {
      if (sliderLoading.value || confirmLoading.value || !validateForm.value) return;
      confirmLoading.value = true;
      try {
        // 验证表单
        await assertValidForm(validateForm.value);

        // 确定请求URL和参数
        let url = ServicesInstance.archive.createArchive;
        const params: any = {};
        let paramsData: any = {
          ...formData,
          instance_type: collectorType.value,
          bk_biz_id: bkBizId.value,
        };

        // 编辑模式下的参数调整
        if (isEdit.value) {
          url = ServicesInstance.archive.editArchive;
          const { snapshot_days } = formData;
          const { archive_config_id: archiveConfigId } = props.editArchive;
          paramsData = {
            snapshot_days,
          };
          params.archive_config_id = archiveConfigId;
        }

        // 调用接口提交数据
        await url({
          data: paramsData,
          params,
        });

        // 提示保存成功
        TDesignMessage("success", { content: t('保存成功'), duration: 1500 });

        // 通知父组件更新
        emit('handleUpdatedTable');
      } catch (error) {
        // 捕获异常并输出
        console.warn('提交失败:', error);
        console.log('验证失败详情:', error);
      } finally {
        // 关闭加载状态
        confirmLoading.value = false;
      }
    };

    const collectorTreeData = computed(() => collectorList.value
      .filter(item => item.list.length)
      .map(item => ({
        value: item.id,
        label: item.name,
        activable: false,
        children: item.list.map((option: any) => ({
          value: option.id,
          label: option.name,
          disabled: !option.permission[authorityMapComputed.value.MANAGE_COLLECTION_AUTH],
        })),
      })));

    // 渲染仓库选项
    const renderRepositoryOptions = () => {
      return repositoryRenderList.value.map(option => (
        <t-option
          value={option.repository_name}
          key={option.repository_name}
          disabled={!option.permission[authorityMapComputed.value.MANAGE_ES_SOURCE_AUTH]}
          label={String(option.repository_name ?? option.repository_name ?? '')}
        >
          {option.repository_name}
        </t-option>
      ));
    };

    // 渲染过期时间选项
    const renderRetentionDaysOptions = () => {
      return retentionDaysList.value.map(option => (
        <t-option
          value={option.id}
          key={option.id}
          label={String(option.name ?? option.id ?? '')}
        />
      ));
    };

    const initializeSlider = async () => {
      const request = ++initializationRequest;
      detector.reset();
      sliderLoading.value = true;
      initializationFailed.value = false;
      try {
        expandedCollectorGroups.value = collectorList.value.map(item => item.id);
        await getCollectorList(request);
        if (request !== initializationRequest) return;
        await getRepoList(request);
        if (request !== initializationRequest) return;
        updateDaysList();

        if (isEdit.value) {
          const {
            instance_id: instanceId,
            target_snapshot_repository_name: targetSnapshotRepositoryName,
            snapshot_days: snapshotDays,
            instance_type: instanceType,
          } = props.editArchive;

          // 先设置采集类型和采集项
          collectorType.value = instanceType;
          formData.instance_id = instanceId;
          formData.snapshot_days = snapshotDays;

          // 等仓库选项刷新后再赋值仓库名称
          await nextTick();
          if (request !== initializationRequest) return;
          formData.target_snapshot_repository_name = targetSnapshotRepositoryName;
        }
        detector.captureBaseline();
      } catch {
        if (request === initializationRequest) initializationFailed.value = true;
      } finally {
        if (request === initializationRequest) sliderLoading.value = false;
      }
    };

    watch(
      () => props.showSlider,
      val => {
        if (val) {
          void initializeSlider();
        } else {
          initializationRequest += 1;
          sliderLoading.value = false;
          // 清空表单数据
          Object.assign(formData, {
            snapshot_days: '',
            instance_id: '',
            target_snapshot_repository_name: '',
          });
        }
      },
      { immediate: true },
    );

    // 组件挂载时初始化验证规则
    onMounted(() => {
      Object.assign(basicRules, {
        instance_id: [requiredRules],
        target_snapshot_repository_name: [requiredRules],
        snapshot_days: [requiredRules],
      });
    });

    // 侧滑组件主渲染
    return () => (
      <div class='archive-slider-container'>
        <t-drawer
          v-slots={{
            body: () => (props.showSlider) ? (
              <>
                <div
                  class='archive-slider-content'
                  aria-busy={sliderLoading.value}
                  v-loading={{ loading: sliderLoading.value, indicator: renderDrawerFormSkeleton }}
                >
                  {/* 加载完成后渲染表单 */}
                  {!sliderLoading.value && initializationFailed.value && (
                    <div class='bklog-table-empty-region'>
                      <EmptyStatus emptyType='500' onOperation={initializeSlider} />
                    </div>
                  )}
                  {!sliderLoading.value && !initializationFailed.value && (
                    <t-form required-mark-position='right'
                      ref={validateForm}
                      class='king-form'
                      data-test-id='addNewArchive_div_formContainer'
                      label-align='top'
                      label-width={350}
                      {...{
                        ...{
                          data: formData,
                          rules: basicRules,
                        },
                      }}
                    >
                      {/* 选择采集项/采集插件 */}
                      <t-form-item
                        label={t('选择采集项/采集插件')}
                        name='instance_id'
                        required-mark
                      >
                        <TTreeSelect
                          class='archive-collector-select'
                          clearable={false}
                          data={collectorTreeData.value}
                          data-test-id='formContainer_select_selectCollector'
                          disabled={isEdit.value}
                          filterable
                          placeholder={t('请选择')}
                          popupProps={{
                            overlayClassName: ['t-select__dropdown', 'archive-collector-dropdown'],
                            overlayInnerStyle: triggerElement => ({ width: `${triggerElement.offsetWidth}px` }),
                          }}
                          treeProps={{
                            icon: false,
                            line: false,
                            expandOnClickNode: true,
                            expanded: expandedCollectorGroups.value,
                            maxHeight: 250,
                            label: (_, node) => Array.isArray(node.data.children) ? (
                              <span class='archive-collector-group'>
                                {node.expanded ? '-' : '+'}{node.label} ({node.data.children.length})
                              </span>
                            ) : node.label,
                            onExpand: values => (expandedCollectorGroups.value = values),
                          }}
                          value={formData.instance_id}
                          onChange={val => {
                            if (typeof val !== 'string' && typeof val !== 'number') return;
                            formData.instance_id = val;
                            handleCollectorChange(val);
                          }}
                        />
                      </t-form-item>

                      {/* 归档仓库 */}
                      <t-form-item
                        label={t('归档仓库')}
                        name='target_snapshot_repository_name'
                        required-mark
                      >
                        <t-select
                          clearable
                          popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                          data-test-id='formContainer_select_selectStorehouse'
                          disabled={isEdit.value || !formData.instance_id}
                          value={formData.target_snapshot_repository_name}
                          onChange={(val: string) => (formData.target_snapshot_repository_name = val)}
                        >
                          {renderRepositoryOptions}
                        </t-select>
                      </t-form-item>

                      {/* 过期时间 */}
                      <t-form-item
                        label={t('过期时间')}
                        name='snapshot_days'
                        required-mark
                      >
                        <t-select
                          style='width: min(300px, 100%)'
                          v-slots={{
                            valueDisplay: () => getDaysStr.value,
                            panelBottomContent: () => (
                              <div class='archive-retention-extension'>
                                <t-input
                                  placeholder={t('输入自定义天数，按 Enter 确认')}
                                  size='medium'
                                  type='number'
                                  value={customRetentionDay.value}
                                  onChange={(val: string | number | undefined) => (customRetentionDay.value = String(val ?? ''))}
                                  onEnter={enterCustomDay}
                                />
                              </div>
                            ),
                          }}
                          clearable={false}
                          data-test-id='formContainer_select_selectExpireDate'
                          popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                          value={formData.snapshot_days}
                          onChange={(val: string) => (formData.snapshot_days = val)}
                        >
                          {renderRetentionDaysOptions}
                        </t-select>
                      </t-form-item>

                      {/* 提交/取消按钮 */}
                      <t-form-item required-mark={false} style='margin-top: 40px'>
                        <TButton
                          class='king-button mr10'
                          data-test-id='formContainer_button_handleSubmit'
                          loading={confirmLoading.value}
                          disabled={confirmLoading.value}
                          theme='primary'
                          onClick={handleConfirm}
                        >
                          {t('提交')}
                        </TButton>
                        <TButton theme="default"
                          data-test-id='formContainer_button_handleCancel'
                          onClick={handleCancel}
                        >
                          {t('取消')}
                        </TButton>
                      </t-form-item>
                    </t-form>
                  )}
                </div>
              </>
            ) : null,
          }}
          size={'min(676px, 100vw)'}
          drawerClassName={'bklog-compat-drawer'}
          closeOnOverlayClick={true}
          showOverlay={true}
          closeOnEscKeydown={true}
          footer={false}
          attach={'body'}
          visible={props.showSlider}
          header={isEdit.value ? t('编辑归档') : t('新建归档')}
          onClose={() => { (handleCancel)(); }}
        ></t-drawer>
      </div>
    );
  },
});
