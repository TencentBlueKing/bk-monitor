/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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

import type { LlmStatisticCard } from '../../../llm-observation/components/statistic-cards';
import type { LlmTokenMatrixNode } from '../../../llm-observation/utils/token-matrix';
import type { LlmKvPair } from '../../../llm-observation/utils/typings';

export type { LlmTokenMatrixNode } from '../../../llm-observation/utils/token-matrix';

/** 统计卡片，复用公共 LlmStatisticCard */
export type LlmStatCard = LlmStatisticCard;

/**
 * Trace 详情 LLM 观测模块的类型定义。
 * 接口形态对齐 list_llm_flows；视图模型由 utils/transform 从 LlmFlowSpan 树派生。
 */

/** Agent 执行线类型筛选 */
export type LlmExecutionFilter = 'agent' | 'all' | 'error' | 'llm' | 'tool';

/**
 * 顶部 Trace 错误分项注入 LLM 观测的分类定位条件。
 * 命中集合为当前 Trace 内 status.code === 2 且 llm_detail.span_type 属于 spanTypes 的 Span，
 * 按错误类别查找而非关键词匹配，因此与 search 关键词互斥。
 */
export type LlmErrorClassifyFilter = {
  /** 搜索框展示的条件名称，形如「当前 Trace · 模型执行错误」 */
  label: string;
  /** llm_detail.span_type 命中集合 */
  spanTypes: string[];
};

/** list_llm_flows 树节点，字段与 list_llm_spans 的 spans 元素一致，childs 为直接子 Span */
export interface LlmFlowSpan {
  attributes?: Record<string, unknown>;
  childs?: LlmFlowSpan[];
  elapsed_time: number;
  end_time: number;
  input?: Record<string, string> | string;
  input_preview?: LlmMessagePreview;
  output?: Record<string, string> | string;
  output_preview?: LlmMessagePreview;
  parent_span_id?: string;
  resource?: Record<string, unknown>;
  span_id: string;
  span_name: string;
  start_time: number;
  trace_id: string;
  status?: {
    code?: number;
    message?: string;
  };
}

/** list_llm_flows data */
export interface LlmFlowsResponse {
  cache_read_input_tokens?: number;
  cache_write_input_tokens?: number;
  elapsed_time?: number;
  end_time?: number;
  group_field?: string;
  group_id?: string;
  input_tokens?: number;
  output_tokens?: number;
  start_time?: number;
  total_tokens?: number;
  traces: LlmFlowTrace[];
}

/** list_llm_flows traces 元素 */
export interface LlmFlowTrace {
  cache_read_input_tokens?: number;
  cache_write_input_tokens?: number;
  conversation_id?: string;
  elapsed_time?: number;
  end_time?: number;
  /** 会话模式下可能仅有摘要，完整 Span 树需按 trace_id 二次 listFlows */
  flow: LlmFlowSpan[];
  group_field?: string;
  group_id?: string;
  /** Trace 级用户输入 / 最终输出摘要，供 Trace 标题 Popover */
  input?: string;
  input_tokens?: number;
  output?: string;
  output_tokens?: number;
  start_time?: number;
  status?: string;
  /** include_input_output=true 时返回，供顶部 treemap */
  token_matrix?: LlmTokenMatrix;
  total_tokens?: number;
  trace_id: string;
  user_id?: string;
}

/**
 * 执行线一行某一侧的预览片段。
 * text：消息 / 推理；tools：模型交互中的工具批次；kv：工具 Span 参数或返回的顶层字段。
 */
export type LlmIoPiece =
  | {
      pairs: LlmKvPair[];
      type: 'kv';
    }
  | {
      text: string;
      type: 'text';
    }
  | {
      tools: LlmToolPreview[];
      type: 'tools';
    };

/** 输入列、输出列预览。同一侧可并列多段，避免只保留最后一条文本或第一组 KV */
export type LlmIoPreview = {
  input: LlmIoPiece[];
  output: LlmIoPiece[];
};

/** 模型行最近一次交互；工具批次按顺序展示，每项包含名称和有界 JSON 预览。 */
export type LlmMessagePreview =
  | { source: 'assistant' | 'system' | 'user'; value: string }
  | { source: 'tool'; tools: LlmToolPreview[] };

/** 会话 / 单 Trace 概览汇总，供统计卡使用 */
export type LlmOverviewStats = Pick<
  LlmFlowsResponse,
  | 'cache_read_input_tokens'
  | 'cache_write_input_tokens'
  | 'elapsed_time'
  | 'input_tokens'
  | 'output_tokens'
  | 'total_tokens'
>;

/** list_flows traces[].token_matrix，输入 / 输出两棵树，供矩形树布局 */
export interface LlmTokenMatrix {
  estimated_to_reported_ratio: number;
  nodes: LlmTokenMatrixNode[];
}

/**
 * 页面节点类型，由 attributes.gen_ai.operation.name 归类。
 * 未命中 Agent / 模型 / Tool 时不归类，按通用 GenAI Span 展示。
 */
export type LlmSpanKind = 'AGENT' | 'LLM' | 'TOOL';

/** 扁平化后的 Span 行 */
export interface LlmSpanRowView {
  childCount: number;
  depth: number;
  elapsedTime: number;
  /** status.message，status.code === 2 时用于错误 icon tooltip */
  errorMessage: string;
  hasChildren: boolean;
  inputTokens: number;
  io: LlmIoPreview;
  ioLoading?: boolean;
  isError: boolean;
  isLast: boolean;
  /** 自身命中页内搜索关键字，命中行高亮（不过滤） */
  isSearchMatch: boolean;
  kind?: LlmSpanKind;
  /** 关系列竖线层级：根下子节点为 0，嵌套 Agent 展开后的子级递增 */
  lineGuideLevel: number;
  /** 模型、工具或 Agent 名称；缺失时回退到 SpanName。 */
  name: string;
  outputTokens: number;
  spanId: string;
  startTime: number;
  /** 与主名称不同的 SpanName。 */
  subtitle: string;
  traceId: string;
}

export interface LlmToolPreview {
  tool_name: string;
  value: string;
}

/** Trace 分组视图 */
export interface LlmTraceView {
  conversationId: string;
  elapsedTime: number;
  errorCount: number;
  /** 该 Trace 的 flow 已按 trace_id 拉回 */
  flowLoaded: boolean;
  input: string;
  inputTokens: number;
  isCurrent: boolean;
  output: string;
  outputTokens: number;
  spanCount: number;
  startTime: number;
  title: string;
  totalTokens: number;
  traceId: string;
  userId: string;
}
