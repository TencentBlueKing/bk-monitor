<script setup>
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import { ServicesInstance } from '@/platform/services';


  import { getFeatureToggleStatus, isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
  import useLocale from '@/shared/composables/use-locale';
  import { useRetrieveLogColor } from '@/shared/composables/use-retrieve-log-color';

  import { computed, onMounted, ref, watch } from 'vue';
  import { useRoute } from "vue-router";
  import DashboardDialog from './components/dashboard-dialog.vue';

  const props = defineProps({
    value: {
      type: String,
      required: true,
    },
  });

  const showDialog = ref(false); // 控制弹窗显示状态
  const { $t } = useLocale();
  const { isV2LogColor, logColorLabel, toggleLogColor } = useRetrieveLogColor();
  const store = useApplicationStore();
  const route = useRoute();

  const emit = defineEmits(['input']);

  const indexSetIds = computed(() => store.indexItem.ids.map(id => `${id}`));
  const indexSetId = computed(() => indexSetIds.value[0]);
  const bkBizId = computed(() => store.bkBizId);

  const indexSetItems = computed(() =>
    useRetrieveStore().$state.flatIndexSetList?.filter(item => indexSetIds.value.includes(`${item.index_set_id}`)),
  );
  // 平台级索引集跨空间可见，聚类入口不展示
  const isPlatformIndex = computed(() => indexSetItems.value?.some(item => item.is_platform_index) ?? false);

  const retrieveParams = computed(() => store.retrieveParams);
  const requestAddition = computed(() => store.requestAddition);

  const isAiopsToggle = computed(() => {
    if (store.isUnionSearch) {
      return false;
    }

    const isLocalToggle =
      indexSetItems.value?.some(i => i.scenario_id === 'log' && i.collector_config_id !== null) ||
      indexSetItems.value?.some(i => i.scenario_id === 'bkdata');
    const status = getFeatureToggleStatus('bkdata_aiops_toggle');

    if (status === 'on') {
      return isLocalToggle;
    }

    return isFeatureToggleOn('bkdata_aiops_toggle', String(bkBizId.value), { defaultEnabled: isLocalToggle });
  });

  const isExternal = computed(() => window.IS_EXTERNAL === true);
  const isSceneMode = computed(() => store.isSceneMode);
  const isClusteringEnable = computed(() => isAiopsToggle.value && !isSceneMode.value && !isPlatformIndex.value);
  const isChartEnable = computed(
    () =>
      !store.isUnionSearch &&
      indexSetItems.value?.[0]?.support_doris &&
      !isSceneMode.value &&
      !isExternal.value,
  );
  const isGrepEnable = computed(
    () =>
      !store.isUnionSearch &&
      indexSetItems.value?.[0]?.support_doris &&
      !isSceneMode.value &&
      !isExternal.value,
  );

  // 可切换Tab数组
  const panelList = computed(() => {
    return [
      { name: 'origin', label: $t('原始日志'), disabled: false },
      { name: 'clustering', label: $t('日志聚类'), disabled: !isClusteringEnable.value },
      { name: 'graph_analysis', label: $t('图表分析'), disabled: !isChartEnable.value },
      { name: 'grep', label: $t('Grep模式'), disabled: !isGrepEnable.value },
    ];
  });

  const renderPanelList = computed(() => panelList.value.filter(item => !item.disabled));

  // 标准化 tab 值，将旧值转换为新值
  const normalizeTabValue = tabValue => {
    return tabValue === 'graphAnalysis' ? 'graph_analysis' : tabValue;
  };

  const normalizedValue = computed(() => normalizeTabValue(props.value));

  const tabClassList = computed(() => {
    return renderPanelList.value.map((item, index) => {
      const isActive = normalizedValue.value === item.name;
      const isPreItemActive = renderPanelList.value[index - 1]?.name === normalizedValue.value;

      if (isActive || index === 0 || isPreItemActive) {
        return [];
      }

      return ['border-left'];
    });
  });
  const handleDialogUpdate = newVal => {
    showDialog.value = newVal;
  };

  const handleCollectionSuccess = () => {
    console.log('收藏成功');
  };

  const handleAddAlertPolicy = async () => {
    const params = {
      bizId: store.bkBizId,
      indexSetId: indexSetId.value,
      scenarioId: '',
      indexStatement: retrieveParams.value.keyword, // 查询语句
      dimension: [], // 监控维度
      condition: [], // 监控条件
    };
    const indexSet = (useRetrieveStore().$state.indexSetList ?? []).find(item => item.index_set_id === indexSetId.value);
    if (indexSet) {
      params.scenarioId = indexSet.category_id;
    }

    if (requestAddition.value.length) {
      const resp = await ServicesInstance.retrieve.generateQueryString({
        data: {
          addition: requestAddition.value,
        },
      });

      if (resp.result) {
        params.indexStatement = [retrieveParams.value.keyword, resp.data?.querystring]
          .filter(item => item.length > 0 && item !== '*')
          .join(' AND ');
      }
    }

    const urlArr = [];
    for (const key in params) {
      const value = typeof params[key] === 'object' ? JSON.stringify(params[key]) : params[key];
      urlArr.push(`${key}=${value}`);
    }
    window.open(`${window.MONITOR_URL}/?${urlArr.join('&')}#/strategy-config/add`, '_blank', 'noopener,noreferrer');
  };
  const handleAddAlertDashboard = async () => {
    showDialog.value = true;
  };
  const handleActive = panel => {
    // 标准化比较，确保旧值也能正确判断是否为当前激活的 tab
    if (normalizedValue.value === panel) return;

    emit('input', panel, panel === 'origin');
  };

  watch(
    () => [isGrepEnable.value, isChartEnable.value, isClusteringEnable.value],
    ([grepEnable, graphEnable, clusteringEnable]) => {
      // graphAnalysis: 兼容旧版本 graphAnalysis
      if (['clustering', 'graphAnalysis', 'grep', 'graph_analysis'].includes(route.query.tab)) {
        if (
          (!grepEnable && route.query.tab === 'grep') ||
          (!graphEnable && (route.query.tab === 'graphAnalysis' || route.query.tab === 'graph_analysis')) ||
          (!clusteringEnable && route.query.tab === 'clustering')
        ) {
          emit('input', 'origin', false);
        }
      }
    },
  );

  // 场景化检索模式切换时，若当前不在原始日志 tab，自动切回原始日志
  watch(
    () => isSceneMode.value,
    isSceneMode => {
      if (isSceneMode && normalizedValue.value !== 'origin') {
        emit('input', 'origin', false);
      }
    },
  );

  onMounted(() => {
    const tabName = normalizeTabValue(route.query.tab) ?? 'origin';
    if (panelList.value.find(item => item.name === tabName)?.disabled ?? true) {
      emit('input', panelList.value[0].name, false);
    }
  });
</script>
<template>
  <div class="retrieve2-tab">
    <div class="retrieve2-tab-left">
      <span
        v-for="(item, index) in renderPanelList"
        :key="item.label"
        :class="['retrieve-panel', { active: normalizedValue === item.name }, ...tabClassList[index]]"
        @click="handleActive(item.name)"
        >{{ item.label }}</span
      >
    </div>
    <div class="retrieve2-tab-right">
      <div
        :class="['btn-log-color', 'btn-spacing', { 'is-v2': isV2LogColor }]"
        data-testid="retrieve-log-color-toggle"
        :title="$t('切换检索结果列表字体颜色')"
        @click="toggleLogColor"
      >
        <span class="bklog-icon bklog-qiehuanbanben" />
        <span>{{ $t('字体颜色') }} · {{ logColorLabel }}</span>
      </div>
      <div
        v-if="!isExternal && !isSceneMode"
        class="btn-alert-dashboard btn-spacing"
        data-testid="retrieve-add-dashboard"
        @click="handleAddAlertDashboard"
      >
        <span
          class="bklog-icon bklog-yibiaopan"
        />
        <span>{{ $t('添加到仪表盘') }}</span>
      </div>
      <div
        v-if="!isExternal && !isSceneMode"
        class="btn-alert-policy btn-spacing"
        @click="handleAddAlertPolicy"
      >
        <span
          class="bklog-icon bklog--celve"
        />
        <span>{{ $t('添加告警策略') }}</span>
      </div>
    </div>
    <DashboardDialog
      :is-show="showDialog"
      data-testid="retrieve-dashboard-dialog"
      @update:isShow="handleDialogUpdate"
      @on-collection-success="handleCollectionSuccess"
    />
  </div>
</template>
<style lang="scss">
@use './index.scss' as *;
</style>
