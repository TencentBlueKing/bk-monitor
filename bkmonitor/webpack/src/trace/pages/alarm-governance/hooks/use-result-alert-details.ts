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
import { computed, nextTick, onScopeDispose, shallowReactive, unref, watch } from 'vue';

import { fetchResultAlertContent } from '../services/result-alert-content';

import type {
  ApiFailure,
  ResultAlertDetailsOptions,
  ResultAlertDetailsState,
  ResultRow,
  UseResultAlertDetailsReturn,
} from '../typings';

/** 告警存档查询的单批上限，聚合视图可同时渲染多张表。 */
const batchSize = 50;

/**
 * 汇总当前抽屉实际渲染的行并批量补查告警存档。
 * @description 各表按字符串告警 ID 共用补查状态，展开、切页签或追加结果时仅查询待补的 ID。
 * @param {ResultAlertDetailsOptions} options - 当前业务、命中窗口和主查询状态
 * @returns {UseResultAlertDetailsReturn} 渲染行登记、告警状态读取与失败重试方法
 */
export function useResultAlertDetails(options: ResultAlertDetailsOptions): UseResultAlertDetailsReturn {
  /** 只登记仍挂载的结果表，收起聚合组后其行会退出后续查询范围。 */
  const rowsByTable = shallowReactive(new Map<symbol, ResultRow[]>());
  /** 缓存随业务和主查询重置。保留每个 ID 的补查状态，用于批次去重。 */
  const alerts = shallowReactive(new Map<string, ResultAlertDetailsState>());
  const visibleRows = computed(() => Array.from(rowsByTable.values()).flat());
  const bizId = computed(() => unref(options.bizId));
  const range = computed(() => unref(options.range));
  const queryLoading = computed(() => unref(options.queryLoading));
  let pending: AbortController | undefined;

  /**
   * 同步子表当前渲染的行。
   * @param {symbol} table - 当前表格实例标识
   * @param {ResultRow[]} rows - 排序和本地截取后的行，空数组表示清除登记
   */
  function setRows(table: symbol, rows: ResultRow[]) {
    if (rows.length) rowsByTable.set(table, rows);
    else rowsByTable.delete(table);
  }

  /**
   * 获取告警的补查状态。尚未进入请求批次的告警没有缓存项。
   * @param {string} id - 保留精度的字符串告警 ID
   * @returns {ResultAlertDetailsState | undefined} 当前业务中该告警的状态
   */
  function getAlert(id: string) {
    return alerts.get(id);
  }

  /** 按当前渲染行串行补查。同一告警出现在多张表时，仍按 ID 去重。 */
  async function loadVisible() {
    const space = bizId.value;
    const queryRange = range.value;
    if (pending || queryLoading.value || !queryRange || !Number.isSafeInteger(space)) return;

    const samples = new Map<string, ResultRow['sample']>();
    for (const { sample } of visibleRows.value) {
      if (sample.id && !alerts.has(sample.id) && !samples.has(sample.id)) {
        samples.set(sample.id, sample);
        if (samples.size === batchSize) break;
      }
    }
    if (!samples.size) return;

    const request = new AbortController();
    pending = request;
    // 请求发出前登记状态，让同批告警在各表中同时显示加载态。
    for (const id of samples.keys()) alerts.set(id, { status: 'loading' });
    try {
      const result = await fetchResultAlertContent(space, [...samples.values()], queryRange, request.signal);
      if (request.signal.aborted) return;
      for (const id of samples.keys()) {
        // ID 未返回或存档没有明细时，记为空结果并恢复正文交互。
        const { dataType, detail } = result.get(id) ?? {};
        alerts.set(id, detail ? { dataType, detail, status: 'ready' } : { dataType, status: 'empty' });
      }
    } catch (error) {
      if (request.signal.aborted) return;
      const failure = error as ApiFailure;
      // 请求层以 403 或 499 表示权限拒绝。
      const status = failure?.status ?? failure?.data?.status;
      for (const id of samples.keys()) {
        alerts.set(id, { status: status === 403 || status === 499 ? 'permission' : 'error' });
      }
    } finally {
      if (pending === request) {
        pending = undefined;
        // 等表格更新登记后再取下一批，跳过期间移出渲染范围的行。
        await nextTick();
        void loadVisible();
      }
    }
  }

  /**
   * 将查询失败的告警放回待补集合，下一批按当前渲染范围调度。
   * @param {string} id - 用户选择重试的告警 ID
   */
  function retry(id: string) {
    if (alerts.get(id)?.status !== 'error') return;
    alerts.delete(id);
    void loadVisible();
  }

  /** 先中止旧请求，再释放缓存，防止迟到的回包更新新的查询结果。 */
  function reset() {
    pending?.abort();
    pending = undefined;
    alerts.clear();
  }

  watch(bizId, reset, { flush: 'sync' });
  watch(
    queryLoading,
    loading => {
      if (loading) reset();
    },
    { flush: 'sync' }
  );
  // 同一次渲染可能挂载多张规则表格，等展示范围稳定后再去重取数。
  watch([visibleRows, bizId, range, queryLoading], () => void loadVisible(), { flush: 'post' });
  onScopeDispose(() => {
    reset();
    rowsByTable.clear();
  });

  return { setRows, getAlert, retry };
}
