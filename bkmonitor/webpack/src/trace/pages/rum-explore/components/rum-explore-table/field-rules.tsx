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
import type { VNode, VNodeChild } from 'vue';

import {
  EVENTS_FIELD_PREFIX,
  RUM_DETAIL_SPAN_TYPES,
  RumModeEnum,
  SESSION_ACTIVE_FIELD,
  SESSION_ID_FIELD,
  SPAN_TYPE_FIELD,
  VIEW_ID_FIELD,
  VIEW_URL_FIELD,
} from '../../constants';
import { getRumSpanTypeLabel } from '../../utils/span-type-formatter';
import ActionTargetCell from './components/action-target-cell/action-target-cell';
import RumSessionStatus from './components/composite-cell/components/session-status/session-status';
import CountValue from './components/count-value/count-value';
import EventsCell from './components/events-cell/events-cell';
import RelatedDetailTrigger from './components/related-detail-trigger/related-detail-trigger';
import RumSpanNameTip from './components/rum-span-name-tip/rum-span-name-tip';
import {
  httpStatusBadge,
  httpStatusColumnStyle,
  kindContent,
  resolveCacheHitContent,
  resolveCustomValueClass,
  resolveOutcomeContent,
  resolveViewLoadingBadge,
  resolveVitalValueClass,
  spanTypeContent,
  statusBadge,
  statusColumnStyle,
  statusContent,
} from './field-presentation';
import { hasFieldValue } from './utils';

import type {
  CompositeEntryContext,
  CountDrillDown,
  FieldCellContext,
  FieldRule,
  FieldRuleBadgeSlot,
  FieldRuleValueSlot,
  FieldValueRenderOptions,
  PlainCellContext,
  RumModeType,
} from '../../typings';

/** 目标元素选择器字段：单元格按 > 切分展示，条件菜单也回取该字段原值。 */
const ACTION_TARGET_SELECTOR_FIELD = 'attributes.action.target.selector';

/**
 * @description 配置独立列、复合正文及标量标签的计数下钻。
 * @param drillDown 下钻目标视角及构造筛选条件所需的 ID 字段
 * @returns 当前视角下的对齐方式和计数渲染规则
 */
const countRule = (drillDown: CountDrillDown) => {
  /**
   * @description 用计数组件承载默认内容，并绑定下钻事件。
   * @param slot 当前正文或标签的值和菜单定位信息
   * @param content 需要保留的默认正文或标签内容
   * @returns 带原有定位属性的计数节点
   */
  const renderCount = (slot: FieldRuleBadgeSlot | FieldRuleValueSlot, content: VNodeChild) => {
    const { context, ctx, target } = slot;
    const badge = 'className' in slot ? slot : undefined;
    return (
      <CountValue
        style={badge?.style}
        class={badge?.className}
        drillDown={drillDown}
        row={context.row}
        target={target}
        value={context.value}
        onDrillDown={ctx.events.onCountClick}
      >
        {content}
      </CountValue>
    ) as unknown as VNode;
  };

  return {
    columnAlign: 'right' as const,
    renderValue: (slot: FieldRuleValueSlot) =>
      renderCount(slot, slot.context.placement === 'column' ? slot.text : slot.renderText()),
    /** 数组标签沿用默认渲染，条件菜单按原数组下标取值。 */
    renderBadge: (slot: FieldRuleBadgeSlot) => {
      if (slot.target.index === undefined) return renderCount(slot, slot.renderContent());
    },
  };
};

/** 页面视角下共用的计数规则，按页面 ID 下钻到 Span 视角。 */
const viewCount = countRule({ idField: VIEW_ID_FIELD, targetMode: RumModeEnum.SPAN });

/**
 * @description 检查复合列首行是否有可承载关联入口的真实值。
 * @param context 当前单元格及其可见的复合行
 * @returns 首行至少有一个正文或标签值时为 true
 */
const hasRelatedAnchor = ({ rows }: FieldCellContext) => {
  return rows.some(
    section => section.index === 0 && [...section.items, ...section.badges].some(item => !item.isPlaceholder)
  );
};

/**
 * @description 取首个关联 Trace ID，供可见性观察和详情入口使用。
 * @param context 当前单元格及其可见的复合行
 * @returns 有效 Trace ID，首行没有关联入口或 ID 无效时返回空串
 */
const linkedTraceId = (context: FieldCellContext) => {
  if (!hasRelatedAnchor(context)) return '';
  const links = context.row['links.trace_id'];
  const value = Array.isArray(links) ? links[0] : links;
  return typeof value === 'string' ? value.trim() : '';
};

/**
 * @description 复用默认正文，允许打开详情时将左键用于详情、右键用于条件菜单。
 * @param slot 当前字段及默认正文渲染函数
 * @param enabled 当前记录是否具备详情入口
 * @param options 需保留的正文样式或事件
 * @returns 保留条件菜单定位属性的正文节点
 */
const renderDetail = (
  { context, ctx, renderDefault }: FieldRuleValueSlot,
  enabled: boolean,
  options?: FieldValueRenderOptions
) => {
  if (!enabled) return renderDefault(options);
  return renderDefault({
    ...options,
    class: 'rum-field-detail-trigger',
    menuTrigger: 'contextmenu',
    onClick: event => {
      event.stopPropagation();
      ctx.events.onOpenDetail(context.row);
    },
  });
};

/**
 * @description 渲染可打开数组详情抽屉的 Span 事件列。
 * @param context 独立列、原始记录与表格交互能力
 * @returns 绑定当前单元格激活状态和打开事件的节点
 */
const renderEvents = ({ column, ctx, field, fieldName, row, rowId, tableCtx }: PlainCellContext) => {
  return (
    <EventsCell
      active={ctx.isActive(rowId, fieldName)}
      column={column}
      ctx={tableCtx}
      field={field}
      row={row}
      onOpen={() => ctx.events.onEventsCellClick(row, fieldName)}
    />
  ) as unknown as VNode;
};

/**
 * @description 在第一行依次渲染关联 Session 和已查到的 Trace 入口。
 * @param context 当前记录及正在渲染的区域
 * @param includeTrace 是否从 Trace 缓存读取关联结果
 * @returns 关联入口容器，无可用入口时返回 null
 */
const renderRelated = (context: CompositeEntryContext, includeTrace = false) => {
  const { row, section, ctx } = context;
  if (section.index !== 0 || !hasRelatedAnchor(context)) return null;
  const rawId = row[SESSION_ID_FIELD];
  const sessionId = ctx.mode !== RumModeEnum.SESSION && typeof rawId === 'string' ? rawId.trim() : '';
  const traceId = includeTrace ? linkedTraceId(context) : '';
  /** 在渲染期间读取响应式缓存，查询命中后入口会随之出现。 */
  const trace = traceId ? ctx.getTraceInfo(traceId) : undefined;
  if (!sessionId && !trace) return null;
  return (
    <span class='rum-composite-actions'>
      {sessionId && (
        <RelatedDetailTrigger
          hoverPopoverTools={ctx.hoverPopoverTools}
          label='Session'
          tooltip={window.i18n.t('查看 Session')}
          onClick={() => ctx.events.onOpenSessionDetail(row, sessionId)}
        />
      )}
      {trace && (
        <RelatedDetailTrigger
          hoverPopoverTools={ctx.hoverPopoverTools}
          label='Trace'
          tooltip={window.i18n.t('查看 Trace')}
          onClick={() => ctx.events.onOpenTraceDetail(trace)}
        />
      )}
    </span>
  ) as unknown as VNode;
};

/**
 * @description 为 Span 名称绑定悬浮提示，并独立判断能否打开详情。
 * @param slot 名称正文的展示文本、原始记录和默认渲染函数
 * @returns 可在悬浮时展示当前记录信息的正文节点
 */
const renderSpanName = (slot: FieldRuleValueSlot) => {
  const { context, ctx, text } = slot;
  const { row, rowId } = context;
  const spanType = String(row[SPAN_TYPE_FIELD] ?? '');
  // 如果是会话类型，且会话 ID 为空，则不能打开详情
  const canOpenDetail =
    !!rowId &&
    RUM_DETAIL_SPAN_TYPES.has(spanType) &&
    (spanType !== RumModeEnum.SESSION || hasFieldValue(row[SESSION_ID_FIELD]));

  return renderDetail(slot, canOpenDetail, {
    overflowTooltip: false,
    onMouseenter: event => {
      const content = (
        <RumSpanNameTip
          nameLabel={context.field?.alias}
          spanId={context.row.span_id || ''}
          spanName={text}
        />
      ) as unknown as VNode;
      ctx.hoverPopoverTools.showPopover(event, content, {
        placement: 'bottom',
        theme: 'max-width-40vw text-wrap padding-0',
      });
    },
    onMouseleave: ctx.hoverPopoverTools.clearPopoverTimer,
  });
};

/** 按真实字段名登记列表中的特殊展示与交互，未登记的字段走接口元数据。 */
const fieldRules: Readonly<Record<string, FieldRule>> = {
  /** Span 名称的悬浮提示和详情资格分别判定。 */
  span_name: {
    byMode: { [RumModeEnum.SPAN]: { renderValue: renderSpanName } },
    columnEllipsisClass: 'rum-plain-ellipsis',
    composite: {
      /** Trace 缓存未命中时也挂载观察标记，以便进入可视区后发起查询。 */
      getRootAttrs: context => ({ 'data-trace-id': linkedTraceId(context) || undefined }),
      /** 仅 View 类型的 Span 使用默认外链入口。 */
      renderPrefix: ({ row }) => (row[SPAN_TYPE_FIELD] === 'view' ? undefined : null),
      /** Error 类型的异常信息统一去掉名称下方第二行，与设计稿一致。 */
      shouldRenderMember: ({ field }) => field.name !== 'status.message',
      renderSuffix: context => renderRelated(context, true),
    },
  },
  elapsed_time: { valueClass: resolveCustomValueClass },
  'attributes.vital.value': { valueClass: resolveVitalValueClass },
  /** 会话视角中有行标识的会话 ID 可打开详情。 */
  [SESSION_ID_FIELD]: {
    byMode: {
      [RumModeEnum.SESSION]: {
        renderValue: slot => renderDetail(slot, !!slot.context.rowId),
      },
    },
    composite: {
      /** 第二行（入口页面）前展示会话存活状态，未知状态不渲染。 */
      renderPrefix: ({ row, section }) => {
        if (section.index !== 1) return undefined;
        const active = row[SESSION_ACTIVE_FIELD];
        /** 与 timeline-transform 口径一致：仅布尔值才渲染状态，空串等非布尔值视为未知不展示 */
        if (typeof active !== 'boolean') return undefined;
        return (<RumSessionStatus active={active} />) as unknown as VNode;
      },
    },
  },
  /** 页面视角中通过页面 ID 判定 URL 字段能否打开详情。 */
  [VIEW_URL_FIELD]: {
    byMode: {
      [RumModeEnum.SPAN]: { itemTextClass: 'rum-field-view-url' },
      [RumModeEnum.VIEW]: {
        renderValue: slot => renderDetail(slot, hasFieldValue(slot.context.row[VIEW_ID_FIELD])),
      },
    },
    composite: {
      renderSuffix: context => renderRelated(context),
    },
  },
  [SPAN_TYPE_FIELD]: {
    badge: { resolve: spanTypeContent },
    resolveContent: spanTypeContent,
    formatText: ({ placement, value }) =>
      placement === 'column' && typeof value === 'string' ? getRumSpanTypeLabel(value) : undefined,
  },
  /** 匹配 events.* 独立列，各事件字段可以单独定义复合标签样式。 */
  [EVENTS_FIELD_PREFIX]: {
    byMode: { [RumModeEnum.SPAN]: { renderColumn: renderEvents } },
  },
  kind: { badge: { resolve: kindContent }, resolveContent: kindContent },
  'attributes.outcome.type': {
    badge: { className: 'rum-badge-label', resolve: resolveOutcomeContent },
    resolveContent: resolveOutcomeContent,
  },
  'attributes.resource.cache.hit': {
    badge: { resolve: resolveCacheHitContent },
    resolveContent: resolveCacheHitContent,
  },
  /** Resource 资源大小的第二行资源获取方式按设计稿使用括号包裹。 */
  'attributes.resource.delivery_type': {
    formatText: ({ value }) =>
      value === null || value === undefined || value === '' ? undefined : `(${String(value)})`,
  },
  'status.code': {
    badge: { className: 'rum-badge-label', resolve: statusBadge },
    columnTag: { resolveStyle: statusColumnStyle },
    resolveContent: statusContent,
  },
  'attributes.http.response.status_code': {
    badge: { resolve: httpStatusBadge },
    columnTag: { resolveStyle: httpStatusColumnStyle },
  },
  'attributes.http.request.method': { columnTag: {} },
  'attributes.action.frustration.type': { badge: { className: 'rum-badge-long-task rum-badge-label' } },
  [ACTION_TARGET_SELECTOR_FIELD]: {
    byMode: {
      [RumModeEnum.SPAN]: {
        /** 仅在 Action 的复合列子项中展示可悬浮的 Selector 路径，其他位置沿用默认渲染。 */
        renderValue: ({ context: { placement, row, rowId }, ctx }) => {
          const selector = row[ACTION_TARGET_SELECTOR_FIELD];
          if (
            placement !== 'item' ||
            row[SPAN_TYPE_FIELD] !== 'action' ||
            typeof selector !== 'string' ||
            !selector.trim()
          )
            return;

          return (
            <ActionTargetCell
              colId={ACTION_TARGET_SELECTOR_FIELD}
              hoverPopoverTools={ctx.hoverPopoverTools}
              rowId={rowId}
              selector={selector}
            />
          ) as unknown as VNode;
        },
      },
    },
  },
  'attributes.action.type': { badge: { className: 'rum-badge-action' } },
  'attributes.long_task.entry_type': { badge: { className: 'rum-badge-long-task rum-badge-label' } },
  'attributes.resource.type': { badge: { className: 'rum-badge-resource' } },
  'attributes.view.loading_type': {
    badge: { className: 'rum-badge-view rum-badge-label', resolve: resolveViewLoadingBadge },
  },
  'events.attributes.exception.type': { badge: { className: 'rum-badge-error' } },
  /** 视口尺寸在复合标签中使用固定图标。 */
  'virtual.viewport': {
    badge: {
      className: 'rum-badge-label',
      resolve: () => ({ icon: { icon: 'icon-chuangkou', className: 'rum-field-badge-icon is-viewport' } }),
    },
  },
  'attributes.view.url': { itemTextClass: 'rum-field-full-url' },
  'attributes.url.full': { itemTextClass: 'rum-field-full-url' },
  /** Error 错误位置分段使用等宽字体。 */
  'attributes.code.filepath': { itemTextClass: 'rum-field-mono' },
  'attributes.code.lineno': { itemTextClass: 'rum-field-mono' },
  'attributes.code.column': { itemTextClass: 'rum-field-mono' },
  action_count: {
    byMode: {
      [RumModeEnum.SESSION]: countRule({ idField: SESSION_ID_FIELD, targetMode: RumModeEnum.SPAN, spanType: 'action' }),
      [RumModeEnum.VIEW]: viewCount,
    },
  },
  error_count: {
    byMode: {
      [RumModeEnum.SESSION]: countRule({ idField: SESSION_ID_FIELD, targetMode: RumModeEnum.SPAN, spanType: 'error' }),
      [RumModeEnum.VIEW]: viewCount,
    },
  },
  view_count: {
    byMode: { [RumModeEnum.SESSION]: countRule({ idField: SESSION_ID_FIELD, targetMode: RumModeEnum.VIEW }) },
  },
  request_count: { byMode: { [RumModeEnum.VIEW]: viewCount } },
};

/** 普通字段沿用通用渲染和接口元数据。 */
const defaultRule: FieldRule = {};

/**
 * @description 按实际字段名读取展示和交互规则。
 * @param fieldName 展示列或复合成员对应的字段键
 * @returns 字段规则，未登记时使用通用配置
 */
export const getFieldRule = (fieldName: string): FieldRule => {
  return Object.hasOwn(fieldRules, fieldName) ? fieldRules[fieldName] : defaultRule;
};

/**
 * @description 选择独立列的整体渲染器，事件字段允许按前缀匹配。
 * @param fieldName 当前列的字段键
 * @param mode 当前检索视角
 * @returns 字段或事件前缀的渲染器，未配置时返回 undefined
 */
export const getPlainCellRenderer = (fieldName: string, mode: RumModeType) => {
  const renderColumn = getFieldRule(fieldName).byMode?.[mode]?.renderColumn;
  if (renderColumn || !fieldName.startsWith(EVENTS_FIELD_PREFIX)) return renderColumn;
  return fieldRules[EVENTS_FIELD_PREFIX].byMode?.[mode]?.renderColumn;
};
