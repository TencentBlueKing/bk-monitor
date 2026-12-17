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
import { useGlobalsStore } from '@/app/state/domains/globals-store';

import { ServicesInstance } from '@/platform/services';
import { computed, defineComponent, inject, provide, ref, watch, onMounted, onBeforeUnmount } from 'vue';
import axios from 'axios';
import { MessagePlugin } from 'tdesign-vue-next';
import useLocale from '@/shared/composables/use-locale';
import { quixPage } from './quix-page';
import ClusteringLoader from '@/app/skeleton/clustering-loader.vue';

import useFieldNameHook from '@/shared/composables/use-field-name';
import { useRoute, useRouter } from 'vue-router';

import { RetrieveUrlResolver } from '@/app/state/url-resolver';
import TopOperation from './top-operation/index';
import QuickOpenCluster from './quick-open-cluster/index';
import ClusterStartFail from './cluster-start-fail/index';
import ClusterDisableProgress from './cluster-disable-progress';
import { type IResponseData } from '@/platform/services/type';
import { type ClusteringConfigStatus } from '@/features/retrieval/services/retrieve';
import EmptyCluster from './empty-cluster/index';
import LogTable from './log-table/index';

import './index.scss';

export default defineComponent({
  name: 'LogClustering',
  components: {
    ClusteringLoader,
    QuickOpenCluster,
    ClusterStartFail,
    EmptyCluster,
    LogTable,
  },
  setup() {
    const { t } = useLocale();
    let statusTimer: ReturnType<typeof setTimeout> | null = null;
    let statusRequest = 0;
    /** 本次页面内看到过停用进行中，完成时才提示已停用 */
    let disableObserved = false;
    const initializedIndex = ref('');
    const statusError = ref('');
    const statusFailCount = ref(0);
    const isStatusLoading = ref(true);
    let groupFieldsTask: { key: string; promise: Promise<string[]> } | null = null;
    const loadingWidthList = {
      global: [''],
      notCompared: [150, 90, 90, ''],
      compared: [150, 90, 90, 100, 100, ''],
    };

    const store = useApplicationStore();
    const route = useRoute();
    const router = useRouter();

    const topOperationRef = ref<any>(null);
    const logTableRef = ref<any>(null);
    const isClusterActive = inject('bklog.cluster.active', ref(true));
    const isShowClusterStep = ref(true);
    const clusterStepData = ref<ClusteringConfigStatus | null>(null);
    const isInitPage = ref(true); // 是否是第一次进入数据指纹
    const fingerOperateData = ref({
      patternSize: 0, // slider当前值
      sliderMaxVal: 0, // pattern最大值
      comparedList: [], // 同比List
      patternList: [], // pattern敏感度List
      isShowCustomize: true, // 是否显示自定义
      dimensionList: [], // 维度字段列表
      selectGroupList: [], // 选中的字段分组列表
      yearSwitch: false, // 同比开关
      yearOnYearHour: 0, // 同比的值
      groupList: [] as {
        id: string;
        name: string;
      }[], // 所有的字段分组列表
      alarmObj: {}, // 是否需要告警对象
    });
    const requestData = ref({
      // 数据请求
      pattern_level: '05',
      year_on_year_hour: 0,
      show_new_pattern: false,
      group_by: [],
      size: 10000,
      remark_config: 'all',
      owner_config: 'all',
      owners: [],
    });

    const indexFieldInfo = computed(() => store.indexFieldInfo);
    const indexSetFieldConfig = computed(() => store.indexSetFieldConfig);
    const totalFields = computed(() => store.rawFieldList as Array<any>);
    const globalLoading = computed(() => indexFieldInfo.value.is_loading);
    const clusteringConfig = computed(() => indexSetFieldConfig.value.clustering_config);
    const quix = computed(() => clusterStepData.value?.quix);
    provide(quixPage, quix);
    const disableOperation = computed(() => {
      const operation = quix.value?.operation;
      return operation?.operation_type === 'disable' && operation.status !== 'success' ? operation : null;
    });
    const isDisableRunning = computed(
      () => !!disableOperation.value && !['failed', 'canceled'].includes(disableOperation.value.status),
    );
    const clusterSwitch = computed(() =>
      quix.value
        ? Boolean(quix.value.distance_threshold) &&
          !disableOperation.value &&
          quix.value.phase !== 'stopped' &&
          quix.value.phase !== 'reopening'
        : Boolean(clusteringConfig.value?.is_active),
    );
    // 无字段提取或者聚类开关没开时直接不显示聚类nav和table，来源如果是数据平台并且日志聚类开关有打开则进入text判断，有text则提示去开启日志聚类, 无则显示跳转计算平台
    const exhibitAll = computed(() => totalFields.value.some(el => el.field_type === 'text'));
    const indexSetId = computed(() =>
      window.__IS_MONITOR_COMPONENT__ ? (route.query.indexId as string) : (route.params.indexId as string),
    );
    const isTableReady = computed(() => initializedIndex.value === indexSetId.value);
    const isShowTopNav = computed(
      () => exhibitAll.value && clusterSwitch.value && !isShowClusterStep.value && isTableReady.value,
    );
    const clusterParams = computed(() => store.clusterParams);
    const collectorConfigId = computed(() => indexSetFieldConfig.value.clean_config.extra?.collector_config_id);

    watch(indexSetId, () => {
      initializedIndex.value = '';
      isInitPage.value = true;
      isShowClusterStep.value = true;
      clusterStepData.value = null;
      statusError.value = '';
      statusFailCount.value = 0;
      disableObserved = false;
      isStatusLoading.value = true;
      groupFieldsTask = null;
      void clusterPolling();
    });

    watch(isShowClusterStep, () => {
      store.updateState({ storeIsShowClusterStep: isShowClusterStep.value });
    });
    const stopPolling = () => {
      // 清除定时器
      if (statusTimer) {
        clearTimeout(statusTimer);
        statusTimer = null;
      }
    };

    const getClusterConfigStatus = () => {
      return ServicesInstance.retrieve.getClusteringConfigStatus(
        {
          params: {
            index_set_id: indexSetId.value,
          },
        },
        {
          catchIsShowMessage: false,
          globalError: false,
        },
      ) as Promise<IResponseData<ClusteringConfigStatus> & { message?: string }>;
    };

    const fetchGroupFields = (id: string) => {
      const key = `${id}:${collectorConfigId.value ?? ''}`;
      if (groupFieldsTask?.key === key) {
        return groupFieldsTask.promise;
      }
      const promise = ServicesInstance.logClustering
        .getConfig(
          {
            params: { index_set_id: id },
            data: { collector_config_id: collectorConfigId.value },
          },
          {
            catchIsShowMessage: false,
            globalError: false,
          },
        )
        .then(res => res.data?.group_fields ?? [])
        .catch(err => {
          console.warn(err);
          return [];
        });
      groupFieldsTask = { key, promise };
      return promise;
    };

    // 获取分组状态
    const getInitGroupFields = async (id: string) => {
      if (!clusterSwitch.value) {
        return [];
      }
      return fetchGroupFields(id);
    };

    const initTableOperator = async (id: string, seq: number) => {
      const { log_clustering_level_year_on_year: yearOnYearList, log_clustering_level: levels } =
        useGlobalsStore().$state.globalsData;
      const activeLevel = quix.value?.distance_threshold?.replace('.', '');
      const clusterLevel: string[] = activeLevel ? [activeLevel] : [...((levels as string[]) || [])];
      let patternLevel = 1;
      if (clusterLevel && clusterLevel.length > 0) {
        // 判断奇偶数来取pattern中间值
        if (clusterLevel.length % 2 === 1) {
          patternLevel = (clusterLevel.length + 1) / 2;
        } else {
          patternLevel = clusterLevel.length / 2;
        }
      }
      const patternList = clusterLevel.sort((a: unknown, b: unknown) => Number(b) - Number(a));
      // clusterLevel[patternLevel - 1]
      const queryRequestData = {
        pattern_level: activeLevel || '05',
        group_by: [],
        remark_config: 'all',
        owner_config: 'all',
        owners: [],
        year_on_year_hour: 0,
      };
      // 通过路由返回的值 初始化数据指纹的操作参数 url是否有缓存的值
      if (isInitPage.value && !!clusterParams.value) {
        const paramData = structuredClone(clusterParams.value);
        const findIndex = clusterLevel.findIndex((item: string) => item === String(paramData.pattern_level));
        if (findIndex >= 0) patternLevel = findIndex + 1;
        Object.assign(queryRequestData, paramData, {
          pattern_level: paramData.pattern_level ? paramData.pattern_level : clusterLevel[patternLevel - 1],
        });
      }
      if (activeLevel) queryRequestData.pattern_level = activeLevel;
      const { year_on_year_hour: yearOnYearHour } = queryRequestData;
      Object.assign(fingerOperateData.value, {
        patternSize: patternLevel - 1,
        sliderMaxVal: clusterLevel.length - 1,
        patternList,
        comparedList: yearOnYearList.filter((item: { id: number }) => item.id !== 0),
        yearOnYearHour: yearOnYearHour > 0 ? yearOnYearHour : 1,
        yearSwitch: yearOnYearHour > 0,
        dimensionList: [],
        selectGroupList: queryRequestData.group_by || [], // 未请求维度时 默认是所有字段的分组
      });
      // 这里判断是否有保存过所有人都显示一样的分组 如果有则直接显示相应的分组
      const groupFields = await getInitGroupFields(id);
      if (seq !== statusRequest || !isClusterActive.value || indexSetId.value !== id) return;
      if (groupFields?.length) {
        const selectGroupList = fingerOperateData.value.selectGroupList.filter(item => !groupFields.includes(item));
        // 如果初始化时有默认维度的字段 将维度和分组分开来处理
        Object.assign(queryRequestData, {
          group_by: [...groupFields, ...selectGroupList],
        });
        Object.assign(fingerOperateData.value, {
          dimensionList: groupFields,
          selectGroupList,
        });
      }
      Object.assign(requestData.value, queryRequestData);
      store.updateState({ clusterParams: requestData.value });
      setRouteParams();
      isInitPage.value = false;
    };

    const clusterPolling = async () => {
      stopPolling();
      statusRequest += 1;
      const seq = statusRequest;
      const id = indexSetId.value;
      if (!id || !isClusterActive.value) return;
      if (initializedIndex.value !== id && !clusterStepData.value) {
        isStatusLoading.value = true;
        if (clusteringConfig.value?.is_active) {
          void fetchGroupFields(id);
        }
      }
      try {
        const res = await getClusterConfigStatus();
        if (seq !== statusRequest) return;
        statusError.value = '';
        // 后端仅在不存在聚类配置时返回 36102005。
        if (String(res.code) === '36102005') {
          clusterStepData.value = null;
          isShowClusterStep.value = false;
          isStatusLoading.value = false;
          return;
        }
        if (res.code !== 0) throw new Error(res.message || t('获取聚类状态失败'));
        clusterStepData.value = res.data;
        statusFailCount.value = 0;
        const state = res.data.quix;
        if (disableOperation.value) {
          disableObserved = true;
          initializedIndex.value = '';
        } else if (disableObserved) {
          disableObserved = false;
          if (state?.operation?.operation_type === 'disable') {
            MessagePlugin.success(t('日志聚类已停用'));
          }
        }
        // 重开沿用原模型，已有阈值不代表任务已经恢复运行。
        isShowClusterStep.value = state
          ? (state.phase === 'enabling' && !state.distance_threshold) || state.phase === 'reopening'
          : !res.data.access_finished;
        if (
          !isShowClusterStep.value &&
          (!state || clusterSwitch.value) &&
          initializedIndex.value !== id &&
          totalFields.value.length
        ) {
          filterGroupList();
          await initTableOperator(id, seq);
          if (seq === statusRequest) {
            initializedIndex.value = id;
            isStatusLoading.value = false;
          }
        } else {
          isStatusLoading.value = false;
        }
      } catch (error) {
        if (seq !== statusRequest) return;
        isStatusLoading.value = false;
        if (isDisableRunning.value) {
          statusFailCount.value += 1;
        } else {
          const transient =
            axios.isAxiosError(error) && !axios.isCancel(error) && (!error.response || error.response.status >= 500);
          if (!transient || !isShowClusterStep.value || !clusterStepData.value) {
            statusError.value = error instanceof Error ? error.message : String(error);
            return;
          }
        }
      }
      if (seq !== statusRequest) return;
      if (disableOperation.value) {
        if (isDisableRunning.value && !document.hidden) statusTimer = setTimeout(clusterPolling, 5000);
        return;
      }
      // 按最后一次成功取得的接入进度继续；一次网络错误不能判定后台任务失败。
      const progress = clusterStepData.value;
      if (seq !== statusRequest || !isShowClusterStep.value || !progress) return;
      const operation = progress.quix?.operation;
      const pending = progress.quix
        ? (operation?.operation_type === 'enable' || operation?.operation_type === 'reopen') &&
          ['pending', 'running', 'awaiting_receipt'].includes(operation.status)
        : ![progress.flow_create, progress.flow_run, progress.data_check].some(step => step.status === 'FAILED');
      if (pending) statusTimer = setTimeout(clusterPolling, 10000);
    };

    // 数据指纹操作
    const handleFingerOperate = (operateType: string, val: any = {}, isQuery = false) => {
      switch (operateType) {
        case 'requestData': // 数据指纹的请求参数
          Object.assign(requestData.value, val);
          // 数据指纹对请求参数修改过的操作将数据回填到url上
          store.updateState({ clusterParams: requestData.value });
          setRouteParams();
          break;
        case 'fingerOperateData': // 数据指纹操作的参数
          Object.assign(fingerOperateData.value, val);
          break;
        default:
          break;
      }
      if (isQuery) {
        logTableRef.value.refreshTable();
      }
    };

    // 初始化分组select数组
    const filterGroupList = () => {
      const { getConcatenatedFieldName } = useFieldNameHook({ store });
      const filterList = totalFields.value
        .filter(el => el.es_doc_values && !/^__dist_/.test(el.field_name)) // 过滤__dist字段
        .map(item => {
          return getConcatenatedFieldName(item);
        });
      fingerOperateData.value.groupList = filterList;
    };

    const setRouteParams = () => {
      const query = { ...route.query };
      const resolver = new RetrieveUrlResolver({
        clusterParams: store.clusterParams,
      });
      Object.assign(query, resolver.resolveParamsToUrl());
      router.replace({ query });
    };

    const handleCloseGroupTag = () => {
      Object.assign(fingerOperateData.value, { selectGroupList: [] });
      handleFingerOperate('requestData', { group_by: fingerOperateData.value.dimensionList }, true);
    };
    const handleCloseYearTag = () => {
      Object.assign(fingerOperateData.value, { yearSwitch: false });
      handleFingerOperate('requestData', { year_on_year_hour: 0 }, true);
    };

    const handleClusterCreate = () => {
      clusterStepData.value = null;
      void clusterPolling();
    };

    const handleVisibilityChange = () => {
      if (!isDisableRunning.value || !isClusterActive.value) return;
      if (document.hidden) {
        stopPolling();
        return;
      }
      if (!statusTimer) void clusterPolling();
    };

    const handleOpenClusterConfig = () => {
      topOperationRef.value.openClusterConfig();
    };

    // 特殊情况，watch必须放这里
    watch(
      totalFields,
      (newVal, oldVal) => {
        if (newVal === oldVal) {
          return;
        }
        // 无字段提取或者聚类开关没开时直接不显示聚类nav和table，来源如果是数据平台并且日志聚类大开关有打开则进入text判断，有text则提示去开启日志聚类 无则显示跳转计算平台
        if (!initializedIndex.value && totalFields.value.length) void clusterPolling();
      },
      {
        immediate: true,
        deep: true,
      },
    );

    watch(isClusterActive, active => {
      if (!active) {
        statusRequest += 1;
        stopPolling();
      } else if (!isTableReady.value || isDisableRunning.value || isShowClusterStep.value) {
        void clusterPolling();
      }
    });

    onMounted(() => {
      document.addEventListener('visibilitychange', handleVisibilityChange);
      if (!statusRequest) void clusterPolling();
    });

    onBeforeUnmount(() => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      statusRequest += 1;
      stopPolling();
      store.updateState({ clusterParams: null });
      if (isClusterActive.value) setRouteParams();
    });

    return () => (
      <div class='log-cluster-table-container-main'>
        {globalLoading.value || (exhibitAll.value && isStatusLoading.value) ? (
          <clustering-loader
            width-list={loadingWidthList.notCompared}
            is-loading
          />
        ) : (
          <div class='log-cluster-table-container'>
            {isShowTopNav.value && (
              // 顶部工具栏
              <TopOperation
                ref={topOperationRef}
                indexId={indexSetId.value}
                isShowClusterStep={isShowClusterStep.value}
                clusterSwitch={clusterSwitch.value}
                isClusterActive={isClusterActive.value}
                fingerOperateData={fingerOperateData.value}
                requestData={requestData.value}
                totalFields={totalFields.value}
                logTableRef={logTableRef}
                onHandleFingerOperate={handleFingerOperate}
                onCloseGroupTag={handleCloseGroupTag}
                onCloseYearTag={handleCloseYearTag}
                onStatusChange={handleClusterCreate}
              />
            )}
            {exhibitAll.value ? (
              (() => {
                if (disableOperation.value) {
                  return (
                    <ClusterDisableProgress
                      indexId={indexSetId.value}
                      operation={disableOperation.value}
                      statusUnavailable={statusFailCount.value >= 3}
                      onStatusChange={handleClusterCreate}
                    />
                  );
                }
                if (statusError.value || isShowClusterStep.value) {
                  if (!statusError.value && !clusterStepData.value) {
                    return (
                      <clustering-loader
                        width-list={loadingWidthList.notCompared}
                        is-loading
                      />
                    );
                  }
                  return (
                    <ClusterStartFail
                      clusterStepData={clusterStepData.value}
                      indexId={indexSetId.value}
                      statusError={statusError.value}
                      onStatusChange={handleClusterCreate}
                    />
                  );
                }
                if (!clusterSwitch.value || !clusterStepData.value) {
                  if (quix.value && quix.value.phase !== 'stopped') return null;
                  // 快速开启日志聚类
                  return (
                    <QuickOpenCluster
                      indexSetId={indexSetId.value}
                      totalFields={totalFields.value}
                      onCreateCluster={handleClusterCreate}
                    />
                  );
                }
                if (!isTableReady.value)
                  return (
                    <clustering-loader
                      width-list={loadingWidthList.notCompared}
                      is-loading
                    />
                  );
                return (
                  <log-table
                    ref={logTableRef}
                    indexId={indexSetId.value}
                    isShowClusterStep={isShowClusterStep.value}
                    cluster-switch={clusterSwitch.value}
                    is-cluster-active={isClusterActive.value}
                    request-data={requestData.value}
                    onOpenClusterConfig={handleOpenClusterConfig}
                  />
                );
              })()
            ) : (
              // 无text的空聚类
              <empty-cluster clusterSwitch={clusterSwitch.value} />
            )}
          </div>
        )}
      </div>
    );
  },
});
