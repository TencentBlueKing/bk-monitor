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
import type { IRumTraceInfo } from '../../typings';
import type { IRumDetailOverview, IRumDetailSection, IRumHoverInfo } from './detail';
import type { IRumWaterfallVM } from './view-model';

/** 时间轴的展示项：View 卡片或折叠中间 View 时的一张隐藏卡片 */
export type IRumTimelineCardItemVM = { card: IRumTimelineCardVM; kind: 'card' } | { count: number; kind: 'hidden' };

/** 时间线的一张卡片：一个 View 及其 Span 列表 */
export interface IRumTimelineCardVM {
  items: IRumTimelineSpanVM[];
  /** 卡片标识，取 View 的 span_id */
  key: string;
  view: IRumTimelineViewVM;
}

/** timeline 接口的节点树，顶层为 View 节点，子节点按开始时间升序 */
export interface IRumTimelineNode {
  children?: IRumTimelineNode[];
  /** 对应 records[].span_id */
  span_id: string;
}

/** timeline 接口里的节点详情，结构与同一 span_id 的 record_detail 一致，Span 节点通常只带 origin_data */
export interface IRumTimelineRecord {
  origin_data: Record<string, any>;
  overview?: IRumDetailOverview;
  sections?: IRumDetailSection[];
  span_id: string;
}

/** 会话 / View 状态 */
export type RumTimelineStatusType = 'active' | 'ended' | 'expired';

/** timeline 接口返回结构 */
export interface IRumTimelineResponse {
  /** 耗时（毫秒） */
  duration: number;
  /**
   * 结束时间（毫秒）：status 为 active / expired 时返回的是观测截止时间，
   * 仅 status 为 ended 时才是会话/View 的真实结束时间；无数据时为 null
   */
  end_time: null | number;
  records: IRumTimelineRecord[];
  /** 开始时间（毫秒），缺失时为 null */
  start_time: null | number;
  /** 会话/View 状态：active 进行中，expired 观测窗口已截止，ended 已结束 */
  status: RumTimelineStatusType;
  tree: IRumTimelineNode[];
}

/** 链路上下文里的一行 Span */
export interface IRumTimelineSpanVM {
  /** 耗时文本 */
  durationText: string;
  /** 有子节点，可展开 */
  expandable: boolean;
  /** 子节点已展开 */
  expanded: boolean;
  /** 当前详情的 Span */
  isCurrent: boolean;
  /** 嵌套层级，顶层为 0 */
  level: number;
  spanId: string;
  spanType: string;
  /** 行尾 HTTP 状态码标签，仅登记了 showStatusCode 的类型返回 */
  statusCode?: { bgColor: string; color: string; text: string };
  /** 类型标签 */
  tag: { bgColor: string; icon: string; label: string };
  /** 开始时间，HH:mm:ss */
  timeText: string;
  title: string;
  /** 关联 Trace，仅 links 里有值且检索到对应 Trace 时存在 */
  trace?: IRumTraceInfo;
  /** 原始关联的 trace_id，行进入视口时用于检索所属应用；无关联时为空串 */
  traceId: string;
}

/** 链路上下文顶部的 View 头部视图模型 */
export interface IRumTimelineViewVM {
  /** 子节点中的 Action 数 */
  actionCount: number;
  /** 停留时长，缺失时为空串 */
  durationText: string;
  /** 子树中 Error 类型的 Span 数 */
  errorCount: number;
  /** 子树中的全部 Span 数，展示为事件数 Tag */
  eventCount: number;
  /** 当前详情的 Span 就是这个 View */
  isCurrent: boolean;
  /** 加载时长文本（view.loading_time），缺失时为空串 */
  loadingText: string;
  /** 路由类型（loading_type 的枚举别名） */
  loadingType: string;
  /** 加载类型原始值（view.loading_type），用于匹配加载类型图标 */
  loadingTypeValue: string;
  /** 子树中 xhr / fetch 请求数 */
  requestCount: number;
  spanId: string;
  /** 会话或 View 状态，来自 timeline 接口 */
  status: RumTimelineStatusType;
  /** View 开始时间，HH:mm:ss.SSS */
  timeText: string;
  title: string;
  /** 页面完整地址，复制时使用 */
  url: string;
  /** 页面地址（去掉协议与域名），用于展示 */
  urlText: string;
  /** 视口尺寸文本，如 1440 × 900 */
  viewportText: string;
  /** Web Vitals 指标列表 */
  vitalMetrics: IRumTimelineVitalVM[];
  /** 页面加载时序瀑布图，View 区块缺 waterfall 数据时为空 */
  waterfall?: IRumWaterfallVM;
}

/** View 头部的一个 Web Vitals 指标 */
export interface IRumTimelineVitalVM {
  /** 按评级着色 */
  color: string;
  /** hover 展示的指标说明 */
  hover?: IRumHoverInfo;
  /** 指标标识，如 lcp / cls */
  key: string;
  /** 指标名，如 LCP */
  label: string;
  /** 指标值文本，缺失时为 -- */
  valueText: string;
}
