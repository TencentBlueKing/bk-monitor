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
import { computed, toValue } from 'vue';

import { useTableColumnsCache } from '@/hooks/use-table-columns-cache';

import type { MaybeRefOrGetter } from '@vueuse/shared';

export interface UseCollectionTableColumnsOptions {
  /** 默认显示列，缓存为空时的兜底 */
  defaultColumns: MaybeRefOrGetter<string[]>;
  /** 缓存为空或全部失效时回退到全部可用列；默认只保留锁定列 */
  fallbackToAllColumns?: boolean;
  /** 列设置中置灰且始终显示的列 */
  lockedColumns: MaybeRefOrGetter<string[]>;
  /** 存储 key，支持按列表模式切换 */
  storageKey: MaybeRefOrGetter<string>;
  /** 当前全部可用列 key */
  validColumnKeys: MaybeRefOrGetter<string[]>;
}

/**
 * 采集列表的「显示列 + 列宽」复用封装：统一处理失效列过滤、缓存回写与锁定列兜底。
 * 列定义本身与表格列属性仍由各列表自行组装。
 */
export function useCollectionTableColumns(options: UseCollectionTableColumnsOptions) {
  const { storageColumns, fieldsWidthConfig } = useTableColumnsCache({
    storageKey: options.storageKey,
    defaultColumns: options.defaultColumns,
    validColumnKeys: options.validColumnKeys,
  });
  // 列设置显示列：过滤已下线的列，缓存为空时按选项回退，并补回锁定列
  const displayColumns = computed(() => {
    const valid = new Set(toValue(options.validColumnKeys));
    const cached = storageColumns.value.filter(field => valid.has(field));
    const fallback = options.fallbackToAllColumns && !cached.length ? [...valid] : cached;
    return [...new Set([...fallback, ...toValue(options.lockedColumns)])];
  });
  // 列设置关闭时回写显示列，已下线的列不进入缓存
  function changeColumns(value: string[]) {
    const valid = new Set(toValue(options.validColumnKeys));
    storageColumns.value = [
      ...new Set([...value.filter(field => valid.has(field)), ...toValue(options.lockedColumns)]),
    ];
  }
  // 列宽拖拽后回写缓存
  function changeColumnWidths(value: Record<string, number>) {
    fieldsWidthConfig.value = value;
  }
  return { displayColumns, fieldsWidthConfig, changeColumns, changeColumnWidths };
}
