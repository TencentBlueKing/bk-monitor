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
import { type WatchSource, computed, nextTick, onScopeDispose, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import type { SelectionRange } from '../types';

// 距底部多少像素内视为触底，触发加载下一页
const SCROLL_END_THRESHOLD = 80;
// 触底加载后视口上移的像素，需大于触底阈值才能跳出触底区间
const SCROLL_BACK_DISTANCE = 120;

// 列表存在过渡态行时静默刷新的间隔，静默刷新不展示 loading
const SILENT_REFRESH_INTERVAL = 5000;
// 同一列表连续静默刷新的上限：采集时长最长 300s（60 轮），结束后还会进入 parsing，
// 取 90 轮（450s）覆盖整段过渡态，避免采集未结束就停止轮询
const SILENT_REFRESH_LIMIT = 90;

/** 单页请求结果；hasMore 缺省时按分页大小判断是否还有下一页 */
export interface PagedListPage<T> {
  data: T[];
  hasMore?: boolean;
  total?: null | number;
}

export interface UsePagedListOptions<T> {
  /** 请求失败且后端未给出 message 时的兜底文案 */
  errorMessage: string;
  /** 分页大小，同时用于判断是否还有下一页 */
  pageSize: number;
  /** 触发重新查询的响应式来源 */
  watchSources: WatchSource[];
  /** 列表存在过渡态行时开启静默轮询，返回 true 时按间隔静默刷新 */
  hasPending: (rows: T[]) => boolean;
  /** 每次重新查询时重置业务侧派生状态，如后端下发的列定义 */
  onReset?: () => void;
  /** 静默轮询的额外阻塞条件，如提交操作进行中 */
  pollBlocked?: () => boolean;
  range: () => null | SelectionRange;
  /** 拉取一页；单页模式下只会以 offset 0 调用一次 */
  requestPage: (context: {
    offset: number;
    range: null | SelectionRange;
    signal: AbortSignal;
  }) => Promise<PagedListPage<T>>;
  /** 重新解析时间表达式；相对时间在每次查询时取最新边界 */
  resolveRange?: () => SelectionRange | undefined;
  rowKey: (row: T) => string;
  /** 单页模式：不分页，静默刷新只重拉一页，如结果页的执行范围 */
  singlePage?: () => boolean;
}

/**
 * 分页列表复用：分页加载、触底补页与过渡态静默轮询合并为一份实现。
 * 数据源、行 key、时间边界与轮询条件由各列表注入，翻页与刷新语义保持一致。
 */
export function usePagedList<T>(options: UsePagedListOptions<T>) {
  const { t } = useI18n();
  const rows = shallowRef<T[]>([]);
  const loading = shallowRef(false);
  // 当前筛选条件下的结果总数，由后端下发；未下发时保持 null，不展示统计行
  const total = shallowRef<null | number>(null);
  const error = shallowRef('');
  const hasMore = shallowRef(false);
  // 自动补页是否继续：某页没有带来新行时暂停，避免后端重复返回同一页时空转
  const canAutoFill = shallowRef(true);
  // 触底加载的滚动容器，由组件绑定
  const scrollContainer = shallowRef<HTMLElement>();
  let controller: AbortController | undefined;
  // 静默刷新独立于主动请求，不参与 loading，失败也不影响列表状态
  let silentController: AbortController | null = null;
  let offset = 0;
  // 当前列表数据对应的时间边界；翻页沿用同一边界保证窗口一致，静默刷新时会更新为最新解析结果
  let pageRange: null | SelectionRange = null;

  const singlePage = () => options.singlePage?.() ?? false;

  function abortSilentRefresh() {
    silentController?.abort();
    silentController = null;
  }

  // 时间表达式无效时回退到已提交的绝对范围，避免查询时抛错
  function currentRange(): null | SelectionRange {
    try {
      return options.resolveRange?.() || options.range();
    } catch {
      return options.range();
    }
  }

  async function fetchPage() {
    // 主动加载优先：取消进行中的静默刷新，避免两处同时改写列表
    abortSilentRefresh();
    const queryRange = pageRange;
    if (loading.value || (!queryRange && !singlePage())) return;
    controller = new AbortController();
    const current = controller;
    loading.value = true;
    error.value = '';
    try {
      const result = await options.requestPage({ offset, range: queryRange, signal: current.signal });
      if (current.signal.aborted) return;
      const known = new Set(rows.value.map(options.rowKey));
      const added = result.data.filter(row => {
        const key = options.rowKey(row);
        if (known.has(key)) return false;
        known.add(key);
        return true;
      });
      rows.value = [...rows.value, ...added];
      offset += result.data.length;
      if (typeof result.total === 'number') total.value = result.total;
      // 是否还有更多仍按分页语义判断；「本页没有新增行」不等于「没有更多数据」，只用来暂停自动补页
      hasMore.value = result.hasMore ?? result.data.length === options.pageSize;
      canAutoFill.value = added.length > 0;
    } catch (e) {
      if (!current.signal.aborted) error.value = (e as Error)?.message || t(options.errorMessage);
    } finally {
      if (!current.signal.aborted) loading.value = false;
    }
  }

  function refresh() {
    controller?.abort();
    loading.value = false;
    rows.value = [];
    total.value = null;
    offset = 0;
    hasMore.value = false;
    canAutoFill.value = true;
    error.value = '';
    options.onReset?.();
    // 每次重新查询都刷新时间边界；翻页沿用这里定下的范围
    pageRange = currentRange();
    return fetchPage();
  }

  function loadMore() {
    if (hasMore.value) return fetchPage();
  }

  /**
   * 静默刷新：按已加载的分页范围重新请求并整体替换列表数据，
   * 不改 loading、不重置滚动与分页状态；失败时保留现有列表且不覆盖 error
   */
  async function silentRefresh() {
    if (loading.value || silentController) return;
    const single = singlePage();
    if (!single && !pageRange) return;
    // 相对时间（如近 7 天）每轮刷新都重新解析，取最新窗口；绝对时间解析结果不变
    const queryRange = currentRange();
    if (!queryRange && !single) return;
    const current = new AbortController();
    silentController = current;
    // 已加载行数决定需要重拉的页数，列表为空时按一页兜底；单页模式固定一页
    const pages = single ? 1 : Math.max(1, Math.ceil(rows.value.length / options.pageSize));
    try {
      const results = await Promise.all(
        Array.from({ length: pages }, (_, index) =>
          options.requestPage({
            offset: index * options.pageSize,
            range: queryRange,
            signal: current.signal,
          })
        )
      );
      if (current.signal.aborted) return;
      // 分页期间可能有新记录插入导致跨页重复，按键去重后替换
      const known = new Set<string>();
      rows.value = results
        .flatMap(result => result.data)
        .filter(row => {
          const key = options.rowKey(row);
          if (known.has(key)) return false;
          known.add(key);
          return true;
        });
      // 总数与列表同源，取首个下发 total 的页；本轮所有页都未下发时按未知处理
      total.value = results.find(result => typeof result.total === 'number')?.total ?? null;
      // 列表被整体替换，翻页状态按本轮最后一页重算，否则窗口滑动新增的记录无法继续加载
      const lastPage = results[results.length - 1];
      const pageFull = !single && !!lastPage && lastPage.data.length === options.pageSize;
      hasMore.value = pageFull && (typeof total.value !== 'number' || rows.value.length < total.value);
      // 列表已重建，此前因重复页暂停的自动补页重新放行
      canAutoFill.value = true;
      // 列表已是本轮时间窗的数据，翻页边界同步，避免后续加载更多拉取旧窗口
      pageRange = queryRange;
      // 列表行数可能因新记录插入而变化，翻页游标跟随实际加载条数
      offset = rows.value.length;
    } catch {
      /* 静默刷新失败保留现有列表，由下一轮轮询或用户主动刷新兜底 */
    } finally {
      if (silentController === current) silentController = null;
    }
  }

  function loadVisiblePage() {
    const element = scrollContainer.value;
    if (!element || error.value) return;
    const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
    if (distance < SCROLL_END_THRESHOLD) loadMore();
  }

  // 自动补页只在本页有进展时继续，避免重复页空转；用户滚动与「加载更多」不受此限制
  watch([loading, hasMore], async () => {
    await nextTick();
    const element = scrollContainer.value;
    if (!element || loading.value) return;
    const distance = element.scrollHeight - element.scrollTop - element.clientHeight;
    // 新数据渲染后仍停在触底区间时把视口上移一段，避免滚动条留在最底部连续触发下一页
    if (canAutoFill.value && distance >= 0 && distance < SCROLL_END_THRESHOLD) {
      element.scrollTop = Math.max(0, element.scrollTop - SCROLL_BACK_DISTANCE);
    }
    if (canAutoFill.value) loadVisiblePage();
  });

  const hasPending = computed(() => options.hasPending(rows.value));
  const pollBlocked = computed(() => options.pollBlocked?.() ?? false);
  let silentRefreshCount = 0;
  let silentRefreshStopped = false;
  let silentRefreshTimer: null | ReturnType<typeof setTimeout> = null;

  function stopSilentRefresh() {
    if (!silentRefreshTimer) return;
    clearTimeout(silentRefreshTimer);
    silentRefreshTimer = null;
  }

  function scheduleSilentRefresh() {
    if (silentRefreshStopped) return;
    stopSilentRefresh();
    // 主动加载中、查询失败、提交操作中、无过渡态行或已达刷新上限时不再轮询
    if (loading.value || error.value || pollBlocked.value || !hasPending.value) return;
    if (silentRefreshCount >= SILENT_REFRESH_LIMIT) return;
    silentRefreshTimer = setTimeout(async () => {
      silentRefreshTimer = null;
      if (silentRefreshStopped) return;
      silentRefreshCount += 1;
      await silentRefresh();
      if (silentRefreshStopped) return;
      // 过渡态行消失时 watch 会结束轮询，这里负责继续下一轮
      scheduleSilentRefresh();
    }, SILENT_REFRESH_INTERVAL);
  }

  watch(
    [loading, error, pollBlocked, hasPending],
    () => {
      // 重新查询会先清空列表，此时重新计时；加载更多不重置，避免同一列表超时后又被续期
      if (!rows.value.length || !hasPending.value) silentRefreshCount = 0;
      scheduleSilentRefresh();
    },
    { immediate: true }
  );

  watch(options.watchSources, refresh, { immediate: true });

  onScopeDispose(() => {
    controller?.abort();
    silentRefreshStopped = true;
    stopSilentRefresh();
    abortSilentRefresh();
  });

  return {
    rows,
    loading,
    total,
    error,
    hasMore,
    canAutoFill,
    scrollContainer,
    refresh,
    loadMore,
    silentRefresh,
    loadVisiblePage,
  };
}
