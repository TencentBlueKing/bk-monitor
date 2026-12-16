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

import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';

import { getApplications, getFavorite } from '../services/profiling';
import { createHistoryFilters, executionKey } from '../utils/collection-history';
import { createCollectionResultsState } from '../utils/collection-results';
import { createQueryState, createViewState, defaultTimeRange, restoreQueryState } from '../utils/query';
import { useProfilingApplication, useProfilingRefresh } from './use-profiling-application';
import { useProfilingFiles } from './use-profiling-files';
import { getDefaultTimezone, updateTimezone } from '@/i18n/dayjs';
import { useAppStore } from '@/store/modules/app';

import type { Application, ProfilingFavorite, ProfilingTab, QueryState, SelectionRange } from '../types';
import type { CollectionResultSelection } from '../types/collection-history';

export type UseProfilingQueryReturn = ReturnType<typeof useProfilingQuery>;

export function useProfilingQuery() {
  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const app = useAppStore();
  // state 保存正在编辑的条件；图表只消费 submitted，避免输入过程触发请求。
  const state = shallowRef(createQueryState(getDefaultTimezone()));
  const bizId = computed(() => Number(app.bizId));
  const application = useProfilingApplication({ state, bizId });
  const { loading, error, active, bounds, resolveRange, loadService, patchView } = application;
  const applications = shallowRef<Application[]>([]);
  const initialFavorite = shallowRef<null | ProfilingFavorite>(null);
  const collectionRevision = shallowRef(0);
  const collectionBusy = shallowRef(false);
  const collectionRange = shallowRef<null | SelectionRange>(null);
  const collectionError = shallowRef('');
  const collectionActive = computed(
    () => state.value.view.tab === 'collection' && ['history', 'results'].includes(state.value.collection.tab)
  );
  let controller: AbortController;
  let disposed = false;
  let writingQuery = '';
  let initialized = false;
  let restoring = 0;
  // 采集视图的默认时间范围，只在采集视图内生效
  const collectionTimeRange: QueryState['timeRange'] = ['now-7d', 'now'];
  // 进入采集视图前的全局时间范围，离开时恢复，避免采集默认的 7 天污染应用主查询；
  // 刷新或直接打开采集链接时没有快照，回落到应用默认范围
  let timeRangeBeforeCollection: null | QueryState['timeRange'] = null;
  const pendingWrites = new Set<string>();

  const files = useProfilingFiles({ state, bizId, patch, resolveRange });

  function patch(value: Partial<QueryState>) {
    if (value.timeRange && state.value.view.tab === 'file') {
      value = { file: { ...state.value.file, pendingTimeRange: false }, ...value };
    }
    application.patch(value);
  }

  // 当前全局范围是否仍是进入采集时自动写入的默认范围
  function isCollectionDefaultRange(range: QueryState['timeRange']) {
    return range[0] === collectionTimeRange[0] && range[1] === collectionTimeRange[1];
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

  function executeQuery(refreshLabels = false, refreshTrends = true) {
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
    application.executeQuery(refreshLabels, refreshTrends);
  }

  async function initialize() {
    initialized = false;
    writingQuery = '';
    controller?.abort();
    application.reset();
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
      if (current.signal.aborted) return;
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
    application.cancel();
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
    // 首次详情尚未返回时也可选择服务，接管初始化后仍需同步地址栏。
    initialized = true;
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
    controller?.abort();
    loadService();
  }

  async function applyState(value: unknown) {
    restoring += 1;
    try {
      state.value = restoreQueryState(value, getDefaultTimezone());
      updateTimezone(state.value.timezone);
      controller?.abort();
      initialized = true;
      application.cancel();
      if (files.active.value) await files.refreshRecords(true);
      else if (active.value) await activateApplication();
    } finally {
      restoring -= 1;
      syncUrl();
    }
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
  useProfilingRefresh({
    interval: () => (active.value || files.active.value || collectionActive.value ? state.value.refreshInterval : -1),
    busy: () =>
      collectionActive.value
        ? collectionBusy.value
        : files.active.value
          ? files.refreshBusy.value || files.loading.value
          : application.refreshBusy.value || loading.value,
    refresh: () => {
      executeQuery();
      if (files.active.value) files.refreshRecords();
    },
  });
  watch([collectionActive, () => state.value.timeRange, () => state.value.timezone], () => {
    if (collectionActive.value) executeQuery();
  });
  watch(
    () => app.bizId,
    () => {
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
    controller?.abort();
  });

  return {
    ...application,
    state,
    files,
    changeTab,
    applications,
    serviceOptions: applications,
    initialFavorite,
    collectionRevision,
    collectionBusy,
    collectionRange,
    collectionError,
    collectionCreated,
    openCollectionResult,
    shareCollectionResult,
    patch,
    executeQuery,
    initialize,
    selectService,
    applyState,
  };
}
