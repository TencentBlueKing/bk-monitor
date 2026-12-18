/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import type { FilterValue, PrimaryTableCellParams, TableColumnFilter, TableRowData, TableSort, TdPaginationProps, TNodeReturnValue } from 'tdesign-vue-next';
import { h, type VNode, type VNodeChild } from 'vue';

type ListPage = {
  current?: number;
  limit?: number;
  count?: number;
  limitList?: number[];
};

export function tablePagination(page: ListPage | boolean | undefined, sizes?: number[]): TdPaginationProps | undefined {
  if (!page || typeof page !== 'object' || !(Number(page.count) > 0)) return undefined;
  return {
    current: page.current || 1,
    pageSize: page.limit || 10,
    total: Number(page.count),
    pageSizeOptions: sizes || page.limitList || [10, 20, 50, 100],
  };
}

export function updateTablePage(
  page: ListPage | boolean | undefined,
  next: { current: number; pageSize: number },
  onPage?: (current: number) => void,
  onLimit?: (size: number) => void,
) {
  if (page && typeof page === 'object' && next.pageSize !== (page.limit || 10)) onLimit?.(next.pageSize);
  onPage?.(next.current);
}

type TableFilterItem = {
  text?: string;
  label?: string;
  key?: string;
  value: string | number | undefined;
  disabled?: boolean;
};

type TableFilterSettings = {
  allLabel?: string;
  compact?: boolean;
  closeOnChange?: boolean;
};

// TDesign 1.21 把 t-is-focus 放在 Popup 的 VNode 上，多根节点不会透传给触发器。
// 只镜像当前列的展示状态，不自行维护筛选值或接管表格的开关事件。
function syncFilterTrigger({ el, props }: VNode) {
  const wrap = el?.parentElement?.closest('.t-table__filter-icon-wrap');
  const button = wrap?.querySelector('.bklog-table-filter-trigger');
  if (!button) return;
  button.setAttribute('aria-label', wrap.closest('th')?.textContent?.trim() || 'Filter');
  button.setAttribute('aria-expanded', String(!!props?.visible));
  button.setAttribute('aria-pressed', String(props?.class?.split(' ').includes('t-is-focus') ?? false));
}

// 原生 click 型 Popup 不处理 Esc。仅在浮层存在时绑定到该列和对应面板。
const filterEscape = {
  name: 'bklogFilterEscape',
  enabled: true,
  phase: 'write',
  fn() {},
  effect({ state: { elements } }: { state: { elements: { reference: HTMLElement; popper: HTMLElement } } }) {
    const { reference, popper } = elements;
    const button = reference.querySelector<HTMLButtonElement>('.bklog-table-filter-trigger');
    if (!button) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || button.getAttribute('aria-expanded') !== 'true') return;
      event.stopPropagation();
      button.click();
      button.focus({ preventScroll: true });
    };
    button.addEventListener('keydown', close);
    popper.addEventListener('keydown', close);
    return () => {
      button.removeEventListener('keydown', close);
      popper.removeEventListener('keydown', close);
    };
  },
};

export function tableFilterOptions(
  items: readonly TableFilterItem[] | undefined,
  multiple = true,
  { allLabel, compact = false, closeOnChange = true }: TableFilterSettings = {},
): TableColumnFilter | undefined {
  if (!items) return undefined;
  const list = items.map(({ text, label, key, value, disabled }) => ({
    label: text ?? (key ? label || key : label) ?? (value == null ? undefined : String(value)),
    value,
    ...(disabled === undefined ? {} : { disabled }),
  }));
  if (allLabel !== undefined) list.unshift({ label: allLabel, value: '' });

  const popupProps = {
    showArrow: false,
    attach: 'body',
    placement: 'bottom-right' as const,
    overlayInnerClassName: compact ? 'bklog-table-filter bklog-table-filter--compact' : 'bklog-table-filter',
    onVnodeMounted: syncFilterTrigger,
    onVnodeUpdated: syncFilterTrigger,
    popperOptions: { modifiers: [filterEscape] },
  };
  return {
    type: multiple ? 'multiple' : 'single',
    list,
    // 表格用 list 的字符串生成筛选摘要；仅在选项渲染时补充原生 title。
    props: {
      options: list.map(item =>
        multiple
          ? { ...item, title: item.label }
          : { ...item, label: () => h('span', { title: item.label }, item.label) },
      ),
    },
    showConfirmAndReset: multiple,
    ...(multiple && { resetValue: [] }),
    ...(!multiple && closeOnChange && { confirmEvents: ['onChange'] }),
    popupProps,
  };
}

export function tableFilterValues(value: FilterValue) {
  return Object.fromEntries(Object.entries(value).map(([key, item]) => [
    key,
    Array.isArray(item) ? item : item === undefined || item === null || item === '' ? [] : [item],
  ]));
}

export function tableSortValue(sort?: TableSort) {
  const info = Array.isArray(sort) ? sort[0] : sort;
  return {
    prop: info?.sortBy,
    order: info?.sortBy ? (info.descending ? 'descending' as const : 'ascending' as const) : null,
  };
}

function toTableNode(value: VNodeChild): TNodeReturnValue {
  if (value == null) return undefined;
  if (typeof value === 'number' || typeof value === 'bigint') return String(value);
  return Array.isArray(value) ? value.map(toTableNode) : value;
}

export function tableTitle(render: (create: typeof h, scope: { column: { label: string } }) => VNodeChild, label: string) {
  return () => toTableNode(render(h, { column: { label } }));
}

export function tableCell<T>(slots: { default: (scope: { row: T; column: PrimaryTableCellParams<TableRowData>['col']; $index: number; index: number }) => VNodeChild }) {
  return (_create: typeof h, { row, col, rowIndex }: PrimaryTableCellParams<TableRowData>) =>
    toTableNode(slots.default({ row: row as T, column: col, $index: rowIndex, index: rowIndex }));
}
