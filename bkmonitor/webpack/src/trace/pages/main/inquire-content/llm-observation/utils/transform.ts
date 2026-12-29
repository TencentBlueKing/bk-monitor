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

import { formatDuration } from '../../../../../components/trace-view/utils/date';
import { formatCompactToken, getByPath, pickNumber, stringifyContent } from '../../../llm-observation/utils/helpers';

// 兼容既有调用方，继续从本模块导出
export { formatCompactToken } from '../../../llm-observation/utils/helpers';

import type { LlmTrendTimeRange } from './trend-buckets';
import type {
  LlmExecutionFilter,
  LlmFlowSpan,
  LlmFlowTrace,
  LlmIoPiece,
  LlmIoPreview,
  LlmMessagePreview,
  LlmOverviewStats,
  LlmSpanKind,
  LlmSpanRowView,
  LlmStatCard,
  LlmTraceView,
} from './typings';

/**
 * list_llm_flows 响应 → 页面视图模型：Span 归类、统计、筛选扁平化与 I/O 预览。
 * 输入输出直接使用后端生成的 KV / 文本预览。
 */

/** OTLP StatusCode: 0 UNSET, 1 OK, 2 ERROR */
const STATUS_ERROR_CODE = 2;

/** Span 类型徽章对应的 icon-monitor 后缀（与 FILTER_TABS 一致） */
export const LLM_KIND_CLASS: Record<LlmSpanKind, string> = {
  AGENT: 'Agent',
  LLM: 'LLM',
  TOOL: 'Tool',
};

/**
 * list_llm_flows / list_llm_spans 文档约定的页面节点类型。
 * 额外收录后端 adapter 已登记的同族 operation，避免产品差异操作掉出三类。
 */
const SPAN_KIND_BY_OPERATION: Record<string, LlmSpanKind> = {
  invoke_agent: 'AGENT',
  invoke_workflow: 'AGENT',
  create_agent: 'AGENT',
  plan: 'AGENT',
  chat: 'LLM',
  text_completion: 'LLM',
  generate_content: 'LLM',
  fetch_response: 'LLM',
  embeddings: 'LLM',
  execute_tool: 'TOOL',
};

/** gen_ai.usage 在不同 SDK / 版本下字段名可能不同，按优先级累加 */
const INPUT_TOKEN_KEYS = ['gen_ai.usage.input_tokens', 'gen_ai.usage.prompt_tokens'];
const OUTPUT_TOKEN_KEYS = ['gen_ai.usage.output_tokens', 'gen_ai.usage.completion_tokens'];
const CACHE_READ_TOKEN_KEYS = ['gen_ai.usage.cache_read.input_tokens'];
const CACHE_WRITE_TOKEN_KEYS = ['gen_ai.usage.cache_write.input_tokens', 'gen_ai.usage.cache_creation.input_tokens'];

/** flattenVisibleSpanRows 内部使用的 Span 树节点 */
type SpanTreeNode = {
  children: SpanTreeNode[];
  descendantCount: number;
  span: LlmFlowSpan;
};

/** 完整响应仅保留行内预览，原始输入输出由 Span 详情按需查询。 */
export function buildIoPreviews(traces: LlmFlowTrace[]): Map<string, LlmIoPreview> {
  const result = new Map<string, LlmIoPreview>();
  for (const trace of traces) {
    for (const span of collectSpanList(trace.flow)) {
      result.set(`${trace.trace_id}:${span.span_id}`, pickIoPreview(span));
    }
  }
  return result;
}

/** 统计卡：耗时 / Token / 缓存优先用概览汇总，模型与工具次数只统计已拉取 flow */
export function buildStatCards(
  traces: LlmFlowTrace[],
  t: (key: string) => string,
  overview?: LlmOverviewStats | null
): LlmStatCard[] {
  const spans = traces.flatMap(item => collectSpanList(item.flow));
  let inputTokens = 0;
  let outputTokens = 0;
  let cacheRead = 0;
  let cacheWrite = 0;
  let modelCount = 0;
  let toolCount = 0;
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = 0;

  for (const span of spans) {
    const usage = pickSpanTokenUsage(span);
    inputTokens += usage.input;
    outputTokens += usage.output;
    cacheRead += usage.cacheRead;
    cacheWrite += usage.cacheWrite;
    const kind = resolveSpanKind(span);
    if (kind === 'LLM') modelCount += 1;
    if (kind === 'TOOL') toolCount += 1;
    if (span.start_time < minStart) minStart = span.start_time;
    if (span.end_time > maxEnd) maxEnd = span.end_time;
  }

  if (overview) {
    if (overview.input_tokens != null) inputTokens = overview.input_tokens;
    if (overview.output_tokens != null) outputTokens = overview.output_tokens;
    if (overview.cache_read_input_tokens != null) cacheRead = overview.cache_read_input_tokens;
    if (overview.cache_write_input_tokens != null) cacheWrite = overview.cache_write_input_tokens;
  }

  const duration =
    overview?.elapsed_time != null
      ? Math.max(0, overview.elapsed_time)
      : Number.isFinite(minStart)
        ? Math.max(0, maxEnd - minStart)
        : 0;
  const totalTokens = overview?.total_tokens != null ? overview.total_tokens : inputTokens + outputTokens;
  const durationParts = splitDuration(duration);

  return [
    { key: 'duration', label: t('总耗时'), value: durationParts.value, unit: durationParts.unit },
    { key: 'model', label: t('模型调用'), value: formatCompactToken(modelCount) },
    { key: 'input', label: t('输入 Tokens'), value: formatCompactToken(inputTokens) },
    { key: 'output', label: t('输出 Tokens'), value: formatCompactToken(outputTokens) },
    { key: 'total', label: t('总 Tokens'), value: formatCompactToken(totalTokens) },
    { key: 'cacheRead', label: t('缓存读数'), value: formatCompactToken(cacheRead) },
    { key: 'cacheWrite', label: t('缓存写入'), value: formatCompactToken(cacheWrite) },
    { key: 'tool', label: t('工具调用'), value: formatCompactToken(toolCount) },
  ];
}

/** 单条 Trace 卡片数据：优先接口汇总字段，flow 未加载时用已加载 Span 累加 */
export function buildTraceView(
  trace: LlmFlowTrace,
  currentTraceId: string,
  flowLoaded = Boolean(trace.flow?.length)
): LlmTraceView {
  const spans = collectSpanList(trace.flow);
  let inputTokens = 0;
  let outputTokens = 0;
  let errorCount = 0;
  let minStart = Number.POSITIVE_INFINITY;
  let maxEnd = 0;

  for (const span of spans) {
    const usage = pickSpanTokenUsage(span);
    inputTokens += usage.input;
    outputTokens += usage.output;
    if (isErrorSpan(span)) errorCount += 1;
    if (span.start_time < minStart) minStart = span.start_time;
    if (span.end_time > maxEnd) maxEnd = span.end_time;
  }

  const nextInputTokens = trace.input_tokens != null ? trace.input_tokens : inputTokens;
  const nextOutputTokens = trace.output_tokens != null ? trace.output_tokens : outputTokens;

  return {
    traceId: trace.trace_id,
    isCurrent: trace.trace_id === currentTraceId,
    startTime: trace.start_time != null ? trace.start_time : Number.isFinite(minStart) ? minStart : 0,
    title: String(trace.input || '').trim() || pickTraceTitle(trace.flow),
    input: String(trace.input || '').trim(),
    output: String(trace.output || '').trim(),
    userId: String(trace.user_id || '').trim(),
    conversationId: String(trace.conversation_id || '').trim() || extractConversationId(trace.flow),
    spanCount: spans.length,
    errorCount,
    elapsedTime:
      trace.elapsed_time != null
        ? Math.max(0, trace.elapsed_time)
        : Number.isFinite(minStart)
          ? Math.max(0, maxEnd - minStart)
          : 0,
    inputTokens: nextInputTokens,
    outputTokens: nextOutputTokens,
    totalTokens: trace.total_tokens != null ? trace.total_tokens : nextInputTokens + nextOutputTokens,
    flowLoaded,
  };
}

/** 将 API 返回的 childs 树展平为 Span 列表（深度优先） */
export function collectSpanList(nodes: LlmFlowSpan[]): LlmFlowSpan[] {
  return [...walkSpans(nodes)];
}

/** 工具栏各筛选 Tab 上的数量角标（仅统计已加载 flow 的 Span） */
export function countSpanKinds(traces: LlmFlowTrace[]): Record<LlmExecutionFilter, number> {
  const spans = traces.flatMap(item => collectSpanList(item.flow));
  return {
    all: spans.length,
    agent: spans.filter(item => resolveSpanKind(item) === 'AGENT').length,
    llm: spans.filter(item => resolveSpanKind(item) === 'LLM').length,
    tool: spans.filter(item => resolveSpanKind(item) === 'TOOL').length,
    error: spans.filter(item => isErrorSpan(item)).length,
  };
}

/** 深度优先扫描 Span 树，取首个非空 gen_ai.conversation.id */
export function extractConversationId(spans: LlmFlowSpan[]): string {
  for (const span of walkSpans(spans)) {
    const value = getByPath(span.attributes || {}, 'gen_ai.conversation.id');
    if (value != null && String(value).trim()) return String(value);
  }
  return '';
}

/** 按展开态、类型筛选和框选时间范围展开为表格行，保留匹配节点的祖先以维持层级；关键字仅标记命中行，不过滤 */
export function flattenVisibleSpanRows(
  flow: LlmFlowSpan[],
  options: {
    expandedSpanIds: Set<string>;
    filter: LlmExecutionFilter;
    keyword: string;
    /** 趋势图框选时间范围（微秒），null / 缺省表示不做时间过滤 */
    timeRange?: LlmTrendTimeRange | null;
  }
): LlmSpanRowView[] {
  const trees = toTree(flow);
  const keyword = options.keyword.trim().toLowerCase();
  const timeRange = options.timeRange || null;
  const rows: LlmSpanRowView[] = [];

  // 递归展开：ancestorsExpanded 为 false 时仅下探子节点、不产生行，用于被筛掉的父节点仍保留匹配后代
  const walk = (nodes: SpanTreeNode[], depth: number, ancestorsExpanded: boolean, lineGuideLevel: number) => {
    // 过滤出自身或后代命中的节点；过滤后重新判定 isLast，保证关系竖线收尾正确
    const visibleNodes = nodes.filter(node => nodeMatchesOrHasMatch(node, options.filter, timeRange));
    visibleNodes.forEach((node, index) => {
      const isLast = index === visibleNodes.length - 1;
      // 祖先链均展开时才输出当前行，否则仅作为占位向下寻找匹配后代
      if (ancestorsExpanded) {
        rows.push(toSpanRowView(node, depth, isLast, lineGuideLevel, keyword));
      }
      const expanded = options.expandedSpanIds.has(node.span.span_id);
      if (node.children.length) {
        // 非根 Agent 节点额外缩进一级关系竖线，与子级层级对齐
        const kind = resolveSpanKind(node.span);
        const childLineGuideLevel = depth > 0 && kind === 'AGENT' ? lineGuideLevel + 1 : lineGuideLevel;
        // 子级展开态 = 祖先链已展开且当前节点自展开
        walk(node.children, depth + 1, ancestorsExpanded && expanded, childLineGuideLevel);
      }
    });
  };

  // 根层级恒为展开，深度 / 缩进均从 0 起步
  walk(trees, 0, true, 0);
  return rows;
}

/** 收集整棵 Span 树中命中关键字的 spanId，按深度优先顺序，作为左右切换的命中序列（不受展开态限制） */
export function collectSearchMatchSpanIds(flow: LlmFlowSpan[], keyword: string): string[] {
  const trimmed = keyword.trim().toLowerCase();
  if (!trimmed) return [];
  return collectSpanList(flow)
    .filter(span => matchSpanKeyword(span, trimmed))
    .map(span => span.span_id);
}

/**
 * 收集模型执行错误的 spanId：status.code === 2 且 gen_ai 归类命中指定 span_type 集合。
 * 与顶部错误分项的条件一致，保留正常调用不参与命中。
 */
export function collectErrorClassifyMatchSpanIds(flow: LlmFlowSpan[], spanTypes: string[]): string[] {
  if (!spanTypes.length) return [];
  return collectSpanList(flow)
    .filter(span => isErrorSpan(span) && spanTypes.includes(resolveSpanKind(span) || ''))
    .map(span => span.span_id);
}

/** 从 Span attributes 读取 usage，总 Tokens 与统计卡一致：输入 + 输出 */
export function pickSpanTokenUsage(span: LlmFlowSpan): {
  cacheRead: number;
  cacheWrite: number;
  input: number;
  output: number;
  total: number;
} {
  const attrs = span.attributes || {};
  const input = pickNumber(attrs, INPUT_TOKEN_KEYS);
  const output = pickNumber(attrs, OUTPUT_TOKEN_KEYS);
  return {
    input,
    output,
    cacheRead: pickNumber(attrs, CACHE_READ_TOKEN_KEYS),
    cacheWrite: pickNumber(attrs, CACHE_WRITE_TOKEN_KEYS),
    total: input + output,
  };
}

/** OTLP status.code === 2 视为 Span 失败 */
export function isErrorSpan(span: LlmFlowSpan): boolean {
  return Number(span.status?.code) === STATUS_ERROR_CODE;
}

/** 优先用 traces.conversation_id，没有再从已加载 Span 回退 */
export function pickConversationId(traces: LlmFlowTrace[]): string {
  for (const trace of traces) {
    const value = String(trace.conversation_id || '').trim();
    if (value) return value;
  }
  return extractConversationId(traces.flatMap(item => item.flow || []));
}

/** 节点类型由 gen_ai.operation.name 决定，与树中位置无关；未登记操作返回 undefined */
export function resolveSpanKind(span: LlmFlowSpan): LlmSpanKind | undefined {
  const operation = String(getByPath(span.attributes || {}, 'gen_ai.operation.name') || '')
    .trim()
    .toLowerCase();
  return SPAN_KIND_BY_OPERATION[operation];
}

/** 统计卡耗时：数字与单位拆开，对齐设计稿 1.82 + s */
export function splitDuration(microseconds: number): { unit: string; value: string } {
  const text = formatDuration(Math.max(0, microseconds));
  const matched = text.match(/^([\d.]+)(.*)$/);
  if (!matched) return { value: text || '0', unit: '' };
  return { value: matched[1], unit: matched[2] };
}

/** 后端预览转换：tool 消息取工具列表，其余消息按原始值（字符串 / KV）展开 */
function messageToPieces(preview: LlmMessagePreview): LlmIoPiece[] {
  if (preview.source !== 'tool') return valueToPieces(preview.value);
  return [{ type: 'tools', tools: preview.tools }];
}

/** 节点自身或任一后代命中类型筛选/时间范围时保留，以便祖先链仍可见；关键字不再参与过滤 */
function nodeMatchesOrHasMatch(
  node: SpanTreeNode,
  filter: LlmExecutionFilter,
  timeRange: LlmTrendTimeRange | null
): boolean {
  if (spanMatches(node.span, filter, timeRange)) return true;
  return node.children.some(child => nodeMatchesOrHasMatch(child, filter, timeRange));
}

/**
 * 后端已完成语义选择和截断；前端只映射到既有 KV / 文本展示。
 * 以 Span 对象为键缓存预览，保证重复 flatten 时行内 io 引用稳定，便于上游复用行对象。
 */
const ioPreviewCache = new WeakMap<LlmFlowSpan, LlmIoPreview>();

/** 取单个 Span 的输入输出预览，命中缓存则直接复用，保证行内引用稳定 */
function pickIoPreview(span: LlmFlowSpan): LlmIoPreview {
  const cached = ioPreviewCache.get(span);
  if (cached) return cached;
  const preview =
    resolveSpanKind(span) === 'LLM'
      ? {
          input: span.input_preview ? messageToPieces(span.input_preview) : valueToPieces(span.input),
          output: span.output_preview ? messageToPieces(span.output_preview) : valueToPieces(span.output),
        }
      : { input: valueToPieces(span.input), output: valueToPieces(span.output) };
  ioPreviewCache.set(span, preview);
  return preview;
}

/** 主名称优先展示模型、工具或 Agent 名称，缺失时回退到 SpanName。 */
export function pickSpanName(span: LlmFlowSpan, kind = resolveSpanKind(span)): string {
  const attrs = span.attributes || {};
  if (kind === 'LLM') {
    return String(
      getByPath(attrs, 'gen_ai.response.model') || getByPath(attrs, 'gen_ai.request.model') || span.span_name || ''
    ).trim();
  }
  if (kind === 'TOOL') {
    return String(getByPath(attrs, 'gen_ai.tool.name') || span.span_name || '').trim();
  }
  if (kind === 'AGENT') {
    return String(getByPath(attrs, 'gen_ai.agent.name') || span.span_name || '').trim();
  }
  return span.span_name || '';
}

/** SpanName 作为次要信息；与主名称相同时不重复展示。 */
function pickSpanSubtitle(span: LlmFlowSpan, kind = resolveSpanKind(span)): string {
  const spanName = (span.span_name || '').trim();
  return spanName === pickSpanName(span, kind) ? '' : spanName;
}

/** 无摘要时使用 Span 名称，不在前端再次解析消息。 */
function pickTraceTitle(flow: LlmFlowSpan[]): string {
  return flow[0]?.span_name || '';
}

/** 类型 / 时间范围匹配；无命中条件时恒为 true */
export function spanMatches(span: LlmFlowSpan, filter: LlmExecutionFilter, timeRange: LlmTrendTimeRange | null): boolean {
  const kind = resolveSpanKind(span);
  if (filter === 'error' && !isErrorSpan(span)) return false;
  if (filter === 'agent' && kind !== 'AGENT') return false;
  if (filter === 'llm' && kind !== 'LLM') return false;
  if (filter === 'tool' && kind !== 'TOOL') return false;
  if (timeRange && (span.start_time < timeRange[0] || span.start_time > timeRange[1])) return false;
  return true;
}

/** Span 名称 / 模型 / 工具 / 属性等可见文本是否包含关键字（关键字已 trim + 小写） */
function matchSpanKeyword(span: LlmFlowSpan, keyword: string): boolean {
  if (!keyword) return false;
  const haystack = [
    span.span_id,
    span.span_name,
    pickSpanName(span),
    pickSpanSubtitle(span),
    stringifyContent(span.attributes),
  ]
    .join(' ')
    .toLowerCase();
  return haystack.includes(keyword);
}

/** LlmFlowSpan → 表格行视图；lineGuideLevel 供 span-row 绘制关系竖线，keyword 用于标记命中行 */
function toSpanRowView(
  node: SpanTreeNode,
  depth: number,
  isLast: boolean,
  lineGuideLevel: number,
  keyword: string
): LlmSpanRowView {
  const span = node.span;
  const kind = resolveSpanKind(span);
  const usage = pickSpanTokenUsage(span);
  return {
    spanId: span.span_id,
    traceId: span.trace_id,
    kind,
    name: pickSpanName(span, kind),
    subtitle: pickSpanSubtitle(span, kind),
    childCount: node.descendantCount,
    startTime: span.start_time,
    elapsedTime: span.elapsed_time,
    inputTokens: usage.input,
    outputTokens: usage.output,
    isError: isErrorSpan(span),
    isSearchMatch: matchSpanKeyword(span, keyword),
    errorMessage: String(span.status?.message || '').trim(),
    depth,
    hasChildren: node.children.length > 0,
    isLast,
    lineGuideLevel,
    io: pickIoPreview(span),
  };
}

/** 将 childs 树递归包装为带后代计数的内部树节点，供展开 / 缩进计算使用 */
function toTree(nodes: LlmFlowSpan[]): SpanTreeNode[] {
  return (nodes || []).map(span => {
    const children = toTree(span.childs || []);
    return { span, children, descendantCount: children.reduce((total, child) => total + 1 + child.descendantCount, 0) };
  });
}

/** 原始 value 转为展示片段：字符串按文本、对象按 KV 列表，空值不产出片段 */
function valueToPieces(value: LlmFlowSpan['input']): LlmIoPiece[] {
  if (typeof value === 'string') return value ? [{ type: 'text', text: value }] : [];
  if (!value) return [];
  const pairs = Object.entries(value).map(([key, text]) => ({ key, value: text }));
  return pairs.length ? [{ type: 'kv', pairs }] : [];
}

/** API 字段名为 childs（非 children） */
function* walkSpans(nodes: LlmFlowSpan[]): Generator<LlmFlowSpan> {
  for (const node of nodes || []) {
    yield node;
    if (node.childs?.length) yield* walkSpans(node.childs);
  }
}
