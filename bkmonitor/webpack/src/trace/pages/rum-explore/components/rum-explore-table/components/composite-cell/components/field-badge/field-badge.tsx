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
import { type PropType, type SlotsType, defineComponent } from 'vue';
import type { VNode, VNodeChild } from 'vue';

import { getRatingClass } from '../../../../field-presentation';
import { formatCellText, getConditionMenuClass, hasFieldValue } from '../../../../utils';
import CellIcon from '../../../cell-icon/cell-icon';
import FieldTarget from '../../../field-target/field-target';

import type { BadgeRule, FieldBadgeSlot, ValueContext } from '../../../../../../typings';

import '../../../field-value/field-value.scss';
import './field-badge.scss';

export default defineComponent({
  name: 'RumFieldBadge',
  props: {
    context: { type: Object as PropType<ValueContext<'badge'>>, required: true },
    presentation: { type: Object as PropType<BadgeRule> },
    /** 单值标签沿用字段的行级着色规则，数组标签按各项评级展示。 */
    valueClass: { type: Function as PropType<(context: ValueContext<'badge'>) => string> },
  },
  slots: Object as SlotsType<{ badge: (slot: FieldBadgeSlot) => VNodeChild }>,
  render() {
    const { context, presentation } = this;
    const { field, fieldName, rowId, value } = context;

    const renderBadge = (value: unknown, index?: number) => {
      const badgeContext = { ...context, value };
      const appearance = presentation?.resolve?.(value);
      const text = formatCellText(badgeContext, appearance?.text);
      const icon = appearance?.icon;
      const target = { fieldName, index, rowId, searchable: !!field?.is_searched };
      const className = [
        'rum-field-badge',
        presentation?.className,
        icon ? 'rum-icon-text' : undefined,
        getRatingClass(field, value),
        index === undefined ? this.valueClass?.(badgeContext) : undefined,
      ];
      const style = appearance?.style;
      const renderContent = () =>
        (
          <>
            {icon && (
              <CellIcon
                class={icon.className}
                icon={icon.icon}
              />
            )}
            <span class='rum-field-text rum-field-text--no-ellipsis'>{text}</span>
          </>
        ) as unknown as VNode;

      const renderDefault = () =>
        (
          <FieldTarget
            style={style}
            class={[className, getConditionMenuClass(target.searchable)]}
            fieldName={fieldName}
            index={index}
            rowId={rowId}
          >
            {renderContent()}
          </FieldTarget>
        ) as unknown as VNode;
      return this.$slots.badge
        ? this.$slots.badge({ className, context: badgeContext, style, target, renderContent, renderDefault })
        : renderDefault();
    };

    if (!Array.isArray(value)) return hasFieldValue(value) ? renderBadge(value) : null;
    return value.map((item, index) =>
      hasFieldValue(item) ? (
        <span
          key={index}
          class='rum-field-badge-item'
        >
          {renderBadge(item, index)}
        </span>
      ) : null
    );
  },
});
