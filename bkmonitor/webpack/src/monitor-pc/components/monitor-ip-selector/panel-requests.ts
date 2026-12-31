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
import type { CommonParams } from './typing';

export type Query = (params: CommonParams, options?: { signal: AbortSignal }) => Promise<any>;
export type ReadMode = 'list' | 'page' | 'pending' | 'settings';

export interface Table {
  current?: Entry;
  initialKey?: string;
  visit: number;
}

interface Entry {
  consumers: Set<Table>;
  controller: AbortController;
  keep: boolean;
  promise: Promise<any>;
  settled: boolean;
}

/** 每次打开选择器独享一个实例。Tab 重建时复用数据，表格的加载状态只属于本次挂载。 */
export default class PanelRequests {
  private readonly entries = new Map<Query, Map<string, Entry>>();
  private visit = 0;

  private acquire(query: Query, params: CommonParams, key: string, keep: boolean, refresh: boolean) {
    const entries = this.entries.get(query) ?? new Map<string, Entry>();
    this.entries.set(query, entries);
    const cached = entries.get(key);
    if (cached && !cached.controller.signal.aborted && !(cached.settled && refresh)) {
      // 同一查询可能同时是一个表格的翻页结果和另一个表格的首屏。
      cached.keep ||= keep;
      return cached;
    }

    const controller = new AbortController();
    const promise = query({ ...params }, { signal: controller.signal });
    const entry: Entry = { controller, promise, keep, settled: false, consumers: new Set() };
    entries.set(key, entry);
    const finish = (success: boolean) => {
      entry.settled = true;
      entry.consumers.clear();
      if ((!success || !entry.keep || controller.signal.aborted) && entries.get(key) === entry) entries.delete(key);
    };
    promise.then(
      () => finish(true),
      () => finish(false)
    );
    return entry;
  }

  constructor(private readonly signal: AbortSignal) {
    signal.addEventListener(
      'abort',
      () => {
        for (const query of this.entries.keys()) this.invalidate(query);
      },
      { once: true }
    );
  }

  // ip-selector 1.0.6 为每个子组件创建独立的 manager.service 代理。
  // 表格与已选回显可共享同一网络请求，但翻页时只能替换自己正在展示的结果。
  bindTable<P, T>(fetch: (params: P, table?: Table) => Promise<T>) {
    const tables = new WeakMap<object, Table>();
    const session = this;
    return function (this: object, params: P) {
      const owner = this || session;
      let table = tables.get(owner);
      if (table?.visit !== session.visit) {
        table = { visit: session.visit };
        tables.set(owner, table);
      }
      return fetch(params, table);
    };
  }

  changePanel() {
    // 不取消离开面板的首屏请求。切回时新表格可以继续等同一份结果。
    this.visit++;
  }

  invalidate(query: Query) {
    const entries = this.entries.get(query);
    this.entries.delete(query);
    entries?.forEach(entry => entry.controller.abort());
  }

  async read(query: Query, params: CommonParams, mode: ReadMode = 'list', table?: Table) {
    const empty = mode === 'page' ? { data: [], total: 0 } : mode === 'settings' ? {} : [];
    if (this.signal.aborted) return empty;

    // 跨页全选和复制另取完整列表，不替换当前分页。
    const allRows = mode === 'page' && (params.page_size === -1 || params.pageSize === -1);
    if (allRows) table = undefined;
    // 只保留首屏，避免缓存任意搜索和翻页历史。当前表格主动重查时即使同参也刷新。
    const key = queryKey(params);
    const previous = table?.current;
    if (table) table.initialKey ??= key;
    const keep = !allRows && mode !== 'pending' && (!table || table.initialKey === key);
    let entry = this.acquire(query, params, key, keep, !!previous || mode === 'pending');
    if (table) {
      table.current = entry;
      if (!entry.settled) entry.consumers.add(table);
      if (previous && previous !== entry && !previous.settled) {
        previous.consumers.delete(table);
        if (!previous.consumers.size) previous.controller.abort();
      }
    }

    // 组件会在 then 中直接赋值并在 finally 中关闭 loading，旧调用必须随最新查询一起结算。
    for (;;) {
      const data = await entry.promise.catch(() => empty);
      if (this.signal.aborted) return empty;
      const latest = table?.current;
      if (!latest || latest === entry) return entry.controller.signal.aborted ? empty : data;
      entry = latest;
    }
  }
}

// monitor-api 会补充业务参数。调用前按原始查询取键，保留节点列表等数组的顺序。
function queryKey(params: CommonParams) {
  return JSON.stringify(params, (_, value) =>
    value && typeof value === 'object' && !Array.isArray(value)
      ? Object.fromEntries(
          Object.keys(value)
            .sort()
            .map(key => [key, value[key]])
        )
      : value
  );
}
