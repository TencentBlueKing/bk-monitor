import { type PropType, computed, defineComponent, onScopeDispose, watch } from 'vue';

import { Button, Radio } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useProfileResults } from '../composables/use-profile-results';
import { getExportUrl } from '../services/profiling';
import ProfileVisualization from './profile-visualization/profile-visualization';
import ProfilingFilter from './profiling-filter';
import ProfilingTrend from './profiling-trend';

import type { UseProfilingApplicationReturn } from '../composables/use-profiling-application';
import type { ApplicationQueryState, SelectionRange } from '../types';

export default defineComponent({
  name: 'ProfilingApplication',
  props: {
    query: { type: Object as PropType<UseProfilingApplicationReturn>, required: true },
    selectedFavorite: { type: Object as PropType<Pick<ApplicationQueryState, 'commonWhere' | 'where'>>, default: null },
    onFavorite: Function as PropType<(edit: boolean) => void>,
    lockTimeRange: Boolean,
    readonly: Boolean,
    onZoom: Function as PropType<(range: SelectionRange) => void>,
    resolveTraceHref: Function as PropType<(query: Record<string, string>) => string>,
  },
  setup(props) {
    const { t } = useI18n();
    const { query } = props;
    const results = useProfileResults({
      query: query.submitted,
      graphMode: computed({
        get: () => query.state.value.view.graphMode,
        set: graphMode => query.patchView({ graphMode }),
      }),
      traceMode: computed({
        get: () => query.state.value.view.traceMode,
        set: traceMode => query.patchView({ traceMode }),
      }),
      active: query.active,
      revision: query.revision,
      timeComparison: computed(() => query.state.value.mode === 'time'),
    });
    watch(
      [results.graphLoading, results.trendLoading],
      ([graph, trend]) => {
        query.refreshBusy.value = graph || trend;
      },
      { immediate: true }
    );
    onScopeDispose(() => {
      query.refreshBusy.value = false;
    });
    const combinedSeries = computed(() =>
      results.trends.value.flatMap((result, index) =>
        result.series.map(series => ({
          ...series,
          alias:
            query.state.value.mode !== 'none'
              ? results.trends.value.length === 2
                ? t(index === 0 ? '查询项' : '对比项')
                : series.dimensions?.device_name
              : series.target,
        }))
      )
    );
    function zoom(range: SelectionRange) {
      if (props.lockTimeRange) return;
      if (props.onZoom) {
        props.onZoom(range);
        return;
      }
      query.patch({ timeRange: range, baselineRange: null, comparisonRange: null });
      query.executeQuery(true);
    }
    function exportProfile() {
      if (!query.submitted.value) return;
      const link = document.createElement('a');
      link.href = getExportUrl(query.submitted.value);
      link.click();
    }
    return { t, results, combinedSeries, zoom, exportProfile };
  },
  render() {
    const q = this.query;
    const r = this.results;
    const state = q.state.value;
    const comparingTime = state.mode === 'time';
    // 筛选条只依赖服务详情是否加载成功；时间范围内无数据时仍保留筛选和常驻设置。
    const filterVisible = q.loading.value || !!q.detail.value;
    const filterLoading = q.loading.value || (q.labelsLoading.value && !q.fields.value.length);
    const residentKey = `${state.appName}_${state.serviceName}_PROFILING`;
    const dataOptions = q.loading.value ? (
      <div
        class='profiling-data-options profiling-options-skeleton'
        aria-hidden='true'
      >
        <i class='skeleton-element' />
        <i class='skeleton-element' />
      </div>
    ) : (
      !!q.detail.value?.data_types.length && (
        <div class='profiling-data-options'>
          <div>
            <span>{this.t('数据类型')}:</span>
            <Radio.Group
              modelValue={state.dataType}
              size='small'
              onChange={q.selectDataType}
            >
              {q.detail.value.data_types.map(type => (
                <Radio.Button
                  key={type.key}
                  label={type.key}
                >
                  {type.name}
                </Radio.Button>
              ))}
            </Radio.Group>
          </div>
          <div>
            <span>{this.t('汇聚方法')}:</span>
            <Radio.Group
              modelValue={state.aggregation}
              size='small'
              onChange={aggregation => {
                q.patch({ aggregation });
                q.executeQuery();
              }}
            >
              {['AVG', 'SUM', 'LAST'].map(method => (
                <Radio.Button
                  key={method}
                  label={method}
                >
                  {method}
                </Radio.Button>
              ))}
            </Radio.Group>
          </div>
        </div>
      )
    );
    return (
      <div class='profiling-application'>
        {filterVisible && (
          <ProfilingFilter
            commonWhere={state.commonWhere}
            configKey={`${residentKey}_RESIDENT_SETTING`}
            fields={q.fields.value}
            getValues={q.getFieldValues}
            label={state.mode !== 'none' ? this.t('查询项') : ''}
            loading={filterLoading}
            persistResident={!this.readonly}
            showFavorite={!!this.onFavorite}
            selectedFavorite={this.selectedFavorite}
            where={state.where}
            onChange={where => q.changeFilters({ where })}
            onCommonChange={commonWhere => q.changeFilters({ commonWhere })}
            onFavorite={this.onFavorite}
            onSearch={() => q.executeQuery()}
          />
        )}
        {filterVisible && state.mode !== 'none' && (
          <ProfilingFilter
            commonWhere={state.comparisonCommonWhere}
            configKey={`${residentKey}_COMPARISON_RESIDENT_SETTING`}
            fields={q.fields.value}
            getValues={q.getFieldValues}
            label={this.t('对比项')}
            loading={filterLoading}
            persistResident={!this.readonly}
            showFavorite={!!this.onFavorite}
            placeholder={this.t('请选择对比条件')}
            where={state.comparisonWhere}
            onChange={comparisonWhere => q.changeFilters({ comparisonWhere })}
            onCommonChange={comparisonCommonWhere => q.changeFilters({ comparisonCommonWhere })}
            onFavorite={this.onFavorite}
            onSearch={() => q.executeQuery()}
          />
        )}
        {q.labelError.value && (
          <div class='profiling-inline-error'>
            {q.labelError.value}
            <Button
              theme='primary'
              text
              onClick={q.loadLabels}
            >
              {this.t('重试')}
            </Button>
          </div>
        )}
        <div
          class='profiling-results'
          aria-busy={q.loading.value}
        >
          {this.$slots.tools ? (
            <div class='profiling-options-row'>
              {dataOptions}
              {this.$slots.tools()}
            </div>
          ) : (
            dataOptions
          )}
          {q.submitted.value || q.loading.value ? (
            <>
              <div class={['profiling-trends', { 'time-comparison': comparingTime }]}>
                {comparingTime ? (
                  (['baseline', 'comparison'] as const).map((side, index) => (
                    <ProfilingTrend
                      key={side}
                      defaultRange={
                        q.bounds.value
                          ? index === 0
                            ? [q.bounds.value[0], Math.floor((q.bounds.value[0] + q.bounds.value[1]) / 2)]
                            : [Math.floor((q.bounds.value[0] + q.bounds.value[1]) / 2), q.bounds.value[1]]
                          : null
                      }
                      bounds={q.bounds.value}
                      color={index === 0 ? '#3a84ff' : '#ea3636'}
                      error={r.trendError.value}
                      loading={q.loading.value || r.trendLoading.value}
                      range={side === 'baseline' ? state.baselineRange : state.comparisonRange}
                      series={r.trends.value[index]?.series || []}
                      timezone={state.timezone}
                      title={this.t(index === 0 ? '查询项' : '对比项')}
                      selection
                      onRetry={r.retryTrends}
                      onSelect={range => q.selectRange(side, range)}
                    />
                  ))
                ) : (
                  <ProfilingTrend
                    appName={state.appName}
                    bounds={q.bounds.value}
                    collapsed={state.view.trendCollapsed}
                    error={r.trendError.value}
                    legend={state.view.legend}
                    loading={q.loading.value || r.trendLoading.value}
                    lockTimeRange={this.lockTimeRange}
                    resolveTraceHref={this.resolveTraceHref}
                    series={this.combinedSeries}
                    timezone={state.timezone}
                    trace={r.traceMode.value}
                    onCollapseChange={trendCollapsed => q.patchView({ trendCollapsed })}
                    onLegendChange={legend => q.patchView({ legend })}
                    onRetry={r.retryTrends}
                    onTraceChange={value => {
                      r.traceMode.value = value;
                    }}
                    onZoom={this.zoom}
                  />
                )}
              </div>
              <ProfileVisualization
                callGraph={r.callGraph.value}
                compared={state.mode !== 'none'}
                data={r.graph.value}
                dataType={state.dataType.split('/')[0]}
                error={r.graphError.value}
                loading={q.loading.value || r.graphLoading.value}
                mode={r.graphMode.value}
                view={state.view}
                onExport={this.exportProfile}
                onModeChange={mode => {
                  r.graphMode.value = mode;
                }}
                onRetry={r.retryGraph}
                onViewChange={q.patchView}
              />
            </>
          ) : q.error.value ? (
            this.$slots.error?.()
          ) : (
            this.$slots.empty?.()
          )}
        </div>
      </div>
    );
  },
});
