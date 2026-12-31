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
import { type PropType, computed, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import { COMMON_TABLE_ELLIPSIS_CLASS_NAME } from '../../../../../alarm-center/typings/constants';
import { ARRAY_ITEM_EMPTY_PLACEHOLDER } from '../../../../utils/array-field-formatter';
import RumEllipsisText from '../../../ellipsis-text';
import { getFieldRule } from '../../field-rules';
import { formatCellText, getConditionMenuClass, hasFieldValue } from '../../utils';
import FieldTarget from '../field-target/field-target';
import FieldValue from '../field-value/field-value';
import CompositeUrlLink from './components/composite-url-link/composite-url-link';
import FieldBadge from './components/field-badge/field-badge';

import type { RumEllipsisModeType } from '../../../../constants';
import type {
  CompositeEntryContext,
  CompositeMember,
  CompositeRow,
  CompositeSection,
  CompositeValue,
  FieldBadgeSlot,
  FieldRule,
  FieldValueSlot,
  IRumField,
  IRumSpanRecord,
  RumRenderContext,
} from '../../../../typings';

import './composite-cell.scss';

/**
 * @description 按当前记录取值并应用 show_if，保留可见区域在接口配置中的序号。
 * @param sections 列级预解析后的复合布局
 * @param row 列表接口返回的原始记录
 * @returns 有可见成员的区域及其正文和标签
 */
const resolveRows = (sections: readonly CompositeSection[], row: IRumSpanRecord): CompositeRow[] => {
  /**
   * @description 为每个成员取原始值，只有主字段缺值时保留占位。
   * @param members 当前区域的正文或标签配置
   * @returns 满足展示条件的字段值
   */
  const resolveValues = (members: CompositeMember[]) =>
    members.flatMap(({ field, isPrimary, key, showIf, type }) => {
      const value = row[field.name];
      const isPlaceholder = !hasFieldValue(value);
      if (isPlaceholder && !isPrimary) return [];

      /** 所有条件字段都要命中，每个字段的任一原始值命中即可。 */
      const visible = showIf.every(([name, candidates]) => {
        const raw = row[name];
        const values = Array.isArray(raw) ? raw : [raw];
        return values.some(item => item !== null && item !== undefined && candidates.has(String(item)));
      });
      return visible ? [{ field, isPlaceholder, key, type, value }] : [];
    });

  return sections.flatMap(({ index, items, badges, separator }) => {
    const visibleItems = resolveValues(items);
    const visibleBadges = resolveValues(badges);
    return visibleItems.length || visibleBadges.length
      ? [{ index, items: visibleItems, badges: visibleBadges, separator }]
      : [];
  });
};

export default defineComponent({
  name: 'RumCompositeCell',
  props: {
    /** 当前表格的交互事件和悬浮层能力。 */
    ctx: { type: Object as PropType<RumRenderContext>, required: true },
    /** 正文文本的省略位置。 */
    ellipsisMode: { type: String as PropType<RumEllipsisModeType>, required: true },
    /** 复合列本身的字段元信息。 */
    field: { type: Object as PropType<IRumField> },
    /** 复合列的展示键，成员取值时使用各自的字段键。 */
    fieldName: { type: String, required: true },
    /** 列表接口返回的原始记录。 */
    row: { type: Object as PropType<IRumSpanRecord>, required: true },
    /** 用于详情和条件菜单定位的表格行标识。 */
    rowId: { type: String, required: true },
    /** 当前展示列的字段规则，提供各区域的覆盖逻辑。 */
    rule: { type: Object as PropType<FieldRule>, required: true },
    /** 已按列解析字段引用和展示条件的区域配置。 */
    sections: { type: Array as PropType<readonly CompositeSection[]>, required: true },
  },
  /**
   * @description 缓存可见区域，并提供使用当前语言和表格悬浮层的默认前缀渲染。
   * @param props 复合单元格属性
   * @returns 可见区域和默认前缀渲染函数
   */
  setup: props => {
    const { t } = useI18n();
    // Trace 入口状态变化时复用按记录解析的可见区域，并按复合规则过滤不参与渲染的成员。
    const rows = computed(() => {
      const resolved = resolveRows(props.sections, props.row);
      const shouldRenderMember = props.rule.composite?.shouldRenderMember;
      if (!shouldRenderMember) return resolved;
      return resolved
        .map(section => ({
          ...section,
          items: section.items.filter(item => shouldRenderMember(item, section)),
          badges: section.badges.filter(badge => shouldRenderMember(badge, section)),
        }))
        .filter(section => section.items.length > 0 || section.badges.length > 0);
    });

    /**
     * @description 从可见正文中读取首个 link 成员，只展示 HTTP 或 HTTPS 外链。
     * @param section 当前记录中的可见区域
     * @returns 外链节点，无可用链接时返回 null
     */
    const renderDefaultPrefix = (section: CompositeRow) => {
      const url = section.items.find(item => item.type === 'link' && !item.isPlaceholder)?.value;
      if (typeof url !== 'string') return null;
      try {
        if (!['http:', 'https:'].includes(new URL(url).protocol)) return null;
      } catch {
        return null;
      }
      return (
        <CompositeUrlLink
          hoverPopoverTools={props.ctx.hoverPopoverTools}
          tooltip={t('前往')}
          url={url}
        />
      );
    };

    return { renderDefaultPrefix, rows };
  },
  /**
   * @description 渲染可见区域并调用字段规则，缺少可见区域时显示占位。
   * @returns 复合单元格根节点
   */
  render() {
    const { ctx, ellipsisMode, field, fieldName, row, rowId, rows, rule } = this;
    /** 各区域的渲染器共用同一份可见行上下文。 */
    const cell = { ctx, field, fieldName, row, rowId, rows };
    const { composite } = rule;
    const mode = ctx.mode;
    const rootAttrs = composite?.getRootAttrs?.(cell);
    if (!rows.length) {
      return (
        <div
          {...rootAttrs}
          class='explore-col rum-composite-col rum-empty-text'
        >
          {ARRAY_ITEM_EMPTY_PLACEHOLDER}
        </div>
      );
    }

    /**
     * @description 渲染接口标记为 element 的操作元素：尖括号固定展示，仅内容随省略方式截断。
     * @param member 已关联原始值的复合成员
     * @returns 操作元素节点
     */
    const renderElement = (member: CompositeValue) => {
      const { field, key, value } = member;
      const memberFieldName = field.name;
      const text = formatCellText({ field, fieldName: memberFieldName, placement: 'item', row, rowId, value });
      return (
        <FieldTarget
          key={key}
          class={[
            'rum-composite-element',
            COMMON_TABLE_ELLIPSIS_CLASS_NAME,
            getConditionMenuClass(!!field.is_searched),
          ]}
          fieldName={memberFieldName}
          rowId={rowId}
        >
          <span class='rum-composite-element-bracket'>&lt;</span>
          <RumEllipsisText
            class='rum-composite-element-text'
            mode={ellipsisMode}
            text={text}
          />
          <span class='rum-composite-element-bracket'>&gt;</span>
        </FieldTarget>
      );
    };

    /**
     * @description 依次尝试复合列覆盖、成员字段规则和默认渲染，null 表示隐藏内容。
     * @param member 已关联原始值的复合成员
     * @param placement 成员所在的正文或标签区域
     * @param entry 当前区域及复合列上下文
     * @returns 成员节点或主字段占位
     */
    const renderMember = (member: CompositeValue, placement: 'badge' | 'item', entry: CompositeEntryContext) => {
      const { field, isPlaceholder, value } = member;
      if (isPlaceholder) return <span class='rum-empty-text'>{ARRAY_ITEM_EMPTY_PLACEHOLDER}</span>;
      const memberFieldName = field.name;
      const memberRule = memberFieldName === fieldName ? rule : getFieldRule(memberFieldName);
      const modeRule = memberRule.byMode?.[mode];
      if (placement === 'badge') {
        return (
          <FieldBadge
            v-slots={
              (composite?.renderBadge || modeRule?.renderBadge) && {
                badge: (slot: FieldBadgeSlot) => {
                  const args = { ...slot, ctx };
                  const override = composite?.renderBadge?.(args, entry);
                  if (override !== undefined) return override;
                  const content = modeRule?.renderBadge?.(args);
                  return content === undefined ? slot.renderDefault() : content;
                },
              }
            }
            context={{ field, fieldName: memberFieldName, placement, row, rowId, value }}
            presentation={memberRule.badge}
            valueClass={memberRule.valueClass}
          />
        );
      }
      return (
        <FieldValue
          v-slots={
            (composite?.renderItem || modeRule?.renderValue) && {
              value: (slot: FieldValueSlot) => {
                const args = { ...slot, ctx };
                const override = composite?.renderItem?.(args, entry);
                if (override !== undefined) return override;

                const content = modeRule?.renderValue?.(args);
                return content === undefined ? slot.renderDefault() : content;
              },
            }
          }
          context={{ field, fieldName: memberFieldName, placement, row, rowId, value }}
          ellipsisMode={ellipsisMode}
          modeItemTextClass={modeRule?.itemTextClass}
          presentation={memberRule}
        />
      );
    };

    return (
      <div
        {...rootAttrs}
        class='explore-col rum-composite-col'
      >
        {rows.map(section => {
          const entry = { ...cell, section };
          const prefix = composite?.renderPrefix?.(entry);
          const elementBadges = section.badges.filter(badge => badge.type === 'element');
          const badges = section.badges.filter(badge => badge.type !== 'element');
          return (
            <div
              key={section.index}
              class={['rum-composite-line', { 'is-secondary': section.index > 0 }]}
            >
              {prefix === undefined ? this.renderDefaultPrefix(section) : prefix}
              {(section.items.length > 0 || elementBadges.length > 0) && (
                <span class='rum-composite-main'>
                  {section.items.map((item, index) => (
                    <span
                      key={item.key}
                      class='rum-composite-member'
                    >
                      {index > 0 && section.separator && (
                        <span class='rum-composite-separator'>{section.separator}</span>
                      )}
                      {renderMember(item, 'item', entry)}
                    </span>
                  ))}
                  {elementBadges.map(renderElement)}
                </span>
              )}
              {badges.length > 0 && (
                <span class='rum-composite-badges'>
                  {badges.map(badge => (
                    <span
                      key={badge.key}
                      class='rum-composite-badge'
                    >
                      {renderMember(badge, 'badge', entry)}
                    </span>
                  ))}
                </span>
              )}
              {composite?.renderSuffix?.(entry)}
            </div>
          );
        })}
      </div>
    );
  },
});
