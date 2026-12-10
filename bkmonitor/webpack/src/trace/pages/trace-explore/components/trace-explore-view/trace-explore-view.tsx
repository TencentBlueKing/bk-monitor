/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import {
  type PropType,
  computed,
  defineAsyncComponent,
  defineComponent,
  nextTick,
  shallowRef,
  toRef,
  useTemplateRef,
  watch,
} from 'vue';

import { Checkbox } from 'bkui-vue';
import { storeToRefs } from 'pinia';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';
const ExploreSpanSlider = defineAsyncComponent(() => import('../explore-span-slider/explore-span-slider'));
const TraceSlider = defineAsyncComponent(
  () => import(/* webpackChunkName: "trace-slider" */ '@/components/trace-slider/trace-slider')
);
import BackTop from '../../../../components/back-top/back-top';
import { useLatch } from '../../../../hooks/use-latch';
import { useTraceExploreStore } from '../../../../store/modules/explore';
import ChartWrapper from '../explore-chart/chart-wrapper';
import TraceExploreSkeleton from '../trace-explore-skeleton';
import { useExploreTableData } from '../trace-explore-table/hooks/use-explore-table-data';
import { useExploreTableDisplayField } from '../trace-explore-table/hooks/use-explore-table-display-field';
import TraceExploreTable from '../trace-explore-table/trace-explore-table';
import { ExploreTableLoadingEnum } from '../trace-explore-table/typing';

import type { ConditionChangeEvent, ExploreFieldList, ICommonParams } from '../../typing';

import './trace-explore-view.scss';

/** 快速过滤项(包含) */
const TableCheckBoxFiltersEnum = {
  EntrySpan: 'entry_span',
  Error: 'error',
  RootSpan: 'root_span',
} as const;

export default defineComponent({
  name: 'TraceExploreView',
  props: {
    commonParams: {
      type: Object as PropType<ICommonParams>,
      default: () => ({}),
    },
    checkboxFilters: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 不同视角下维度字段的列表 */
    fieldListMap: {
      type: Object as PropType<ExploreFieldList>,
      default: () => ({
        trace: [],
        span: [],
      }),
    },
    queryPending: { type: Boolean, default: false },
    configLoading: { type: Boolean, default: false },
    /** 是否展示详情 */
    showSlideDetail: {
      type: Object as PropType<{ appName?: string; bizId?: number; id: string; type: 'span' | 'trace' }>,
      default: null,
    },
  },
  emits: {
    /** table上方快捷筛选操作区域（ "包含" 区域中的 复选框组）值改变后触发的回调 */
    checkboxFiltersChange: (checkboxGroupEvent: string[]) => Array.isArray(checkboxGroupEvent),
    /** 筛选条件改变后触发的回调 */
    conditionChange: (conditionEvent: ConditionChangeEvent, _: boolean) => conditionEvent,
    /** 清除检索过滤 */
    clearRetrievalFilter: () => true,
    /** 设置url参数 */
    setUrlParams: () => true,
    /** Trace / Span 详情侧边窗关闭 */
    sliderClose: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const route = useRoute();
    const router = useRouter();
    const store = useTraceExploreStore();
    const backTopRef = useTemplateRef<InstanceType<typeof BackTop>>('backTopRef');
    /** 当前需要打开的抽屉类型(trace详情抽屉/span详情抽屉) */
    const sliderMode = shallowRef<'' | 'span' | 'trace'>('');
    /** Trace 抽屉首次打开后保持挂载，替代 KeepAlive 的实例缓存意图 */
    const traceOpened = useLatch(() => sliderMode.value === 'trace');
    /** Span 抽屉首次打开后保持挂载，替代 KeepAlive 的实例缓存意图 */
    const spanOpened = useLatch(() => sliderMode.value === 'span');
    /** 打开抽屉所需的数据Id(traceId/spanId) */
    const activeSliderId = shallowRef('');
    /** 跨业务打开详情时的目标业务 ID */
    const activeSliderBizId = shallowRef<number | undefined>(undefined);
    /** 关联 Trace 打开时的目标应用名（不写回 store，避免污染宿主图表） */
    const activeSliderAppName = shallowRef<string | undefined>(undefined);
    const { mode, appName } = storeToRefs(store);
    const {
      displayColumnFields,
      defaultDisplayFields,
      fieldsWidthConfig,
      fieldsLoading,
      getCustomFieldsConfig,
      handleDisplayColumnFieldsChange,
      handleDisplayColumnResize,
    } = useExploreTableDisplayField({ mode, appName });

    /** 当前视角下的字段配置 */
    const sourceFieldConfigs = computed(() => (props.configLoading ? [] : (props.fieldListMap?.[mode.value] ?? [])));

    // 使用数据处理 hook
    const {
      tableViewData,
      tableHasScrollLoading,
      tableLoading,
      tableRefreshing,
      sortContainer,
      getExploreList,
      handleSortChange,
    } = useExploreTableData({
      commonParams: toRef(props, 'commonParams'),
      sourceFieldConfigs,
      ready: computed(
        () =>
          !fieldsLoading.value &&
          !props.configLoading &&
          !props.queryPending &&
          props.commonParams.app_name === appName.value &&
          props.commonParams.mode === mode.value
      ),
      onBackTop: () => {
        backTopRef.value?.handleBackTop?.(false);
      },
    });

    /**
     * @description 触底加载更多
     */
    const handleScrollToEnd = () => {
      getExploreList(ExploreTableLoadingEnum.SCROLL);
    };

    /**
     * @description 排序变化处理
     */
    const handleTableSortChange = sortEvent => {
      handleSortChange(sortEvent);
      emit('setUrlParams');
    };

    /**
     * @description TraceId/SpanId 点击触发回调
     * @param {'' | 'span' | 'trace'} openMode 打开的抽屉类型
     * @param {string} activeId 当前打开的 Trace ID 或 Span ID
     * @param {Object} [options] 跨业务打开时的应用与业务参数
     * @returns {void}
     */
    const handleSliderShowChange = (
      openMode: '' | 'span' | 'trace',
      activeId: string,
      options?: { appName?: string; bizId?: number }
    ) => {
      activeSliderId.value = activeId;
      sliderMode.value = openMode;
      activeSliderBizId.value = openMode ? options?.bizId : undefined;
      activeSliderAppName.value = openMode ? options?.appName : undefined;
    };

    /**
     * @description 关闭 trace 侧滑触发的回调
     * @returns {void}
     */
    const handleTraceSliderClose = () => {
      handleSliderShowChange('', '');
      emit('sliderClose');

      // 关闭 trace 侧滑时清理 `incident_query`，避免一直保留导致重复触发自动打开逻辑
      if (!route.query.incident_query) return;
      const nextQuery = { ...route.query };
      delete nextQuery.incident_query;
      router.replace({ query: nextQuery });
    };

    /**
     * @description table上方快捷筛选操作区域（ "包含" 区域中的 复选框组） 渲染方法
     *
     */
    const filtersCheckBoxGroupRender = () => {
      return (
        <Checkbox.Group
          model-value={props.checkboxFilters}
          onChange={checkedGroup => emit('checkboxFiltersChange', checkedGroup)}
        >
          {mode.value === 'span'
            ? [
                <Checkbox
                  key={TableCheckBoxFiltersEnum.RootSpan}
                  v-bk-tooltips={{
                    content: t('整个 Trace 的第一个 Span'),
                    placement: 'top',
                    theme: 'light',
                  }}
                  label={TableCheckBoxFiltersEnum.RootSpan}
                >
                  {t('根 Span')}
                </Checkbox>,
                <Checkbox
                  key={TableCheckBoxFiltersEnum.EntrySpan}
                  v-bk-tooltips={{
                    content: t('每个 Service 的第一个 Span'),
                    placement: 'top',
                    theme: 'light',
                  }}
                  label={TableCheckBoxFiltersEnum.EntrySpan}
                >
                  {t('入口 Span')}
                </Checkbox>,
              ]
            : null}
          <Checkbox label={TableCheckBoxFiltersEnum.Error}>{t('错误')}</Checkbox>
        </Checkbox.Group>
      );
    };

    // 通过故障页面跳转到 trace 检索页：自动打开 trace 详情侧滑
    watch(
      () => route.query.incident_query,
      incidentQuery => {
        if (!incidentQuery) return;

        const spanInfo = JSON.parse(decodeURIComponent(String(incidentQuery || '{}')));
        if (spanInfo?.trace_id) {
          nextTick(() => {
            // 打开trace详情侧滑
            handleSliderShowChange('trace', spanInfo.trace_id);
          });
        }
      },
      { immediate: true }
    );

    watch(
      () => props.showSlideDetail,
      val => {
        if (!val) return;
        handleSliderShowChange(val.type, val.id, { appName: val.appName, bizId: val.bizId });
      },
      {
        immediate: true,
      }
    );

    return {
      mode,
      appName,
      displayColumnFields,
      defaultDisplayFields,
      fieldsWidthConfig,
      sourceFieldConfigs,
      tableViewData,
      tableHasScrollLoading,
      tableLoading,
      tableRefreshing,
      sortContainer,
      sliderMode,
      traceOpened,
      spanOpened,
      activeSliderId,
      activeSliderBizId,
      activeSliderAppName,
      getCustomFieldsConfig,
      handleDisplayColumnFieldsChange,
      handleDisplayColumnResize,
      handleScrollToEnd,
      handleTableSortChange,
      filtersCheckBoxGroupRender,
      handleSliderShowChange,
      handleTraceSliderClose,
      t,
    };
  },
  render() {
    return (
      <div class='trace-explore-view'>
        <div class='trace-explore-view-chart'>
          <ChartWrapper collapseTitle={window.i18n.t('总览')} />
        </div>
        <div class='trace-explore-view-filter'>
          <span class='filter-label'>{this.t('包含')}：</span>
          {this.filtersCheckBoxGroupRender()}
        </div>
        <div class='trace-explore-view-table'>
          {this.tableLoading[ExploreTableLoadingEnum.BODY_SKELETON] ? (
            <TraceExploreSkeleton
              mode={this.mode}
              type='table'
            />
          ) : (
            <TraceExploreTable
              ref='traceExploreTable'
              appName={this.appName}
              commonParams={this.commonParams}
              defaultFieldKeys={this.defaultDisplayFields}
              displayFields={this.displayColumnFields}
              fieldsWidthConfig={this.fieldsWidthConfig}
              mode={this.mode}
              refreshing={this.tableRefreshing}
              sortContainer={this.sortContainer}
              sourceFieldConfigs={this.sourceFieldConfigs}
              tableData={this.tableViewData}
              tableHasScrollLoading={this.tableHasScrollLoading}
              tableLoading={this.tableLoading}
              onClearRetrievalFilter={() => this.$emit('clearRetrievalFilter')}
              onColumnResize={this.handleDisplayColumnResize}
              onConditionChange={(conditionEvent, isMergeSameKey) =>
                this.$emit('conditionChange', conditionEvent, isMergeSameKey)
              }
              onDisplayFieldChange={this.handleDisplayColumnFieldsChange}
              onScrollToEnd={this.handleScrollToEnd}
              onSliderShow={this.handleSliderShowChange}
              onSortChange={this.handleTableSortChange}
            />
          )}
        </div>
        {/* KeepAlive 无法跨 Teleport 正确 deactivate，这里用 latch 保留两个侧滑实例 */}
        <div>
          {this.traceOpened && (
            <TraceSlider
              appName={this.activeSliderAppName || this.appName}
              bizId={this.activeSliderBizId}
              isShow={this.sliderMode === 'trace'}
              traceId={this.activeSliderId}
              onSliderClose={this.handleTraceSliderClose}
            />
          )}
          {this.spanOpened && (
            <ExploreSpanSlider
              appName={this.appName}
              isShow={this.sliderMode === 'span'}
              spanId={this.activeSliderId}
              onSliderClose={() => {
                // 已切到其他抽屉时，隐藏触发的关闭不能反向清空新的 sliderMode
                if (this.sliderMode !== 'span') return;
                this.handleSliderShowChange('', '');
                this.$emit('sliderClose');
              }}
            />
          )}
        </div>
        <BackTop
          ref='backTopRef'
          class='back-to-top'
          scrollTop={100}
        >
          <i class='icon-monitor icon-BackToTop' />
        </BackTop>
      </div>
    );
  },
});
