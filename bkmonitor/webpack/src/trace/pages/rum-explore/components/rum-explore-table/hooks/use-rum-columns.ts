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
import { computed } from 'vue';

import { type RumEllipsisModeType, isRumFieldSortable, RUM_RECORD_ID_FIELD_MAP } from '../../../constants';
import {
  mapSortKeys,
  resolveColumnLayout,
  resolveCompositeSort,
  resolveTableSort,
} from '../column-builder/column-layout';
import { buildRumColumnRenderer } from '../column-builder/column-renderer';

import type { BaseTableColumn } from '../../../../trace-explore/components/trace-explore-table/typing';
import type { IRumField, RumModeType, RumRenderContext } from '../../../typings';

/**
 * @description 组装展示列及排序映射，保留表格列键和请求字段的各自语义。
 * @param props 表格基础列和当前检索状态
 * @param getFields 读取完整字段索引
 * @param ctx 表格能力上下文
 * @returns 当前行标识、展示列和排序转换方法
 */
export const useRumColumns = (
  props: {
    /** 由视图配置和用户偏好合成的基础列。 */
    baseColumns: BaseTableColumn[];
    /** 单元格文本省略方式。 */
    ellipsisMode: RumEllipsisModeType;
    /** 决定行标识和字段操作的当前视角。 */
    mode: RumModeType;
    /** 请求使用的字段排序，降序字段带减号前缀。 */
    sort?: string | string[];
    /** 全局时区切换时重新生成渲染回调。 */
    timezone: string;
  },
  getFields: () => ReadonlyMap<string, IRumField>,
  ctx: RumRenderContext
) => {
  const rowKey = computed(() => RUM_RECORD_ID_FIELD_MAP[props.mode]);

  const resolved = computed(() => {
    // 时间列格式化读取全局时区，切换时要重建表格列以触发单元格更新。
    const { timezone, mode, ellipsisMode } = props;
    const fields = getFields();
    const columnKeys = new Set<string>();
    const sortFields = new Map<string, string>();
    const columns = props.baseColumns.map(column => {
      columnKeys.add(column.colKey);
      const field = fields.get(column.colKey);
      const layout = resolveColumnLayout(field, fields);
      const { analysisFields, sections, sortField } = layout;
      // 复合列优先由表头处理分类排序，没有候选时按主字段决定是否开启原生排序。
      const hasCompositeSort = !!sections && analysisFields.length > 0;
      const columnSort = hasCompositeSort ? resolveCompositeSort(analysisFields, props.sort) : undefined;
      const sorter = sections ? !hasCompositeSort && !!sortField && isRumFieldSortable(sortField) : column.sorter;
      if (sorter && sortField) sortFields.set(column.colKey, sortField.name);
      return {
        ...column,
        ...buildRumColumnRenderer(column, field, layout, mode, ctx, ellipsisMode, columnSort),
        sorter,
      };
    });

    // 多列共用一个请求字段时优先回显同名列，否则保留最先出现的列。
    const sortColumns = new Map<string, string>();
    for (const [columnKey, fieldName] of sortFields) {
      if (columnKey === fieldName || !sortColumns.has(fieldName)) sortColumns.set(fieldName, columnKey);
    }
    return { columnKeys, columns, sortFields, sortColumns, timezone };
  });

  return {
    /** 当前视角使用的行标识字段。 */
    rowKey,
    /** 供 CommonTable 渲染的列配置。 */
    columns: computed(() => resolved.value.columns),
    /** 仅回显具有对应展示列的请求排序。 */
    tableSort: computed(() => {
      const { columnKeys, sortColumns } = resolved.value;
      return resolveTableSort(props.sort, sortColumns, columnKeys);
    }),
    /** 将表头列键还原为列表请求使用的排序字段。 */
    toQuerySort: (sort: string | string[]) => mapSortKeys(sort, resolved.value.sortFields),
  };
};
