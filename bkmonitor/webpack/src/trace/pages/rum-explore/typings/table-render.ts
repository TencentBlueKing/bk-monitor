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
import type { CSSProperties, VNodeChild } from 'vue';

import type { CellIconConfig } from '../components/rum-explore-table/components/cell-icon/cell-icon';
import type { SPAN_KIND_MAPS } from '../constants';
import type { IRumCountDrillDown } from './common';
import type { RumModeType } from './enum';
import type { IRumSpanRecord } from './record';
import type { IRumTraceInfo } from './trace-link';
import type { IRumCompositeItem, IRumField } from './view-config';
import type { IUsePopoverTools } from '@/pages/alarm-center/components/alarm-table/hooks/use-popover';
import type {
  BaseTableColumn,
  TableCellRenderContext,
} from '@/pages/trace-explore/components/trace-explore-table/typing';

/** 字段在复合标签位置的展示规则。 */
export interface BadgeRule {
  /** 同一字段的所有复合标签共用的样式类。 */
  className?: string;
  /** 按单个原始值解析文案、图标和颜色，数组标签逐项调用。 */
  resolve?: (value: unknown) => BadgePresentation | undefined;
}

/** 渲染单个复合区域时使用的上下文。 */
export interface CompositeEntryContext extends FieldCellContext {
  /** 当前区域及其已解析的可见成员。 */
  section: Readonly<CompositeRow>;
}

/** 已解析元信息和展示条件的成员定义。 */
export interface CompositeMember {
  /** 接口字段索引中的成员元信息。 */
  field: IRumField;
  /** 当前成员是否为接口指定的主字段。 */
  isPrimary: boolean;
  /** 该成员在配置中的位置标识。 */
  key: string;
  /** 由接口 show_if 预处理得到的条件字段和允许值集合，所有字段均须命中。 */
  showIf: Array<[string, Set<string>]>;
  /** 接口声明的成员类型，link 正文可提供默认外链。 */
  type?: IRumCompositeItem['type'];
}

/** 复合列可覆盖各区域的渲染。undefined 继续回退，null 隐藏该处内容。 */
export interface CompositeRenderRule {
  /** 根据整格可见内容生成根节点属性，例如 Trace 的观察标记。 */
  getRootAttrs?: (context: FieldCellContext) => Record<string, string | undefined> | undefined;
  /** 优先于成员规则执行的单个标签渲染，数组标签逐项调用。 */
  renderBadge?: (slot: FieldRuleBadgeSlot, entry: CompositeEntryContext) => VNodeChild;
  /** 优先于成员规则执行的单个正文成员渲染。 */
  renderItem?: (slot: FieldRuleValueSlot, entry: CompositeEntryContext) => VNodeChild;
  /** 正文前的入口，返回 undefined 时回退到默认外链。 */
  renderPrefix?: (context: CompositeEntryContext) => VNodeChild;
  /** 标签后的入口，例如关联 Session 或 Trace。 */
  renderSuffix?: (context: CompositeEntryContext) => VNodeChild;
  /** 判断复合成员是否参与渲染，返回 false 时该成员不渲染且不占位。 */
  shouldRenderMember?: (member: CompositeValue, section: CompositeRow) => boolean;
}

/** 某条记录中最终可见的复合列行。 */
export interface CompositeRow {
  /** 位于正文后的可见标签。 */
  badges: CompositeValue[];
  /** 在接口配置中的行序号，用于区分主行和次行。 */
  index: number;
  /** 按配置顺序排列的可见正文成员。 */
  items: CompositeValue[];
  /** 两个可见正文成员之间的连接符。 */
  separator: string;
}

/** 与记录无关的复合列行布局。 */
export interface CompositeSection {
  /** 按配置顺序解析的标签成员。 */
  badges: CompositeMember[];
  /** 在原始 sections 配置中的位置。 */
  index: number;
  /** 按配置顺序解析的正文成员。 */
  items: CompositeMember[];
  /** 正文成员之间的连接符。 */
  separator: string;
}

/** 已定位到当前原始行的复合成员。 */
export interface CompositeValue {
  /** 成员的字段元信息。 */
  field: IRumField;
  /** 主字段无值时保留该成员的位置。 */
  isPlaceholder: boolean;
  /** 由成员位置生成的键，同一字段重复出现时依然唯一。 */
  key: string;
  /** 从区域配置保留的成员类型，供区域渲染器读取。 */
  type?: IRumCompositeItem['type'];
  /** 原始行中该字段的值。 */
  value: unknown;
}

/** 当前视角下计数字段的下钻目标。 */
export interface CountDrillDown extends Pick<IRumCountDrillDown, 'spanType' | 'targetMode'> {
  /** 从当前行读取筛选值并用于下钻条件的 ID 字段。 */
  idField: string;
}

/** 点击列头分析入口时打开的字段及其可切换范围。 */
export interface FieldAnalysisSelection {
  /** 复合列中支持分析的字段，按布局顺序排列。 */
  candidates: IRumField[];
  /** 初始分析字段，优先使用复合列的 primary。 */
  field: IRumField;
}

/** 单个标签的插槽参数，数组项的原始下标保存在 target 中。 */
export interface FieldBadgeSlot {
  /** 由默认标签计算的基础类名、图标布局和评级样式。 */
  className: Array<string | undefined>;
  /** 当前标签对应的字段和值，数组标签使用当前项的原始值。 */
  context: ValueContext<'badge'>;
  /** 当前标签按原始值解析得到的样式。 */
  style?: CSSProperties;
  /** 条件菜单使用的字段、行标识与原数组下标。 */
  target: FieldTargetInfo;
  /** 渲染图标和文案，供自定义标签容器复用。 */
  renderContent: () => VNodeChild;
  /** 渲染包含条件菜单定位属性的完整标签。 */
  renderDefault: () => VNodeChild;
}

/** 复合列各区域共用的记录、可见行和渲染能力。 */
export interface FieldCellContext {
  /** 当前表格提供的事件、悬浮层及关联记录查询能力。 */
  ctx: RumRenderContext;
  /** 复合列本身的字段元信息。 */
  field?: IRumField;
  /** 复合列的展示键。 */
  fieldName: string;
  /** 列表接口返回的原始记录。 */
  row: IRumSpanRecord;
  /** 用于条件菜单和详情定位的表格行标识。 */
  rowId: string;
  /** 经过取值和展示条件过滤的区域，保留接口中的行序号。 */
  rows: readonly CompositeRow[];
}

/** 字段正文的图标和备用文案。 */
export interface FieldContent {
  /** 字段默认图标。 */
  icon?: CellIconConfig;
  /** 枚举和格式化规则未提供文案时使用的文本。 */
  text?: string;
}

/** 表格共用的悬浮层控制器。 */
export type FieldHoverTools = Pick<IUsePopoverTools, 'clearPopoverTimer' | 'hidePopover' | 'showPopover'>;

/** 字段在表格中的展示位置，影响标签样式和可用的点击动作。 */
export type FieldPlacement = 'badge' | 'column' | 'item';

/** 标准字段值渲染所用的展示配置。 */
export interface FieldPresentation {
  /** 复合列标签的展示配置。 */
  badge?: BadgeRule;
  /** 字段出现在复合列正文时附加的文本样式类。 */
  itemTextClass?: string;
  /** 自定义字段展示文本，返回 undefined 时使用通用格式化。 */
  formatText?: (context: ValueContext<'column' | 'item'>) => string | undefined;
  /** 根据原始值解析独立列和复合正文的图标及备用文案。 */
  resolveContent?: (value: unknown) => FieldContent;
  /** 根据当前行上下文为正文和单值标签附加状态样式。 */
  valueClass?: (context: ValueContext) => string;
  /** 配置存在时，独立列使用标签样式。 */
  columnTag?: {
    /** 根据原始值解析独立列标签的颜色等样式。 */
    resolveStyle?: (value: unknown) => CSSProperties | undefined;
  };
}

/** 按字段名登记的 RUM 表格展示和交互规则。 */
export interface FieldRule extends FieldPresentation {
  /** 随当前检索视角变化的独立列布局和字段插槽。 */
  byMode?: Partial<Record<RumModeType, FieldModeRule>>;
  /** 独立列正文的自定义省略样式。 */
  columnEllipsisClass?: string;
  /** 作为复合列时的区域渲染配置。 */
  composite?: CompositeRenderRule;
}

/** 规则适配层向标签插槽提供的表格能力。 */
export interface FieldRuleBadgeSlot extends FieldBadgeSlot {
  /** 自定义标签可用的表格事件和悬浮层控制。 */
  ctx: RumRenderContext;
}

/** 规则适配层向正文插槽提供的表格能力。 */
export interface FieldRuleValueSlot extends FieldValueSlot {
  /** 自定义正文可用的表格事件和悬浮层控制。 */
  ctx: RumRenderContext;
}

/** 条件菜单定位字段值所需的行和字段信息。 */
export interface FieldTargetInfo {
  /** 值实际所属的字段名。 */
  fieldName: string;
  /** 数组标签在原始数组中的下标。 */
  index?: number;
  /** 当前记录的表格行标识。 */
  rowId: string;
  /** 是否允许对该字段打开检索条件菜单。 */
  searchable: boolean;
}

/** 插槽复用默认正文时显式提供的节点属性和事件。 */
export interface FieldValueRenderOptions {
  /** 叠加到默认正文容器的样式类。 */
  class?: string;
  /** 条件菜单的触发方式，详情占用左键时使用右键。 */
  menuTrigger?: 'click' | 'contextmenu';
  /** 默认复用正文溢出提示，插槽提供自己的提示时可关闭。 */
  overflowTooltip?: boolean;
  /** 绑定到正文容器的点击处理，例如打开详情。 */
  onClick?: (event: MouseEvent) => void;
  /** 自定义悬浮提示的展示处理。 */
  onMouseenter?: (event: MouseEvent) => void;
  /** 自定义悬浮提示的收起处理。 */
  onMouseleave?: (event: MouseEvent) => void;
}

/** 正文插槽可完整替换节点，也可复用带条件菜单定位的默认正文。 */
export interface FieldValueSlot {
  /** 当前正文的字段、原始值和展示位置。 */
  context: ValueContext<'column' | 'item'>;
  /** 默认正文用于条件菜单的定位信息。 */
  target: FieldTargetInfo;
  /** 经枚举、单位及字段规则处理后的展示文本。 */
  text: string;
  /** 保留条件菜单定位属性，并允许调整样式、提示和点击事件。 */
  renderDefault: (options?: FieldValueRenderOptions) => VNodeChild;
  /** 仅渲染正文文本，保留当前位置的省略和默认溢出提示。 */
  renderText: () => VNodeChild;
}

/** 独立列整体渲染所用的数据和表格能力。 */
export interface PlainCellContext {
  /** 共享表格实际传给渲染器的列配置。 */
  column: BaseTableColumn;
  /** RUM 表格提供的业务事件和悬浮层等能力。 */
  ctx: RumRenderContext;
  /** 用于格式化独立列取值的字段元信息。 */
  field?: IRumField;
  /** 独立列从原始记录取值的字段键。 */
  fieldName: string;
  /** 列表接口返回的原始记录。 */
  row: IRumSpanRecord;
  /** 用于条件菜单或抽屉定位的表格行标识。 */
  rowId: string;
  /** 共享表格单元格的行标识、运行时参数及省略配置。 */
  tableCtx: TableCellRenderContext;
}

/** 当前表格实例的能力契约。视角由 getter 读取，避免捕获旧上下文。 */
export interface RumRenderContext {
  /** 由表格或页面处理的业务事件。 */
  events: RumRenderEvents;
  /** 表格共用的悬浮层控制。 */
  hoverPopoverTools: FieldHoverTools;
  /** 当前检索视角，切换后通过 getter 读取。 */
  readonly mode: RumModeType;
  /** 按关联 ID 读取已查询到的 Trace 信息。 */
  getTraceInfo: (traceId: string) => IRumTraceInfo | undefined;
  /** 判断事件详情抽屉是否关联当前行和字段。 */
  isActive: (rowId: string, fieldName: string) => boolean;
}

/** 表格提供的业务事件，渲染函数只负责绑定，页面负责执行。 */
export interface RumRenderEvents {
  onColumnSort: (order: RumSortOrder, field?: string) => void;
  onCountClick: (payload: IRumCountDrillDown) => void;
  onEventsCellClick: (row: IRumSpanRecord, fieldName: string) => void;
  onFieldAnalysis: (trigger: Element, selection: FieldAnalysisSelection) => void;
  onOpenDetail: (row: IRumSpanRecord) => void;
  onOpenSessionDetail: (row: IRumSpanRecord, sessionId: string) => void;
  onOpenTraceDetail: (trace: IRumTraceInfo) => void;
}

/** 表头排序状态，空串表示未排序。 */
export type RumSortOrder = '' | 'asc' | 'desc';

/** Trace 的 kind 图标定义兼容通用的表格渲染回调。 */
export type SpanKindPrefixIcon = (typeof SPAN_KIND_MAPS)[number]['prefixIcon'];

/** 独立列和复合成员共用的字段渲染参数。 */
export interface ValueContext<Placement extends FieldPlacement = FieldPlacement> {
  /** 用于枚举、单位和权限推导的字段元信息。 */
  field?: IRumField;
  /** 当前值所对应的真实字段名。 */
  fieldName: string;
  /** 当前字段在单元格中的展示位置。 */
  placement: Placement;
  /** 提供详情、下钻和按行确定单位的原始记录。 */
  row: IRumSpanRecord;
  /** 单元格菜单回溯原始记录所用的行标识。 */
  rowId: string;
  /** 未经展示格式化的原始字段值。 */
  value: unknown;
}

interface BadgePresentation extends FieldContent {
  style?: CSSProperties;
}

/** 字段在单个检索视角下的布局和内容渲染。 */
interface FieldModeRule {
  /** 只应用于独立列，与单元格有没有点击动作无关。 */
  columnAlign?: 'center' | 'left' | 'right';
  /** 仅在当前视角的复合列正文中附加的文本样式类。 */
  itemTextClass?: string;
  /** 复合标签插槽。返回 undefined 时使用默认标签，null 表示不渲染。 */
  renderBadge?: (slot: FieldRuleBadgeSlot) => VNodeChild;
  /** 独立列整体渲染。返回 undefined 时继续渲染标准正文。 */
  renderColumn?: (context: PlainCellContext) => VNodeChild;
  /** 独立列或复合正文插槽。返回 undefined 时使用默认正文，null 表示不渲染。 */
  renderValue?: (slot: FieldRuleValueSlot) => VNodeChild;
}
