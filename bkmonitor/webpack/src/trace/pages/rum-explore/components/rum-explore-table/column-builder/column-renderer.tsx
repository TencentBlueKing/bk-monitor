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
import { ARRAY_ITEM_EMPTY_PLACEHOLDER } from '../../../utils/array-field-formatter';
import ColumnHeader from '../components/column-header/column-header';
import CompositeCell from '../components/composite-cell/composite-cell';
import FieldValue from '../components/field-value/field-value';
import { getFieldRule, getPlainCellRenderer } from '../field-rules';
import { hasFieldValue } from '../utils';

import type {
  BaseTableColumn,
  TableCellRenderContext,
} from '../../../../trace-explore/components/trace-explore-table/typing';
import type { RumEllipsisModeType } from '../../../constants';
import type { FieldValueSlot, IRumField, IRumSpanRecord, RumModeType, RumRenderContext } from '../../../typings';
import type { resolveColumnLayout, resolveCompositeSort } from './column-layout';
import type { SlotReturnValue } from 'tdesign-vue-next';

/**
 * @description 为 CommonTable 创建表头和单元格的渲染回调。
 * @param column 基础列配置
 * @param field 展示列的字段元信息
 * @param layout 已解析的复合布局和分析字段
 * @param mode 当前检索视角
 * @param renderCtx 表格业务事件与共享能力
 * @param ellipsisMode 单元格文本省略方式
 * @param columnSort 复合列的分类排序状态，非复合列不传
 * @returns 接入共享表格的列渲染属性
 */
export const buildRumColumnRenderer = (
  column: BaseTableColumn,
  field: IRumField | undefined,
  layout: ReturnType<typeof resolveColumnLayout>,
  mode: RumModeType,
  renderCtx: RumRenderContext,
  ellipsisMode: RumEllipsisModeType,
  columnSort?: ReturnType<typeof resolveCompositeSort>
): Pick<BaseTableColumn, 'align' | 'cellRenderer' | 'title'> => {
  const fieldName = column.colKey;
  const fieldRule = getFieldRule(fieldName);
  const { sections } = layout;
  const { events } = renderCtx;
  const modeRule = fieldRule.byMode?.[mode];

  /**
   * @description 绑定字段分析候选、当前分类排序和表头事件。
   * @returns 共享表格的列标题节点
   */
  const renderTitle = () =>
    (
      <ColumnHeader
        class={sections && 'rum-composite-header'}
        analysis={layout.analysisField && { field: layout.analysisField, candidates: layout.analysisFields }}
        colKey={fieldName}
        field={field}
        sort={columnSort?.order}
        sortField={columnSort?.field}
        onFieldAnalysis={events.onFieldAnalysis}
        onSortChange={events.onColumnSort}
      />
    ) as unknown as SlotReturnValue;

  // 复合列的布局在建列时已经确定，成员取值和展示条件由 CompositeCell 按行处理。
  if (sections?.length) {
    return {
      align: column.align,
      title: renderTitle,
      /**
       * @description 将当前记录和预解析布局交给复合单元格。
       * @param row 列表接口返回的原始记录
       * @param _column 共享表格传入的运行时列配置
       * @param tableCtx 共享表格提供的行标识等渲染能力
       * @returns 复合单元格节点
       */
      cellRenderer: (row: IRumSpanRecord, _column: BaseTableColumn, tableCtx: TableCellRenderContext) =>
        (
          <CompositeCell
            ctx={renderCtx}
            ellipsisMode={ellipsisMode}
            field={field}
            fieldName={fieldName}
            row={row}
            rowId={tableCtx.getRowId(row)}
            rule={fieldRule}
            sections={sections}
          />
        ) as unknown as SlotReturnValue,
    };
  }

  /** 字段对齐规则只作用于独立列，复合列沿用基础列配置。 */
  const columnAlign = sections ? undefined : modeRule?.columnAlign;
  const rightAligned = columnAlign === 'right';
  const renderCustomColumn = getPlainCellRenderer(fieldName, mode);

  /**
   * @description 复用当前列的正文插槽，只有规则返回 undefined 时才回退到默认正文。
   * @param slot 当前单元格的原始值、展示文本和默认渲染方法
   * @returns 字段规则或默认渲染结果，null 表示隐藏正文
   */
  const renderValueSlot = (slot: FieldValueSlot) => {
    const content = modeRule.renderValue?.({ ...slot, ctx: renderCtx });
    return content === undefined ? slot.renderDefault() : content;
  };

  /**
   * @description 优先尝试独立列的整体渲染器，再渲染字段正文或空值占位。
   * @param row 列表接口返回的原始记录
   * @param runtimeColumn 共享表格传入的运行时列配置，包含最终排序和省略设置
   * @param tableCtx 共享表格提供的单元格渲染能力
   * @returns 独立单元格内容
   */
  const renderPlainCell = (row: IRumSpanRecord, runtimeColumn: BaseTableColumn, tableCtx: TableCellRenderContext) => {
    const rowId = tableCtx.getRowId(row);
    const custom = renderCustomColumn?.({
      column: runtimeColumn,
      ctx: renderCtx,
      field,
      fieldName,
      row,
      rowId,
      tableCtx,
    });
    if (custom !== undefined) return custom as unknown as SlotReturnValue;

    const value = row[fieldName];
    return (
      <div
        class={[
          'explore-col explore-text-col',
          { 'is-align-right': rightAligned, 'is-align-with-title': rightAligned && !!runtimeColumn.sorter },
        ]}
      >
        <div class={fieldRule.columnEllipsisClass ?? tableCtx.isEnabledCellEllipsis(runtimeColumn)}>
          {hasFieldValue(value) ? (
            <FieldValue
              v-slots={modeRule?.renderValue && { value: renderValueSlot }}
              context={{ field, fieldName, placement: 'column', row, rowId, value }}
              ellipsisMode={ellipsisMode}
              presentation={fieldRule}
            />
          ) : (
            <span class='rum-empty-text'>{ARRAY_ITEM_EMPTY_PLACEHOLDER}</span>
          )}
        </div>
      </div>
    ) as unknown as SlotReturnValue;
  };

  return {
    align: columnAlign ?? column.align,
    title: renderTitle,
    cellRenderer: renderPlainCell,
  };
};
