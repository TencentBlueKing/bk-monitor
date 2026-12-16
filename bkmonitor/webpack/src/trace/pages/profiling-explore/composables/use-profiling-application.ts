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
import { type Ref, computed, nextTick, onScopeDispose, shallowRef, watch } from 'vue';

import { type DateValue, DateRange } from '@blueking/date-picker';
import { useI18n } from 'vue-i18n';

import { getLabelKeys, getLabelValues, getServiceDetail } from '../services/profiling';
import { buildProfileQuery, clampSelection, restoreSelection } from '../utils/application-query';
import { type IFilterField, type IGetValueFnParams, EFieldType, EMethod } from '@/components/retrieval-filter/typing';

import type {
  ApplicationQueryState,
  CompareMode,
  ProfileQuery,
  ProfileViewState,
  QuerySide,
  SelectionRange,
  ServiceDetail,
} from '../types';

export type UseProfilingApplicationReturn = ReturnType<typeof useProfilingApplication>;

/** 入口负责提供应用、服务和时间。图表只消费已提交条件，不依赖路由或页面其他页签。 */
export function useProfilingApplication({ state, bizId }: { bizId: Ref<number>; state: Ref<ApplicationQueryState> }) {
  const { t } = useI18n();
  const submitted = shallowRef<null | ProfileQuery>(null);
  const detail = shallowRef<null | ServiceDetail>(null);
  const fields = shallowRef<IFilterField[]>([]);
  const loading = shallowRef(false);
  const error = shallowRef('');
  const labelError = shallowRef('');
  const labelsLoading = shallowRef(false);
  const revision = shallowRef(0);
  const refreshBusy = shallowRef(false);
  const bounds = computed(() => state.value.resolvedTimeRange);
  const active = computed(() => state.value.view.tab === 'application');
  let controller: AbortController;
  let labelController: AbortController;
  let valueController = new AbortController();
  let disposed = false;
  let filterQueryPending = false;
  const valueCache = new Map<string, Promise<string[]>>();

  function patch(value: Partial<ApplicationQueryState>) {
    state.value = {
      ...state.value,
      // 改变全局时间后旧边界不再有效，URL 应使用新时间；单纯切视图沿用查询现场。
      ...(value.timeRange || value.timezone ? { resolvedTimeRange: null } : {}),
      ...value,
    };
  }

  function patchView(value: Partial<ProfileViewState>) {
    patch({ view: { ...state.value.view, ...value } });
  }

  function changeFilters(
    value: Partial<Pick<ApplicationQueryState, 'commonWhere' | 'comparisonCommonWhere' | 'comparisonWhere' | 'where'>>
  ) {
    if (
      Object.entries(value).every(
        ([key, conditions]) => JSON.stringify(state.value[key]) === JSON.stringify(conditions)
      )
    )
      return;
    patch(value);
    if (filterQueryPending) return;
    filterQueryPending = true;
    // 常驻条件转回搜索框会连续发出两次变更；等本轮状态更新完成后只查询一次。
    nextTick(() => {
      if (filterQueryPending && !disposed) executeQuery();
    });
  }

  function resolveRange(): SelectionRange {
    const range = new DateRange(state.value.timeRange as DateValue, 'YYYY-MM-DD HH:mm:ssZZ', state.value.timezone);
    const start = range.startDate?.valueOf();
    const end = range.endDate?.valueOf();
    if (!range.isValidate || !Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
      throw new Error('请选择有效的时间范围');
    }
    return [start, end];
  }

  async function loadLabels() {
    // 标签值缓存只属于当前查询；更新字段时同时取消旧值请求，避免跨服务复用。
    labelController?.abort();
    valueController.abort();
    valueController = new AbortController();
    valueCache.clear();
    labelController = new AbortController();
    const current = labelController;
    labelError.value = '';
    labelsLoading.value = false;
    if (!submitted.value) return;
    labelsLoading.value = true;
    try {
      const keys = await getLabelKeys(submitted.value, current.signal);
      if (current.signal.aborted) return;
      fields.value = keys
        .filter(key => !['start', 'end', '__proto__', 'constructor', 'prototype'].includes(key))
        .map(key => ({
          name: key,
          alias: key,
          type: EFieldType.keyword,
          isEnableOptions: true,
          methods: [{ value: EMethod.eq, alias: '=' }],
        }));
    } catch (_e) {
      if (!current.signal.aborted) labelError.value = t('标签加载失败，请重试');
    } finally {
      if (!current.signal.aborted) labelsLoading.value = false;
    }
  }

  function executeQuery(refreshLabels = false, refreshTrends = true) {
    // 搜索按钮/快捷键已提交时，取消本轮条件变更排队的查询。
    filterQueryPending = false;
    if (!active.value || !detail.value?.data_types.length) return;
    if (!state.value.appName || !state.value.serviceName || !state.value.dataType || loading.value) return;
    try {
      // 框选沿用已提交的绝对时间边界；重新解析 now 会让两侧选区和趋势发生漂移。
      const range = !refreshTrends && bounds.value ? bounds.value : resolveRange();
      const next = {
        ...state.value,
        baselineRange: restoreSelection(state.value, state.value.baselineRange, range),
        comparisonRange: restoreSelection(state.value, state.value.comparisonRange, range),
        resolvedTimeRange: range,
      };
      if (next.mode === 'time') {
        // 首次进入或重置某侧选区时，默认将全局时间平分为查询项和对比项。
        const middle = Math.floor((range[0] + range[1]) / 2);
        next.baselineRange ||= [range[0], middle];
        next.comparisonRange ||= [middle, range[1]];
      }
      const query = buildProfileQuery(next, bizId.value, range);
      state.value = next;
      submitted.value = query;
      // 参数未变的手动/定时刷新也需要重取趋势；框选不会递增此版本号。
      if (refreshTrends) revision.value += 1;
      error.value = '';
      if (refreshLabels || !fields.value.length) loadLabels();
    } catch (e) {
      submitted.value = null;
      error.value = t((e as Error).message);
    }
  }

  function cancel() {
    filterQueryPending = false;
    controller?.abort();
    labelController?.abort();
    valueController.abort();
    valueCache.clear();
    labelsLoading.value = false;
    loading.value = false;
  }

  function reset() {
    cancel();
    submitted.value = null;
    detail.value = null;
    fields.value = [];
    labelError.value = '';
    error.value = '';
    refreshBusy.value = false;
  }

  async function loadService() {
    reset();
    controller = new AbortController();
    const current = controller;
    if (!state.value.appName || !state.value.serviceName) return;
    loading.value = true;
    try {
      const [start, end] = resolveRange();
      const result = await getServiceDetail(
        {
          bk_biz_id: bizId.value,
          app_name: state.value.appName,
          service_name: state.value.serviceName,
          start_time: Math.floor(start / 1000),
          end_time: Math.floor(end / 1000),
        },
        current.signal
      );
      if (current.signal.aborted) return;
      detail.value = result;
      const selectedType = result.data_types.find(item => item.key === state.value.dataType);
      const dataType = selectedType || result.data_types[0];
      if (dataType) {
        patch({
          dataType: dataType.key,
          aggregation: selectedType ? state.value.aggregation : dataType.default_agg_method || 'SUM',
        });
      }
      loading.value = false;
      if (dataType) executeQuery(true);
    } catch (e) {
      if (!current.signal.aborted) error.value = (e as Error)?.message || t('应用服务加载失败，请重试');
    } finally {
      if (!current.signal.aborted) loading.value = false;
    }
  }

  function selectDataType(value: string) {
    const item = detail.value?.data_types.find(item => item.key === value);
    if (!item) return;
    patch({ dataType: value, aggregation: item.default_agg_method || 'SUM' });
    executeQuery(true);
  }

  function changeMode(mode: CompareMode) {
    patch({ mode, baselineRange: null, comparisonRange: null });
    if (mode !== 'none' && state.value.view.graphMode === 'callgraph') patchView({ graphMode: 'combined' });
    executeQuery();
  }

  function selectRange(side: QuerySide, range: null | SelectionRange) {
    if (!bounds.value) return;
    patch({
      [side === 'baseline' ? 'baselineRange' : 'comparisonRange']: range && clampSelection(range, bounds.value),
    });
    executeQuery(false, false);
  }

  async function getFieldValues(params: IGetValueFnParams) {
    const field = params.fields?.[0];
    if (!submitted.value || !field) return { count: 0, list: [] };
    const search = String(params.where?.find(item => item.key === field)?.value?.[0] ?? '').toLowerCase();
    const current = valueController;
    const limit = Math.max(params.limit || 50, 50);
    const key = `${field}:${limit}`;
    let request = valueCache.get(key);
    if (!request) {
      // 缓存 Promise 合并两侧筛选器的并发请求，搜索词在返回列表上本地过滤。
      request = getLabelValues(submitted.value, field, limit, valueController.signal);
      valueCache.set(key, request);
    }
    try {
      const values = await request;
      if (current.signal.aborted) return { count: 0, list: [] };
      const matched = values.filter(value => !search || value.toLowerCase().includes(search));
      return {
        count: values.length === limit ? limit + 1 : matched.length,
        list: matched.map(value => ({ id: value, name: value })),
      };
    } catch {
      if (!current.signal.aborted) {
        valueCache.delete(key);
        labelError.value = t('标签值加载失败，请重试');
      }
      return { count: 0, list: [] };
    }
  }

  onScopeDispose(() => {
    disposed = true;
    cancel();
  });

  return {
    state,
    active,
    bounds,
    submitted,
    revision,
    refreshBusy,
    detail,
    fields,
    loading,
    error,
    labelsLoading,
    labelError,
    resolveRange,
    patch,
    patchView,
    changeFilters,
    executeQuery,
    loadService,
    loadLabels,
    selectDataType,
    changeMode,
    selectRange,
    getFieldValues,
    cancel,
    reset,
  };
}

/** 每个入口仅安装一次刷新调度，切换页签、关闭刷新和卸载时清理旧定时器。 */
export function useProfilingRefresh({
  interval,
  busy,
  refresh,
}: {
  busy: () => boolean;
  interval: () => number;
  refresh: () => void;
}) {
  watch(
    interval,
    (delay, _, onCleanup) => {
      if (!Number.isFinite(delay) || delay < 60000) return;
      const timer = setInterval(() => {
        if (!document.hidden && !busy()) refresh();
      }, delay);
      onCleanup(() => clearInterval(timer));
    },
    { immediate: true }
  );
}
