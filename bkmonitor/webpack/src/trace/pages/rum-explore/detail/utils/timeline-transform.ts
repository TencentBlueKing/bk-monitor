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
import dayjs from 'dayjs';
import { hexToRgba } from 'monitor-common/utils/colorHelpers';

import { RumRatingEnum, SPAN_TYPE_META } from '../../constants';
import { formatUnitValue } from '../../utils';
import { buildWaterfall, matchRating } from '../composables/use-detail-sections';
import {
  RATING_FALLBACK_META,
  RUM_VIEW_LOADING_TYPE_ALIAS,
  SectionKeyEnum,
  TIMELINE_REQUEST_RESOURCE_TYPES,
  TIMELINE_STATUS_CODE_COLOR,
  TIMELINE_STATUS_CODE_FALLBACK_COLOR,
  TIMELINE_TAG_BG_ALPHA,
  VITAL_METRIC_META,
} from '../constants';
import { RumSectionTypeEnum } from '../constants';
import { getTimelineSpanTypeConfig } from '../registry/timeline-span-registry';

import type { IRumTraceInfo } from '../../typings';
import type { IRumWaterfallData } from '../typings';
import type {
  IRumTimelineNode,
  IRumTimelineRecord,
  IRumTimelineSpanVM,
  IRumTimelineViewVM,
  IRumTimelineVitalVM,
  RumTimelineStatusType,
} from '../typings';

/** 未登记类型的标签主色 */
const FALLBACK_TAG_COLOR = '#8F9FBD';

/** View 头部指标的固定展示顺序：与设计稿一致，缺失的指标保留占位 */
const TIMELINE_VITAL_ORDER = ['lcp', 'inp', 'cls', 'fcp', 'ttfb'];

/** 指标缺失时占位符的置灰颜色 */
const VITAL_PLACEHOLDER_COLOR = '#7B8BA8';

/** View 头部指标的评级文字色：取设计稿色值，其它区域的评级配色仍走 RATING_META */
const VITAL_RATING_COLOR: Record<string, string> = {
  [RumRatingEnum.GOOD]: '#23AD89',
  [RumRatingEnum.NEEDS_IMPROVEMENT]: '#F5A11D',
  [RumRatingEnum.POOR]: '#DB2C2C',
};

/** 构造链路上下文列表项所需的上下文 */
export interface IRumTimelineBuildCtx {
  currentSpanId: string;
  /** 已展开子节点的 Span */
  expandedNodes: Set<string>;
  recordMap: Map<string, IRumTimelineRecord>;
  /** 已检索到所属应用的关联 Trace，未命中的 trace_id 不展示入口 */
  traceInfoMap: Map<string, IRumTraceInfo>;
}

const isValidNumber = (value: unknown) => value !== null && value !== undefined && Number.isFinite(Number(value));

const getAttributes = (record?: IRumTimelineRecord): Record<string, any> => record?.origin_data?.attributes ?? {};

const getSectionData = (record: IRumTimelineRecord | undefined, key: string) =>
  record?.sections?.find(section => section.key === key)?.data as Record<string, any> | undefined;

/** @description 按 span_id 索引节点详情 */
export function buildRecordMap(records: IRumTimelineRecord[] = []) {
  return new Map(records.map(record => [record.span_id, record]));
}

/**
 * @description 把一层子节点翻译成 Span 行列表，已展开的节点递归拼接其子节点
 *
 * 同级 Span 全部展示，不做折叠；子级展开 / 收起由 expandedNodes 控制。
 */
export function buildTimelineItems(
  nodes: IRumTimelineNode[] | undefined,
  ctx: IRumTimelineBuildCtx,
  level = 0
): IRumTimelineSpanVM[] {
  if (!nodes?.length) return [];
  const items: IRumTimelineSpanVM[] = [];
  for (const node of nodes) {
    const span = buildSpanVM(node, ctx, level);
    items.push(span);
    if (span.expanded) items.push(...buildTimelineItems(node.children, ctx, level + 1));
  }
  return items;
}

/**
 * @description View 头部视图模型，取值口径见 timeline 接口协议 2.12.3
 * @param formatField 字段格式化函数，路由类型取 view_config 里的枚举别名
 * @param status timeline 接口返回的会话 / View 状态
 */
export function buildViewVM(
  viewNode: IRumTimelineNode,
  recordMap: Map<string, IRumTimelineRecord>,
  currentSpanId: string,
  formatField: (fieldName: string, value: unknown) => string,
  status: RumTimelineStatusType
): IRumTimelineViewVM {
  const record = recordMap.get(viewNode.span_id);
  const attributes = getAttributes(record);
  const children = viewNode.children ?? [];
  const keyInfo = getSectionData(record, SectionKeyEnum.KEY_INFO);
  const duration = keyInfo?.duration?.['display.view.duration'];
  const loadingTime = keyInfo?.loading?.['attributes.view.loading_time'];
  const waterfallData = record?.sections?.find(section => section.type === RumSectionTypeEnum.WATERFALL)?.data as
    | IRumWaterfallData
    | undefined;
  /** loading_type 原始值与枚举别名：view_config 未配置别名时用前端枚举兜底 */
  const loadingTypeValue = String(attributes['view.loading_type'] ?? '');
  const loadingTypeText = formatField('attributes.view.loading_type', loadingTypeValue);
  const loadingTypeAlias = RUM_VIEW_LOADING_TYPE_ALIAS[loadingTypeValue];
  /** 页面标题优先取路径模板，参数化路由下比 Span 名称更准确；缺失时回退 Span 名称 */
  const urlTemplate = String(attributes['view.url_template'] ?? '').trim();
  return {
    spanId: viewNode.span_id,
    title: urlTemplate || record?.origin_data?.span_name || viewNode.span_id,
    isCurrent: viewNode.span_id === currentSpanId,
    status,
    timeText: formatViewTime(attributes, record?.origin_data),
    viewportText: formatViewport(attributes),
    url: String(attributes['view.url'] ?? ''),
    urlText: formatViewUrl(attributes),
    loadingType: loadingTypeText === loadingTypeValue && loadingTypeAlias ? loadingTypeAlias : loadingTypeText,
    loadingTypeValue,
    loadingText: isValidNumber(loadingTime) ? formatUnitValue(Number(loadingTime), 'ms') : '',
    vitalMetrics: buildVitalMetricsVM(getSectionData(record, SectionKeyEnum.WEB_VITALS)),
    waterfall: waterfallData?.groups?.some(group => group.phases?.length)
      ? buildWaterfall(waterfallData, getAttributes(record).span_type)
      : undefined,
    requestCount: countSubtree(children, recordMap, item =>
      TIMELINE_REQUEST_RESOURCE_TYPES.has(getAttributes(item)['resource.type'])
    ),
    actionCount: children.filter(child => getAttributes(recordMap.get(child.span_id)).span_type === 'action').length,
    eventCount: countSubtree(children, recordMap, () => true),
    errorCount: countSubtree(children, recordMap, item => {
      const attributes = getAttributes(item);
      return attributes.span_type === 'error' || attributes.error === true || item?.origin_data?.status.code === 2;
    }),
    durationText: isValidNumber(duration) ? formatUnitValue(Number(duration), 'ms') : '',
  };
}

/** @description View 开始时间，HH:mm:ss.SSS；接口时间以微秒存储，缺失或为旧格式时返回 -- */
function formatViewTime(attributes: Record<string, any>, originData?: Record<string, any>): string {
  const time = isValidNumber(originData?.start_time) ? originData.start_time : attributes['view.started_at'];
  /** 微秒时间戳量级在 1e15 以上，秒 / 毫秒级的旧数据无法还原日期，直接置空 */
  if (!isValidNumber(time) || Number(time) < 1e15) return '--';
  return dayjs.tz(Number(time) / 1000).format('HH:mm:ss.SSS');
}

/** @description 视口尺寸文本，宽高任一缺失时返回空串 */
function formatViewport(attributes: Record<string, any>): string {
  const width = attributes['browser.viewport.width'];
  const height = attributes['browser.viewport.height'];
  if (!isValidNumber(width) || !isValidNumber(height)) return '';
  return `${Math.round(Number(width))} × ${Math.round(Number(height))}`;
}

/** @description 页面地址去掉协议与域名，保留路径、查询与 hash；用于头部展示与复制 */
function formatViewUrl(attributes: Record<string, any>): string {
  const url = String(attributes['view.url'] ?? '');
  return url.replace(/^https?:\/\/[^/]+/i, '');
}

/** @description 查找从顶层节点到目标 Span 的路径（含目标本身），找不到时返回空数组 */
export function findSpanPath(nodes: IRumTimelineNode[] = [], spanId: string): string[] {
  for (const node of nodes) {
    if (node.span_id === spanId) return [node.span_id];
    const subPath = findSpanPath(node.children, spanId);
    if (subPath.length) return [node.span_id, ...subPath];
  }
  return [];
}

function buildSpanVM(node: IRumTimelineNode, ctx: IRumTimelineBuildCtx, level: number): IRumTimelineSpanVM {
  const origin = ctx.recordMap.get(node.span_id)?.origin_data ?? {};
  const attributes: Record<string, unknown> = origin.attributes ?? {};
  const spanType = String(attributes.span_type ?? '');
  const meta = SPAN_TYPE_META[spanType];
  const config = getTimelineSpanTypeConfig(spanType);
  const statusCode = attributes['http.response.status_code'];
  const expandable = !!node.children?.length;
  /** 原始关联的 trace_id 与检索结果分开：先渲染行，检索到所属应用后才展示入口 */
  const traceId = String(origin.links?.[0]?.trace_id ?? '');
  return {
    spanId: node.span_id,
    spanType,
    level,
    title: origin.span_name || node.span_id,
    /** 开始时间以微秒存储，按毫秒交给 dayjs */
    timeText: isValidNumber(origin.start_time) ? dayjs.tz(Number(origin.start_time) / 1000).format('HH:mm:ss') : '--',
    durationText: isValidNumber(origin.elapsed_time) ? formatUnitValue(Number(origin.elapsed_time), 'us') : '--',
    tag: {
      label: config.tagLabel?.(attributes) || meta?.label || spanType,
      icon: meta?.icon || '',
      bgColor: hexToRgba(meta?.color || FALLBACK_TAG_COLOR, TIMELINE_TAG_BG_ALPHA),
    },
    statusCode:
      config.showStatusCode && isValidNumber(statusCode)
        ? {
            text: String(statusCode),
            ...(TIMELINE_STATUS_CODE_COLOR[Math.floor(Number(statusCode) / 100)] ||
              TIMELINE_STATUS_CODE_FALLBACK_COLOR),
          }
        : undefined,
    traceId,
    trace: ctx.traceInfoMap.get(traceId),
    isCurrent: node.span_id === ctx.currentSpanId,
    expandable,
    expanded: expandable && ctx.expandedNodes.has(node.span_id),
  };
}

/**
 * @description 按固定顺序构造 View 头部的指标列表，口径与列表侧 vital 卡片一致
 *
 * 缺失的指标保留占位，保证不同 View 卡片的指标位置对齐。
 */
function buildVitalMetricsVM(data?: Record<string, any>): IRumTimelineVitalVM[] {
  return TIMELINE_VITAL_ORDER.map(key => {
    const vital = data?.[key];
    const rawValue = vital?.['attributes.vital.value'];
    if (!vital || !isValidNumber(rawValue)) {
      return { key, label: key.toUpperCase(), valueText: '--', color: VITAL_PLACEHOLDER_COLOR };
    }
    const value = Number(rawValue);
    const rating = matchRating(value, vital['display.rating_config'] || []);
    const unit = VITAL_METRIC_META[key]?.unit ?? 'ms';
    /** cls 为 0~1 的无量纲分数，原样展示；其余按 ms 自适应换算 */
    const valueText = unit ? formatUnitValue(value, 'ms') : String(value);
    return {
      key,
      label: key.toUpperCase(),
      valueText,
      color: VITAL_RATING_COLOR[rating] ?? RATING_FALLBACK_META.color,
      hover: vital.hover,
    };
  });
}

/** 按 span_id 去重统计子树中满足条件的节点数；后台可能把同一节点挂到多个父节点下 */
function countSubtree(
  nodes: IRumTimelineNode[],
  recordMap: Map<string, IRumTimelineRecord>,
  predicate: (record?: IRumTimelineRecord) => boolean
): number {
  const visited = new Set<string>();
  const count = (list: IRumTimelineNode[]): number =>
    list.reduce((sum, node) => {
      if (visited.has(node.span_id)) return sum;
      visited.add(node.span_id);
      return sum + (predicate(recordMap.get(node.span_id)) ? 1 : 0) + count(node.children ?? []);
    }, 0);
  return count(nodes);
}
