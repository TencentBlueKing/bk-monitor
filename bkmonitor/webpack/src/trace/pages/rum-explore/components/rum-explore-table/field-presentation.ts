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
import { h } from 'vue';

import {
  RUM_HTTP_STATUS_CODE_MAP,
  RUM_OUTCOME_TYPE_MAP,
  RUM_STATUS_CODE_MAP,
  RUM_VIEW_LOADING_TYPE_ICONS,
  RumHttpStatusCodeGroupEnum,
  RumRatingEnum,
  SPAN_KIND_MAPS,
  SPAN_TYPE_FIELD,
  SPAN_TYPE_META,
} from '../../constants';

import type {
  FieldContent,
  IRumField,
  IRumFieldRatingConfig,
  RumRatingType,
  SpanKindPrefixIcon,
  ValueContext,
} from '../../typings';
import type { CellIconConfig } from './components/cell-icon/cell-icon';

/** 接口评级、Vital 默认阈值和 Custom 状态共用同一组样式类。 */
const RATING_VALUE_CLASSES = new Map<string, string>(
  Object.values(RumRatingEnum).map(rating => [rating, `rum-rating-value is-${rating.replace('_', '-')}`])
);

/** Custom 耗时按状态着色，未设置、正常、异常分别使用橙色、绿色和红色。 */
const CUSTOM_STATUS_RATINGS: Record<number, RumRatingType> = {
  0: RumRatingEnum.NEEDS_IMPROVEMENT,
  1: RumRatingEnum.GOOD,
  2: RumRatingEnum.POOR,
};

/** 各指标的良好和需改进上界均包含边界值。CLS 无单位，其余指标使用毫秒。 */
const VITAL_METRIC_RATING_THRESHOLDS: Record<string, [number, number]> = {
  cls: [0.1, 0.25],
  fcp: [1800, 3000],
  inp: [200, 500],
  lcp: [2500, 4000],
  ttfb: [800, 1800],
};

/**
 * @description 按顺序取首个未设上界或数值未超出上界的评级，未命中时取最后一档。
 * @param thresholds 上界升序的评级阈值
 * @param value 字段原始值
 * @returns 评级样式类，数组、非有限数值或无有效评级时返回空串
 * @throws {TypeError} 原始值为 Symbol 等无法用 Number 转换的值时抛出
 */
export const getRatingClassByConfig = (thresholds: IRumFieldRatingConfig[] | undefined, value: unknown) => {
  const number = Number(value);
  if (!thresholds?.length || Array.isArray(value) || !Number.isFinite(number)) return '';
  const match = thresholds.find(item => item.value === undefined || number <= item.value) ?? thresholds.at(-1);
  return RATING_VALUE_CLASSES.get(match?.rating) ?? '';
};

/**
 * @description 为字段正文和单个标签应用接口下发的评级阈值。
 * @param field 包含评级阈值的字段元信息
 * @param value 字段原始值
 * @returns 对应的评级样式类，无有效评级时返回空串
 * @throws {TypeError} 原始值为 Symbol 等无法用 Number 转换的值时抛出
 */
export const getRatingClass = (field: IRumField | undefined, value: unknown) =>
  getRatingClassByConfig(field?.rating_config, value);

/**
 * @description 根据 Custom 记录的状态为耗时字段着色。
 * @param context 提供 Span 类型和状态码的单元格上下文
 * @returns 状态对应的评级样式类，其他类型或未知状态返回空串
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const resolveCustomValueClass = ({ row, value }: ValueContext) => {
  if (row[SPAN_TYPE_FIELD] !== 'custom') return '';
  // 0 耗时保持普通正文色，不按 Custom 状态着警告色
  if (value !== '' && value !== null && value !== undefined && Number(value) === 0) return '';
  const rating = CUSTOM_STATUS_RATINGS[Number(row['status.code'])];
  return RATING_VALUE_CLASSES.get(rating) ?? '';
};

/**
 * @description 接口未提供有效评级时，按当前 Vital 指标的默认阈值补充样式。
 * @param context 包含指标名、原始值和字段评级配置的单元格上下文
 * @returns 默认阈值对应的样式类，已有接口评级、指标未知或数值非有限时返回空串
 * @throws {TypeError} 原始值为 Symbol 等无法用 Number 转换的值时抛出
 */
export const resolveVitalValueClass = ({ field, row, value }: ValueContext) => {
  // 正文和单值标签已应用接口评级，避免同时附加两档颜色。
  if (getRatingClass(field, value)) return '';
  const metric = String(row['attributes.vital.metric'] ?? '').toLowerCase();
  const thresholds = VITAL_METRIC_RATING_THRESHOLDS[metric];
  const number = Number(value);
  if (!thresholds || !Number.isFinite(number)) return '';

  let rating: RumRatingType = RumRatingEnum.POOR;
  if (number <= thresholds[0]) rating = RumRatingEnum.GOOD;
  else if (number <= thresholds[1]) rating = RumRatingEnum.NEEDS_IMPROVEMENT;
  return RATING_VALUE_CLASSES.get(rating) ?? '';
};

/**
 * @description 用 HTTP 状态码的百位分组，供独立列和复合标签查询配色。
 * @param value 原始 HTTP 状态码
 * @returns HTTP 状态码分组，例如 204 和 206 均返回 2
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
const getHttpStatusGroup = (value: unknown) => Math.floor(Number(value) / 100);

/**
 * @description 将 Span 和 HTTP 状态配置转换为独立列标签样式。
 * @template Config 保留两种状态映射各自的颜色类型
 * @param config 状态码对应的前景色和背景色
 * @returns 标签样式，未知状态返回 undefined 以沿用默认配色
 */
const getColumnTagStyle = <Config extends { tagBgColor: string; tagColor: string }>(
  config: Config | undefined
): undefined | { backgroundColor: Config['tagBgColor']; color: Config['tagColor'] } => {
  if (config) return { color: config.tagColor, backgroundColor: config.tagBgColor };
};

/**
 * @description 按 HTTP 状态码分组选取复合标签底色，2xx 使用复合标签专用的绿色。
 * @param value 原始 HTTP 状态码
 * @returns 标签色变量，未知分组返回 undefined
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const httpStatusBadge = (value: unknown) => {
  const group = getHttpStatusGroup(value);
  const config = RUM_HTTP_STATUS_CODE_MAP[group];
  if (!config) return;
  const tint = group === RumHttpStatusCodeGroupEnum.SUCCESS ? '#23ad89' : config.tagBgColor;
  return { style: { '--rum-badge-tint': tint } };
};

/**
 * @description 为独立列标签提供 HTTP 状态码前景与背景色。
 * @param value 原始 HTTP 状态码
 * @returns 分组配色，未知分组返回 undefined
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const httpStatusColumnStyle = (value: unknown) =>
  getColumnTagStyle(RUM_HTTP_STATUS_CODE_MAP[getHttpStatusGroup(value)]);

/**
 * @description 为复合标签逐项解析 Span 状态文案和标签色变量。
 * @param value 原始 Span 状态码
 * @returns 包含状态别名和标签颜色的配置，未知状态返回 undefined
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const statusBadge = (value: unknown) => {
  const config = RUM_STATUS_CODE_MAP[Number(value)];
  if (config) return { text: config.alias, style: { '--rum-badge-tint': config.tagColor } };
};

/**
 * @description 为独立列标签提供 Span 状态码对应的配色。
 * @param value 原始 Span 状态码
 * @returns 独立列标签的前景色和背景色，未知状态返回 undefined
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const statusColumnStyle = (value: unknown) => getColumnTagStyle(RUM_STATUS_CODE_MAP[Number(value)]);

/**
 * @description 按 Span 状态码提供备用文案，接口枚举别名优先展示。
 * @param value 原始 Span 状态码
 * @returns 包含状态别名的正文配置，未知状态的 text 为 undefined
 * @throws {TypeError} 状态码为 Symbol 等无法用 Number 转换的值时抛出
 */
export const statusContent = (value: unknown): FieldContent => ({ text: RUM_STATUS_CODE_MAP[Number(value)]?.alias });

/**
 * @description 将旧字库类名拆成图标名和样式类，字库基础类由 CellIcon 提供。
 * @param fontClasses 包含图标名和样式类的字库类名
 * @param className 调用方补充的图标样式类
 * @returns CellIcon 配置，无图标名时返回 undefined
 */
const toFontIconConfig = (fontClasses: string, className: string): CellIconConfig | undefined => {
  const [icon, ...styleClasses] = fontClasses
    .trim()
    .split(/\s+/)
    .filter(name => name !== 'icon-monitor');
  return icon ? { icon, className: [className, ...styleClasses].join(' ') } : undefined;
};

/**
 * @description 判断 Trace 的 kind 图标是否可直接用于 RUM 字段。
 * @param icon Trace 的 kind 图标类名或渲染回调
 * @returns 回调无需表格上下文时返回 true
 */
const isContextFreeKindIcon = (
  icon: SpanKindPrefixIcon | undefined
): icon is () => ReturnType<Exclude<SpanKindPrefixIcon, string>> => typeof icon === 'function' && icon.length === 0;

/**
 * @description 复用 Trace 的 kind 枚举别名及图标。
 * @param value 原始 kind 值
 * @returns 适配 CellIcon 的图标和备用文案
 * @throws {TypeError} kind 为 Symbol 等无法用 Number 转换的值时抛出
 */
export const kindContent = (value: unknown): FieldContent => {
  const meta = SPAN_KIND_MAPS[Number(value)];
  const icon = meta?.prefixIcon;
  if (typeof icon === 'string') return { text: meta.alias, icon: toFontIconConfig(icon, 'prefix-icon') };
  return { text: meta?.alias, icon: isContextFreeKindIcon(icon) ? { icon } : undefined };
};

/**
 * @description 读取 Span 类型的展示元数据，优先使用图片图标，其次使用字库图标。
 * @param value 原始 Span 类型
 * @returns 类型对应的图标和备用文案
 */
export const spanTypeContent = (value: unknown): FieldContent => {
  const { icon: source, fontIcon, label } = SPAN_TYPE_META[String(value)] ?? {};
  if (source) return { text: label, icon: { icon: () => h('img', { class: 'span-type-icon', alt: '', src: source }) } };
  return {
    text: label,
    icon: fontIcon ? toFontIconConfig(fontIcon, 'span-type-font-icon') : undefined,
  };
};

/**
 * @description 将资源缓存命中显示为 HIT 和勾选图标。
 * @param value 接口返回的布尔值或字符串
 * @returns 命中时的展示配置，其余值交给默认格式化
 */
export const resolveCacheHitContent = (value: unknown): FieldContent =>
  value === true || value === 'true' ? { text: 'HIT', icon: { icon: 'icon-mc-check-small' } } : {};

/**
 * @description 解析操作结果的文案和状态图标。
 * @param value 接口返回的原始结果枚举
 * @returns 已登记的文案和图标，未知枚举交给默认格式化
 */
export const resolveOutcomeContent = (value: unknown): FieldContent => {
  const meta = RUM_OUTCOME_TYPE_MAP[String(value)];
  return {
    text: meta?.label,
    icon: meta?.icon ? { icon: meta.icon, className: `prefix-icon ${meta.className}` } : undefined,
  };
};

/**
 * @description 按页面加载类型选择复合标签图标。
 * @param value 单个标签对应的原始加载类型
 * @returns 已登记的图标配置，未知类型返回 undefined
 */
export const resolveViewLoadingBadge = (value: unknown): FieldContent | undefined => {
  const type = String(value);
  if (!Object.hasOwn(RUM_VIEW_LOADING_TYPE_ICONS, type)) return;
  return { icon: { icon: RUM_VIEW_LOADING_TYPE_ICONS[type], className: 'rum-field-badge-icon' } };
};
