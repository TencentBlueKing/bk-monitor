/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */

import type { FilterValue, PrimaryTableCellParams, TableColumnFilter, TableRowData, TableSort, TdPaginationProps, TNodeReturnValue } from 'tdesign-vue-next';
import { h, type VNodeChild } from 'vue';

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

export function tableFilterOptions(
  items: { text?: string; label?: string; value: string | number }[] | undefined,
  multiple = true,
): TableColumnFilter | undefined {
  if (!items) return undefined;
  const list = items.map(({ text, label, value }) => ({ label: text ?? label ?? String(value), value }));
  return multiple
    ? { type: 'multiple' as const, list, showConfirmAndReset: true }
    : {
        type: 'single' as const,
        list,
        showConfirmAndReset: false,
        confirmEvents: ['onChange'],
        popupProps: {
          showArrow: false,
          overlayInnerClassName: 't-table__list-filter-input--sticky custom-filter-popup',
        },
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
