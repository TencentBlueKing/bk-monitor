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
import { type Ref, onScopeDispose, shallowRef, watch } from 'vue';

import { Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { saveCollectionTask } from '../services/collection';
import { getCollectionExecution } from '../services/collection-history';
import { getCollectionResults } from '../services/collection-results';
import {
  buildHostCollectionPayload,
  executionResultRows,
  resultExecutionKey,
  resultRowKey,
} from '../utils/collection-results';

import type { SelectionRange } from '../types';
import type { CollectionExecutionColumn, CollectionExecutionDetail } from '../types/collection-history';
import type { CollectionHostResult, CollectionResultsState } from '../types/collection-results';

const PAGE_LIMIT = 20;

export function useCollectionResults({
  bizId,
  state,
  range,
  revision,
  readonly,
  onCreated,
  resolveRange,
}: {
  bizId: Ref<number>;
  onCreated: () => void;
  range: Ref<SelectionRange>;
  readonly: Ref<boolean>;
  // 重新解析时间表达式；相对时间在每次查询时取最新边界
  resolveRange?: () => SelectionRange | undefined;
  revision: Ref<number>;
  state: Ref<CollectionResultsState>;
}) {
  const { t } = useI18n();
  const records = shallowRef<CollectionHostResult[]>([]);
  // 执行范围下后端下发的列定义；缺省时结果页沿用固定列
  const hostColumns = shallowRef<CollectionExecutionColumn[] | null>(null);
  // 执行范围下的执行详情，结果页用其中的任务名与主机 IP 回填筛选条件
  const executionDetail = shallowRef<CollectionExecutionDetail | null>(null);
  const loading = shallowRef(false);
  // 当前筛选条件下的结果总数，由后端下发；未下发或执行范围内保持 null，不展示统计行
  const total = shallowRef<null | number>(null);
  const error = shallowRef('');
  const hasMore = shallowRef(false);
  const pending = shallowRef<CollectionHostResult | null>(null);
  const busy = shallowRef(false);
  const actionError = shallowRef('');
  let controller: AbortController;
  let actionController: AbortController;
  // 静默刷新独立于主动请求，不参与 loading，失败也不影响列表状态
  let silentController: AbortController | null = null;
  let offset = 0;
  // 本次查询实际使用的绝对时间；翻页沿用首屏边界，避免相对时间跨页漂移
  let pageRange: null | SelectionRange = null;

  // 时间表达式无效时回退到已提交的绝对范围，避免查询时抛错
  function currentRange(): null | SelectionRange {
    try {
      return resolveRange?.() || range.value;
    } catch {
      return range.value;
    }
  }

  function abortSilentRefresh() {
    silentController?.abort();
    silentController = null;
  }

  async function fetchPage() {
    // 主动加载优先：取消进行中的静默刷新，避免两处同时改写列表
    abortSilentRefresh();
    const queryRange = pageRange;
    if (loading.value || (!queryRange && !state.value.execution)) return;
    const current = new AbortController();
    controller = current;
    loading.value = true;
    error.value = '';
    try {
      const execution = state.value.execution;
      const detail = execution ? await getCollectionExecution(bizId.value, execution, current.signal) : null;
      if (current.signal.aborted) return;
      executionDetail.value = detail;
      hostColumns.value = detail?.host_columns?.length ? detail.host_columns : null;
      const result = detail
        ? null
        : await getCollectionResults(
            bizId.value,
            queryRange as SelectionRange,
            state.value.filters,
            offset,
            current.signal
          );
      if (current.signal.aborted) return;
      const data = detail ? executionResultRows(detail) : result?.data || [];
      if (result && typeof result.total === 'number') total.value = result.total;
      const known = new Set(records.value.map(resultRowKey));
      records.value = [
        ...records.value,
        ...data.filter(row => {
          const key = resultRowKey(row);
          if (known.has(key)) return false;
          known.add(key);
          return true;
        }),
      ];
      offset += data.length;
      hasMore.value = !execution && data.length === PAGE_LIMIT;
    } catch (e) {
      if (!current.signal.aborted) error.value = (e as Error)?.message || t('采集结果加载失败，请重试');
    } finally {
      if (!current.signal.aborted) loading.value = false;
    }
  }

  function refresh() {
    controller?.abort();
    loading.value = false;
    records.value = [];
    hostColumns.value = null;
    executionDetail.value = null;
    total.value = null;
    offset = 0;
    hasMore.value = false;
    error.value = '';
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
    const execution = state.value.execution;
    if (!execution && !pageRange) return;
    const current = new AbortController();
    silentController = current;
    try {
      if (execution) {
        // 执行范围的行由执行详情透传，重拉详情即可同步各主机的最新状态
        const detail = await getCollectionExecution(bizId.value, execution, current.signal);
        if (current.signal.aborted) return;
        executionDetail.value = detail;
        hostColumns.value = detail.host_columns?.length ? detail.host_columns : null;
        records.value = executionResultRows(detail);
        return;
      }
      // 相对时间（如近 7 天）每轮刷新都重新解析，取最新窗口；绝对时间解析结果不变
      const queryRange = currentRange();
      if (!queryRange) return;
      // 已加载行数决定需要重拉的页数，列表为空时按一页兜底
      const pages = Math.max(1, Math.ceil(records.value.length / PAGE_LIMIT));
      const results = await Promise.all(
        Array.from({ length: pages }, (_, index) =>
          getCollectionResults(bizId.value, queryRange, state.value.filters, index * PAGE_LIMIT, current.signal)
        )
      );
      if (current.signal.aborted) return;
      // 分页期间可能有新记录插入导致跨页重复，按结果键去重后替换
      const known = new Set<string>();
      records.value = results
        .flatMap(result => result.data)
        .filter(row => {
          const key = resultRowKey(row);
          if (known.has(key)) return false;
          known.add(key);
          return true;
        });
      // 总数与列表同源，取首个下发 total 的页；本轮所有页都未下发时按未知处理
      total.value = results.find(result => typeof result.total === 'number')?.total ?? null;
      // 列表被整体替换，翻页状态按本轮最后一页重算，否则窗口滑动新增的记录无法继续加载
      const lastPage = results[results.length - 1];
      const pageFull = !!lastPage && lastPage.data.length === PAGE_LIMIT;
      hasMore.value = pageFull && (typeof total.value !== 'number' || records.value.length < total.value);
      // 列表已是本轮时间窗的数据，翻页边界同步，避免后续加载更多拉取旧窗口
      pageRange = queryRange;
      // 列表行数可能因新记录插入而变化，翻页游标跟随实际加载条数
      offset = records.value.length;
    } catch {
      /* 静默刷新失败保留现有列表，由下一轮轮询或用户主动刷新兜底 */
    } finally {
      if (silentController === current) silentController = null;
    }
  }

  function requestRerun(row: CollectionHostResult) {
    if (readonly.value || busy.value || row.status === 'running') return;
    pending.value = row;
    actionError.value = '';
  }

  async function confirmRerun() {
    if (readonly.value || busy.value || !pending.value) return;
    const row = pending.value;
    const current = new AbortController();
    actionController = current;
    busy.value = true;
    actionError.value = '';
    try {
      const detail = await getCollectionExecution(bizId.value, resultExecutionKey(row), current.signal);
      if (current.signal.aborted || readonly.value) return;
      await saveCollectionTask(
        buildHostCollectionPayload(detail, row.bk_host_id, bizId.value),
        undefined,
        current.signal
      );
      if (current.signal.aborted) return;
      pending.value = null;
      Message({ theme: 'success', message: t('采集任务已创建') });
      onCreated();
    } catch (e) {
      if (!current.signal.aborted) actionError.value = t((e as Error)?.message || '重新采集失败，请重试');
    } finally {
      if (!current.signal.aborted) busy.value = false;
    }
  }

  watch([bizId, () => state.value.filters, () => state.value.execution, range, revision], refresh, { immediate: true });
  watch(
    bizId,
    () => {
      actionController?.abort();
      busy.value = false;
      pending.value = null;
      actionError.value = '';
    },
    { flush: 'sync' }
  );
  onScopeDispose(() => {
    controller?.abort();
    actionController?.abort();
    abortSilentRefresh();
  });
  return {
    records,
    hostColumns,
    executionDetail,
    loading,
    total,
    error,
    hasMore,
    pending,
    busy,
    actionError,
    refresh,
    loadMore,
    silentRefresh,
    requestRerun,
    confirmRerun,
  };
}
