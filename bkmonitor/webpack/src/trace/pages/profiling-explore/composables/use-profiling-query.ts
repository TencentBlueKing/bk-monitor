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
import { computed, nextTick, onMounted, onScopeDispose, shallowRef, watch } from 'vue';

import { type DateValue, DateRange } from '@blueking/date-picker';
import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';

import { getApplications, getFavorite, getLabelKeys, getLabelValues, getServiceDetail } from '../services/profiling';
import { createHistoryFilters, executionKey } from '../utils/collection-history';
import { createCollectionResultsState } from '../utils/collection-results';
import {
  buildProfileQuery,
  clampSelection,
  createQueryState,
  createViewState,
  defaultTimeRange,
  restoreQueryState,
  restoreSelection,
} from '../utils/query';
import { useProfilingFiles } from './use-profiling-files';
import { type IFilterField, type IGetValueFnParams, EFieldType, EMethod } from '@/components/retrieval-filter/typing';
import { getDefaultTimezone, updateTimezone } from '@/i18n/dayjs';
import { useAppStore } from '@/store/modules/app';

import type {
  Application,
  CompareMode,
  ProfileQuery,
  ProfileViewState,
  ProfilingFavorite,
  ProfilingTab,
  QuerySide,
  QueryState,
  SelectionRange,
  ServiceDetail,
} from '../types';
import type { CollectionResultSelection } from '../types/collection-history';

export type UseProfilingQueryReturn = ReturnType<typeof useProfilingQuery>;

export function useProfilingQuery() {
  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const app = useAppStore();
  // state 保存正在编辑的条件；图表只消费 submitted，避免输入过程触发请求。
  const state = shallowRef(createQueryState(getDefaultTimezone()));
  const submitted = shallowRef<null | ProfileQuery>(null);
  const applications = shallowRef<Application[]>([]);
  const detail = shallowRef<null | ServiceDetail>(null);
  const fields = shallowRef<IFilterField[]>([]);
  const loading = shallowRef(false);
  const error = shallowRef('');
  const labelError = shallowRef('');
  const labelsLoading = shallowRef(false);
  const initialFavorite = shallowRef<null | ProfilingFavorite>(null);
  const revision = shallowRef(0);
  const refreshBusy = shallowRef(false);
  const collectionRevision = shallowRef(0);
  const collectionBusy = shallowRef(false);
  const collectionRange = shallowRef<null | SelectionRange>(null);
  const collectionError = shallowRef('');
  const collectionActive = computed(
    () => state.value.view.tab === 'collection' && ['history', 'results'].includes(state.value.collection.tab)
  );
  const bounds = computed(() => state.value.resolvedTimeRange);
  const active = computed(() => state.value.view.tab === 'application');
  // 只有灰度开启主动采集的业务才提供采集入口
  const collectionEnabled = computed(() => (window.active_profiling_biz_list ?? []).includes(Number(app.bizId)));
  let controller: AbortController;
  let labelController: AbortController;
  let valueController = new AbortController();
  let timer: ReturnType<typeof setTimeout>;
  let disposed = false;
  let writingQuery = '';
  let initialized = false;
  let restoring = 0;
  let filterQueryPending = false;
  // 采集视图的默认时间范围，只在采集视图内生效
  const collectionTimeRange: QueryState['timeRange'] = ['now-7d', 'now'];
  // 进入采集视图前的全局时间范围，离开时恢复，避免采集默认的 7 天污染应用主查询；
  // 刷新或直接打开采集链接时没有快照，回落到应用默认范围
  let timeRangeBeforeCollection: null | QueryState['timeRange'] = null;
  const pendingWrites = new Set<string>();
  const valueCache = new Map<string, Promise<string[]>>();

  const serviceOptions = applications;
  const files = useProfilingFiles({ state, bizId: computed(() => Number(app.bizId)), patch, resolveRange });

  function patch(value: Partial<QueryState>) {
    state.value = {
      ...state.value,
      // 改变全局时间后旧边界不再有效，URL 应使用新时间；单纯切视图沿用查询现场。
      ...(value.timeRange || value.timezone ? { resolvedTimeRange: null } : {}),
      ...(value.timeRange && state.value.view.tab === 'file'
        ? { file: { ...state.value.file, pendingTimeRange: false } }
        : {}),
      ...value,
    };
  }

  function patchView(value: Partial<ProfileViewState>) {
    patch({ view: { ...state.value.view, ...value } });
  }

  // 当前全局范围是否仍是进入采集时自动写入的默认范围
  function isCollectionDefaultRange(range: QueryState['timeRange']) {
    return range[0] === collectionTimeRange[0] && range[1] === collectionTimeRange[1];
  }

  function changeFilters(
    value: Partial<Pick<QueryState, 'commonWhere' | 'comparisonCommonWhere' | 'comparisonWhere' | 'where'>>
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

  function syncUrl() {
    if (!initialized || restoring || loading.value || disposed) return;
    try {
      // 时间表达式原样写入，刷新后仍能回填“近 N 分钟/小时”；resolvedTimeRange 记录本次绝对边界，供框选随相对时间平移。
      const snapshot = JSON.stringify({ ...state.value, resolvedTimeRange: bounds.value || resolveRange() });
      if (snapshot === route.query.profiling || snapshot === writingQuery) return;
      writingQuery = snapshot;
      pendingWrites.add(snapshot);
      router
        .replace({ query: { ...route.query, profiling: snapshot } })
        .catch(() => {
          if (writingQuery === snapshot) writingQuery = '';
        })
        .finally(async () => {
          await nextTick();
          pendingWrites.delete(snapshot);
        });
    } catch {
      // 输入中的无效时间不覆盖上一个可用链接，执行查询时会展示具体错误。
    }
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
    if (collectionActive.value) {
      try {
        const range = resolveRange();
        collectionRange.value = range;
        patch({ resolvedTimeRange: range });
        collectionRevision.value += 1;
        collectionError.value = '';
        syncUrl();
      } catch (e) {
        collectionRange.value = null;
        collectionError.value = t((e as Error).message);
      }
      return;
    }
    if (files.active.value) {
      files.executeQuery(refreshLabels);
      if (refreshLabels) files.refreshRecords();
      return;
    }
    if (!active.value) return;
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
      const query = buildProfileQuery(next, Number(app.bizId), range);
      state.value = next;
      submitted.value = query;
      // 参数未变的手动/定时刷新也需要重取趋势；框选不会递增此版本号。
      if (refreshTrends) revision.value += 1;
      error.value = '';
      syncUrl();
      if (refreshLabels || !fields.value.length) loadLabels();
    } catch (e) {
      submitted.value = null;
      error.value = t((e as Error).message);
    }
  }

  async function loadService() {
    controller?.abort();
    labelController?.abort();
    valueController.abort();
    controller = new AbortController();
    const current = controller;
    submitted.value = null;
    detail.value = null;
    fields.value = [];
    labelsLoading.value = false;
    error.value = '';
    loading.value = false;
    if (!state.value.appName || !state.value.serviceName) return;
    loading.value = true;
    try {
      const [start, end] = resolveRange();
      const result = await getServiceDetail(
        {
          bk_biz_id: Number(app.bizId),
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

  // 未灰度主动采集的业务忽略链接/收藏中的采集视图，避免挂载采集页并触发其请求。
  function guardCollectionTab(next: QueryState): QueryState {
    if (next.view.tab !== 'collection' || collectionEnabled.value) {
      return next;
    }
    return { ...next, view: { ...next.view, tab: 'application' } };
  }

  async function initialize() {
    initialized = false;
    writingQuery = '';
    controller?.abort();
    controller = new AbortController();
    const current = controller;
    loading.value = true;
    error.value = '';
    files.reset();
    try {
      let next = createQueryState(getDefaultTimezone());
      // URL 中的完整查询优先于收藏 ID，保证用户修改收藏后的分享链接可准确恢复。
      if (typeof route.query.profiling === 'string') {
        next = restoreQueryState(JSON.parse(route.query.profiling), next.timezone);
      } else if (route.query.favorite_id) {
        const favorite = await getFavorite(Number(route.query.favorite_id), current.signal);
        if (current.signal.aborted) return;
        if (!favorite.config?.profiling) throw new Error(t('收藏配置无效'));
        initialFavorite.value = favorite;
        next = restoreQueryState(favorite.config.profiling, next.timezone);
      }
      next = guardCollectionTab(next);
      state.value = next;
      updateTimezone(next.timezone);
      if (next.view.tab !== 'application') {
        loading.value = false;
        if (next.view.tab === 'file') await files.refreshRecords(true);
        if (current.signal.aborted) return;
        initialized = true;
        syncUrl();
        return;
      }
      const result = await getApplications(Number(app.bizId), current.signal);
      if (current.signal.aborted) return;
      applications.value = result;
      if (!next.appName) {
        const first = result.find(item => item.services.length);
        next.appName = first?.app_name || '';
        next.serviceName = first?.services[0]?.name || '';
      }
      state.value = next;
      updateTimezone(next.timezone);
      if (
        next.appName &&
        !result.some(item => item.app_name === next.appName && item.services.some(s => s.name === next.serviceName))
      ) {
        throw new Error(t('选择的应用服务不存在，请重新选择'));
      }
      loading.value = false;
      await loadService();
      initialized = true;
      syncUrl();
    } catch (e) {
      if (!current.signal.aborted) {
        initialized = true;
        error.value = (e as Error)?.message || t('应用服务加载失败，请重试');
        loading.value = false;
      }
    }
  }

  async function changeTab(tab: ProfilingTab) {
    if (state.value.view.tab === tab) return;
    controller?.abort();
    labelController?.abort();
    valueController.abort();
    loading.value = false;
    initialized = true;
    const previousTab = state.value.view.tab;
    if (tab === 'collection' && previousTab !== 'collection') {
      timeRangeBeforeCollection = state.value.timeRange;
      patch({ timeRange: [...collectionTimeRange] });
    } else if (previousTab === 'collection' && tab !== 'collection') {
      // 只在全局范围仍是进入采集时自动写入的默认范围时恢复；用户手改过的范围保留
      if (isCollectionDefaultRange(state.value.timeRange)) {
        patch({ timeRange: [...(timeRangeBeforeCollection ?? defaultTimeRange)] });
      }
      timeRangeBeforeCollection = null;
    }
    patchView({ tab });
    if (tab === 'file') {
      await files.refreshRecords(true);
    } else if (tab === 'application') {
      await activateApplication();
    }
  }

  async function activateApplication() {
    if (!applications.value.length) {
      controller = new AbortController();
      const current = controller;
      loading.value = true;
      try {
        const result = await getApplications(Number(app.bizId), current.signal);
        if (current.signal.aborted) return;
        applications.value = result;
      } catch (e) {
        if (!current.signal.aborted) error.value = (e as Error)?.message || t('应用服务加载失败，请重试');
        return;
      } finally {
        if (!current.signal.aborted) loading.value = false;
      }
    }
    if (!state.value.appName) {
      const first = applications.value.find(item => item.services.length);
      patch({ appName: first?.app_name || '', serviceName: first?.services[0]?.name || '' });
    }
    await loadService();
  }

  function selectService(value: string[]) {
    // 忽略初始化空值和组件重复回填，避免取消初始化请求或清空已有筛选条件。
    if (value.length !== 2 || !value[0] || !value[1]) return;
    if (value[0] === state.value.appName && value[1] === state.value.serviceName) return;
    patch({
      appName: value[0],
      serviceName: value[1],
      dataType: '',
      where: [],
      commonWhere: [],
      comparisonWhere: [],
      comparisonCommonWhere: [],
      baselineRange: null,
      comparisonRange: null,
    });
    loadService();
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

  async function applyState(value: unknown) {
    restoring += 1;
    try {
      state.value = guardCollectionTab(restoreQueryState(value, getDefaultTimezone()));
      updateTimezone(state.value.timezone);
      controller?.abort();
      labelController?.abort();
      valueController.abort();
      loading.value = false;
      if (files.active.value) await files.refreshRecords(true);
      else if (active.value) await activateApplication();
    } finally {
      restoring -= 1;
      syncUrl();
    }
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

  function scheduleRefresh() {
    clearTimeout(timer);
    if (
      disposed ||
      (!active.value && !files.active.value && !collectionActive.value) ||
      state.value.refreshInterval < 60000
    )
      return;
    timer = setTimeout(() => {
      if (
        !document.hidden &&
        !(collectionActive.value
          ? collectionBusy.value
          : files.active.value
            ? files.refreshBusy.value || files.loading.value
            : refreshBusy.value)
      ) {
        executeQuery();
        if (files.active.value) files.refreshRecords();
      }
      scheduleRefresh();
    }, state.value.refreshInterval);
  }

  function collectionCreated() {
    patch({
      collection: {
        ...state.value.collection,
        tab: 'history',
        history: createHistoryFilters(),
        historyTaskId: null,
        historyTaskName: '',
        result: null,
        results: createCollectionResultsState(),
      },
    });
  }

  // 打开结果与分享结果共用同一份「结果 tab 落地状态」，避免调整落地字段时两处漂移
  function resultCollection(result: CollectionResultSelection) {
    return {
      ...state.value.collection,
      tab: 'results' as const,
      result,
      results: {
        ...state.value.collection.results,
        execution: executionKey(result),
        filters: createHistoryFilters(),
        dataType: '',
        view: createViewState(),
      },
    };
  }

  function openCollectionResult(result: CollectionResultSelection, newPage: boolean) {
    const collection = resultCollection(result);
    if (!newPage) {
      patch({ collection });
      return;
    }
    const range = bounds.value || resolveRange();
    const snapshot = { ...state.value, collection, timeRange: range, resolvedTimeRange: range };
    const { href } = router.resolve({
      path: route.path,
      query: { ...route.query, profiling: JSON.stringify(snapshot) },
    });
    window.open(`${location.pathname}?bizId=${app.bizId}${href}`, '_blank', 'noopener,noreferrer');
  }

  // 从执行详情叠加层分享时带上结果选择，打开链接直接定位到结果页对应主机的采集结果侧弹
  function shareCollectionResult(result?: CollectionResultSelection | null) {
    const range = bounds.value || resolveRange();
    const collection = result ? resultCollection(result) : state.value.collection;
    const snapshot = { ...state.value, collection, timeRange: range, resolvedTimeRange: range };
    const { href } = router.resolve({
      path: route.path,
      query: { ...route.query, profiling: JSON.stringify(snapshot) },
    });
    let failed = false;
    copyText(`${location.origin}${location.pathname}?bizId=${app.bizId}${href}`, (message: string) => {
      failed = true;
      Message({ theme: 'error', message });
    });
    if (!failed) Message({ theme: 'success', message: t('复制成功') });
  }

  // 展示状态与未提交的筛选条件同样可分享，但不驱动数据请求。
  watch([state, loading], syncUrl, { flush: 'post' });
  watch(() => [state.value.refreshInterval, state.value.view.tab, state.value.collection.tab], scheduleRefresh);
  watch([collectionActive, () => state.value.timeRange, () => state.value.timezone], () => {
    if (collectionActive.value) executeQuery();
  });
  watch(
    () => app.bizId,
    () => {
      submitted.value = null;
      applications.value = [];
      initialFavorite.value = null;
      initialize();
    }
  );
  watch([() => route.query.profiling, () => route.query.favorite_id], ([value]) => {
    if (!initialized || pendingWrites.has(value as string) || value === writingQuery) return;
    writingQuery = '';
    if (typeof value !== 'string') {
      initialize();
      return;
    }
    try {
      applyState(JSON.parse(value)).catch(() => {
        error.value = t('查询参数无效');
      });
    } catch {
      error.value = t('查询参数无效');
    }
  });
  onMounted(initialize);
  onScopeDispose(() => {
    disposed = true;
    clearTimeout(timer);
    controller?.abort();
    labelController?.abort();
    valueController.abort();
  });

  return {
    state,
    files,
    changeTab,
    active,
    collectionEnabled,
    submitted,
    applications,
    serviceOptions,
    detail,
    fields,
    loading,
    error,
    labelError,
    labelsLoading,
    initialFavorite,
    revision,
    refreshBusy,
    collectionRevision,
    collectionBusy,
    collectionRange,
    collectionError,
    collectionCreated,
    openCollectionResult,
    shareCollectionResult,
    bounds,
    // 只解析不写页面状态，供采集历史列表每次查询刷新时间边界
    resolveRange,
    patch,
    patchView,
    changeFilters,
    executeQuery,
    initialize,
    loadLabels,
    selectService,
    selectDataType,
    changeMode,
    selectRange,
    applyState,
    getFieldValues,
  };
}
