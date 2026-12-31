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
import type { IRumTraceInfo, RumSortOrder } from '../../typings';
import type { IRumDetailOverview, IRumDetailSection, IRumHoverInfo } from './detail';
import type { RumTimelineTagToneType } from './enum';
import type { IRumWaterfallVM } from './view-model';

/** 时间线的一张卡片：一个 View 及其 Span 列表 */
export interface IRumTimelineCardVM {
  items: IRumTimelineSpanVM[];
  /** 卡片标识，取 View 的 span_id */
  key: string;
  /** 事件列表当前排序的列：由数据层持有，卡片各处渲染与命中定位共用同一排序态 */
  sortField: RumTimelineSortFieldType;
  /** 事件列表当前排序方向，sortField 为空时无意义 */
  sortOrder: RumSortOrder;
  view: IRumTimelineViewVM;
}

/** 事件列表行内的折叠 Tag：同名同类事件合并 或 Action 关联事件收起 */
export interface IRumTimelineFoldTag {
  /** 折叠项数量 */
  count: number;
  /** 折叠项里含错误的数量，大于 0 时额外展示红色错误数徽标 */
  errorCount: number;
  /** 已展开：Tag 切换为收起态（减号） */
  expanded: boolean;
  /** 折叠组归属行的 span_id：展开后兄弟行的镜像 Tag 指向组首行，点击收起整组；组首行自身缺省为本行 */
  groupSpanId?: string;
  /** same：同名同类事件合并；children：Action 关联的子事件收起 */
  kind: 'children' | 'same';
}

/** timeline 接口的节点树，顶层为 View 节点，子节点按开始时间升序 */
export interface IRumTimelineNode {
  children?: IRumTimelineNode[];
  /**
   * 去重前该节点在接口树中是否有子节点：Action 的「单独成行」判定须按接口树口径，
   * 由 `dedupeTreeNodes` 回填；渲染与子事件折叠仍用去重后的 `children`。
   */
  hadChildren?: boolean;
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

/** 脚本列表面板的一项：脚本文件名与耗时文本 */
export interface IRumTimelineScript {
  /** 耗时文本，已按单位格式化 */
  duration: string;
  /** 脚本文件名（取 source_url 的末段） */
  name: string;
}

/** 事件列表里的一行 Span（新版表格：时间 / 事件名称 / 折叠 / 补充信息 / 资源大小 / 耗时） */
export interface IRumTimelineSpanVM {
  /** 名称后的灰色徽章：请求方法、状态码、操作类型、目标元素、异常点击、长任务类型等 */
  chips: { label: string; tone: RumTimelineTagToneType }[];
  /** 嵌套层级：顶层 Span 为 0，子事件逐层 +1，用于渲染缩进引导线 */
  depth: number;
  /** 耗时文本 */
  durationText: string;
  /** 行内错误态：浅红底 + 红色竖线 */
  error: boolean;
  /** 折叠 Tag，无可折叠项时为空数组 */
  folds: IRumTimelineFoldTag[];
  /**
   * 吸顶分组长度：该行作为组首行时，组内包含的连续行数（含自身），用于包住自身与展开的后代行，
   * 使父行在组内吸顶；未分组（无展开的子事件行）时缺省。仅时间轴第一级父行设置。
   */
  groupSize?: number;
  /** 类型图标地址（16px），未登记类型为空串 */
  icon: string;
  /** 当前详情的 Span */
  isCurrent: boolean;
  /** 搜索命中该行（浅橙底高亮） */
  isMatch: boolean;
  /** 资源大小文本，非 Resource 或缺失时为 -- */
  sizeText: string;
  /**
   * 「耗时」列排序键：elapsed_time（微秒），缺失时为 null，仅用于排序、不参与展示。
   */
  sortDuration: null | number;
  /**
   * 「资源大小」列排序键：resource.size（字节），非 Resource 或缺失时为 null，仅用于排序、不参与展示。
   */
  sortSize: null | number;
  /**
   * 「时间」列排序键：start_time（微秒），缺失时为 null，仅用于排序、不参与展示。
   */
  sortStartTime: null | number;
  spanId: string;
  spanType: string;
  /** 补充信息 K-V 段：单段省略 Key，多段完整展示 Key Value；带 panel 的段悬浮展开面板 */
  supplement: IRumTimelineSupplementSegment[];
  /** 开始时间，HH:mm:ss.SSS */
  timeText: string;
  /** 事件名称；click 类型 Action 仅含 span_name，操作元素见 titleTarget */
  title: string;
  /** click 类型 Action 的操作元素名称：紧跟名称后以 <操作元素> 展示，并单独参与省略联动，缺省为空串 */
  titleTarget?: string;
  /** 关联 Trace，仅 links 里有值且检索到对应 Trace 时存在 */
  trace?: IRumTraceInfo;
  /** 原始关联的 trace_id，行进入视口时用于检索所属应用；无关联时为空串 */
  traceId: string;
}

/**
 * 补充信息段悬浮展开的面板数据：
 * selector 为目标元素 Selector 面板；script 为脚本列表面板。
 */
export type IRumTimelineSupplementPanel =
  | { kind: 'script'; scripts: IRumTimelineScript[] }
  | { kind: 'selector'; path: string[]; selector: string };

/** 补充信息列的一段：可选的灰色标签 + 正文，带 panel 时为可悬浮展开的交互段 */
export interface IRumTimelineSupplementSegment {
  /** 段内灰色标签（如「阻塞」「脚本耗时」「位置」），无标签时省略 */
  label?: string;
  /** 交互段悬浮展开的面板，纯文本段缺省 */
  panel?: IRumTimelineSupplementPanel;
  /** 段正文 */
  text: string;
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
  /**
   * 页面是否活跃：来自 key_info.duration.is_active，true 活跃 / false 关闭；
   * 字段缺失或为 null 时表示生命周期未知，不展示状态标签。
   */
  isActive?: boolean;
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

/** 事件列表可排序列的字段：时间 / 资源大小 / 耗时，空串表示不排序（保持接口顺序） */
export type RumTimelineSortFieldType = '' | 'duration' | 'size' | 'time';

/** 会话 / View 状态 */
export type RumTimelineStatusType = 'active' | 'ended' | 'expired';
