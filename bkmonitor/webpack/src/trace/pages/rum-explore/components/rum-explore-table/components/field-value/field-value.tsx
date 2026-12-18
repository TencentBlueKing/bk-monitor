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
import { type PropType, type SlotsType, type VNode, defineComponent } from 'vue';
import type { VNodeChild } from 'vue';

import { COMMON_TABLE_ELLIPSIS_CLASS_NAME } from '../../../../../alarm-center/typings/constants';
import { type RumEllipsisModeType, RumEllipsisModeEnum } from '../../../../constants';
import RumEllipsisText from '../../../ellipsis-text';
import { getRatingClass } from '../../field-presentation';
import { formatCellText, getConditionMenuClass, hasFieldValue } from '../../utils';
import CellIcon from '../cell-icon/cell-icon';
import FieldTarget from '../field-target/field-target';

import type { FieldPresentation, FieldValueSlot, ValueContext } from '../../../../typings';

import './field-value.scss';

export default defineComponent({
  name: 'RumFieldValue',
  props: {
    /** 当前字段所在位置、行和原始值。 */
    context: { type: Object as PropType<ValueContext<'column' | 'item'>>, required: true },
    /** 当前字段的默认展示配置，正文可通过插槽定制。 */
    presentation: { type: Object as PropType<Omit<FieldPresentation, 'badge'>>, required: true },
    /** 当前视角为复合列正文追加的文本样式。 */
    modeItemTextClass: String,
    /** 单元格文本省略方式，默认 ...yz（开头省略） */
    ellipsisMode: { type: String as PropType<RumEllipsisModeType>, default: RumEllipsisModeEnum.START },
  },
  slots: Object as SlotsType<{ value: (slot: FieldValueSlot) => VNodeChild }>,
  /**
   * @description 渲染独立列或复合正文，正文插槽可复用默认节点。
   * @returns 单元格内容，空值返回 null
   */
  render() {
    const { field, fieldName, placement, rowId, value } = this.context;
    if (!hasFieldValue(value)) return null;

    const { presentation } = this;
    const target = {
      fieldName,
      rowId,
      searchable: !!field?.is_searched,
    };
    const content = presentation.resolveContent?.(value);
    const text = presentation.formatText?.(this.context) ?? formatCellText(this.context, content?.text);
    const renderText = (overflowTooltip = true) => {
      const isItem = placement === 'item';
      const delegatedOverflow = isItem && overflowTooltip;
      return (
        <RumEllipsisText
          class={[
            'rum-field-text',
            isItem && presentation.itemTextClass,
            isItem && this.modeItemTextClass,
            delegatedOverflow && COMMON_TABLE_ELLIPSIS_CLASS_NAME,
          ]}
          mode={this.ellipsisMode}
          text={text}
        />
      ) as unknown as VNode;
    };

    const renderDefault: FieldValueSlot['renderDefault'] = (options = {}) => {
      const { class: customClass, menuTrigger, overflowTooltip, ...events } = options;
      const icon = content?.icon;
      const columnTag = placement === 'column' ? presentation.columnTag : undefined;
      return (
        <FieldTarget
          {...events}
          style={columnTag?.resolveStyle?.(value)}
          class={[
            columnTag && 'rum-field-tag',
            icon && 'rum-icon-text',
            getRatingClass(field, value),
            presentation.valueClass?.(this.context),
            getConditionMenuClass(target.searchable, menuTrigger),
            customClass,
          ]}
          fieldName={fieldName}
          rowId={rowId}
        >
          {icon && (
            <CellIcon
              class={icon.className}
              icon={icon.icon}
            />
          )}
          {renderText(overflowTooltip)}
        </FieldTarget>
      ) as unknown as VNode;
    };

    return this.$slots.value
      ? this.$slots.value({ context: this.context, renderDefault, renderText, target, text })
      : renderDefault();
  },
});
