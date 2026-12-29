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

import { type MaybeRef, computed, nextTick, onScopeDispose, shallowRef, watch } from 'vue';

import { get } from '@vueuse/core';
import { CancelToken } from 'monitor-api/cancel';
import { listFlows } from 'monitor-api/modules/llm_web';
import { isAidevEmbed } from 'monitor-common/utils/global-feature-map';
import { useI18n } from 'vue-i18n';

import { mergeTokenMatrixNodes } from '../../../llm-observation/utils/token-matrix';
import { collectAncestorSpanIds } from '../utils/duration-stats';
import {
  buildIoPreviews,
  buildStatCards,
  buildTraceView,
  collectErrorClassifyMatchSpanIds,
  collectSearchMatchSpanIds,
  collectSpanList,
  countSpanKinds,
  flattenVisibleSpanRows,
  pickConversationId,
  pickSpanName,
  resolveSpanKind,
  spanMatches,
} from '../utils/transform';

import type { LlmTrendTimeRange } from '../utils/trend-buckets';
import type {
  LlmErrorClassifyFilter,
  LlmExecutionFilter,
  LlmFlowSpan,
  LlmFlowsResponse,
  LlmFlowTrace,
  LlmIoPreview,
  LlmOverviewStats,
  LlmSpanRowView,
  LlmTokenMatrixNode,
  LlmTraceView,
} from '../utils/typings';

/** 供 TraceLlmObservation 解构的 hook 返回值类型 */
export type UseLlmObservationReturn = ReturnType<typeof useLlmObservation>;

/** 面板渲染用的 Trace 块：在 LlmTraceView 上附加懒加载状态与当前可见 Span 行 */
type TraceBlockView = LlmTraceView & {
  flow: LlmFlowSpan[];
  flowLoading: boolean;
  rows: LlmSpanRowView[];
};

/** 与 Trace 详情传入的 app / biz / trace 上下文绑定 */
type UseLlmObservationOptions = {
  appName: MaybeRef<string>;
  bizId: MaybeRef<number>;
  traceId: MaybeRef<string>;
};

/** 按会话维度聚合 Trace 列表（同 gen_ai.conversation.id） */
const LLM_CONVERSATION_GROUP_FIELD = 'attributes.gen_ai.conversation.id';
/** 按单条 Trace 拉取完整 Span 树 */
const LLM_TRACE_GROUP_FIELD = 'trace_id';
/** 会话概览 Trace 不超过该数量时，按文档异步预加载各条 flow */
const SESSION_FLOW_PRELOAD_LIMIT = 5;
/** 「查看同会话的完整时间线」勾选偏好缓存键（全站共用） */
const SESSION_TIMELINE_STORAGE_KEY = 'TRACE_DETAIL_LLM_SESSION_TIMELINE';

/** 读取同会话勾选偏好：AIDev 打开时默认勾选（覆盖历史偏好），否则沿用缓存，缺省不勾选 */
const readShowSessionPreference = (): boolean => {
  if (isAidevEmbed()) return true;
  try {
    return window.localStorage.getItem(SESSION_TIMELINE_STORAGE_KEY) === 'true';
  } catch {
    return false;
  }
};

/** 记住用户手动切换的同会话勾选偏好 */
const writeShowSessionPreference = (value: boolean) => {
  try {
    window.localStorage.setItem(SESSION_TIMELINE_STORAGE_KEY, String(value));
  } catch {
    // 浏览器禁用存储时仍允许切换同会话时间线。
  }
};

/** 行对象复用时的元信息比较字段；io / ioLoading 单独处理 */
const SPAN_ROW_META_KEYS: (keyof LlmSpanRowView)[] = [
  'childCount',
  'depth',
  'elapsedTime',
  'errorMessage',
  'hasChildren',
  'inputTokens',
  'isError',
  'isLast',
  'isSearchMatch',
  'kind',
  'lineGuideLevel',
  'name',
  'outputTokens',
  'spanId',
  'startTime',
  'subtitle',
  'traceId',
];

/** 除 io / ioLoading 外元信息一致时，可复用上一轮的 Span 行对象 */
const isSameSpanRowMeta = (left: LlmSpanRowView, right: LlmSpanRowView): boolean =>
  SPAN_ROW_META_KEYS.every(key => left[key] === right[key]);

/**
 * Trace 详情 LLM 观测的数据与交互状态。
 * - 默认按 trace_id 拉 overview + flow；开启「同会话」后按 conversation.id 拉多 Trace，flow 懒加载。
 * - Trace 块为手风琴，Span 输入输出异步补齐，完整内容在 Span 详情查看。
 */
export function useLlmObservation(options: UseLlmObservationOptions) {
  const { t } = useI18n();
  const loading = shallowRef(false);
  const pendingIoCount = shallowRef(0);
  const ioLoading = computed(() => pendingIoCount.value > 0);
  const traces = shallowRef<LlmFlowTrace[]>([]);
  const hasTraces = computed(() => traces.value.length > 0);
  const overviewStats = shallowRef<LlmOverviewStats | null>(null);
  const conversationId = shallowRef('');
  const showSession = shallowRef(readShowSessionPreference());
  const filter = shallowRef<LlmExecutionFilter>('all');
  const keyword = shallowRef('');
  /** 顶部错误分项注入的分类定位条件；非 null 时按错误类别而非关键词定位 */
  const errorClassifyFilter = shallowRef<LlmErrorClassifyFilter | null>(null);
  /** 趋势图框选后同步到 Span 列表的时间范围（微秒），null 表示未框选 */
  const trendRange = shallowRef<LlmTrendTimeRange | null>(null);
  const expandedTraceIds = shallowRef<Set<string>>(new Set());
  const expandedSpanIds = shallowRef<Set<string>>(new Set());
  const ioPreviews = shallowRef<Map<string, LlmIoPreview>>(new Map());
  const traceIoPreviews = shallowRef<Map<string, { input: string; output: string }>>(new Map());
  const spanIoLoadedTraceIds = new Set<string>();
  const ioLoadingTraceIds = shallowRef<Set<string>>(new Set());
  const flowLoadedTraceIds = shallowRef<Set<string>>(new Set());
  const loadingTraceIds = shallowRef<Set<string>>(new Set());
  const highlightedSpanId = shallowRef('');
  /** 页内搜索当前命中下标，从 0 起；左右切换 / Enter 驱动 */
  const searchActiveIndex = shallowRef(0);
  /** 当前命中锚点 spanId：命中序列因懒加载 / 更靠前 Trace 插入而位移时，据此把下标跟到同一 span */
  const searchActiveSpanId = shallowRef('');
  /** 已点开过的 Trace，矩阵按这些 id 动态累加，收起不扣减 */
  const matrixTraceIds = shallowRef<Set<string>>(new Set());
  let highlightTimer = 0;
  let cancelFetch = () => {};
  let cancelIoFetch = () => {};
  const cancelDetailFetches = new Map<string, () => void>();
  /** 递增以丢弃过期的 overview / 懒加载响应 */
  let overviewRequestId = 0;
  let appliedOverviewRequestId = 0;
  /** 缓存 buildTraceView 结果：flow 实例与 flowLoaded 未变时直接复用，避免展开/收起时全树重算 */
  const traceViewCache = new WeakMap<LlmFlowTrace, { flowLoaded: boolean; view: LlmTraceView }>();
  /** 缓存已构建的 Span 行对象：key 为 traceId:spanId，元信息与 io 引用均未变时复用，稳定 props 引用以跳过重渲染 */
  const spanRowCache = new Map<string, LlmSpanRowView>();

  const resolveTraceView = (item: LlmFlowTrace): LlmTraceView => {
    const flowLoaded = flowLoadedTraceIds.value.has(item.trace_id);
    const cached = traceViewCache.get(item);
    if (cached?.flowLoaded === flowLoaded && cached.view.traceId === item.trace_id) {
      return cached.view;
    }
    const view = buildTraceView(item, get(options.traceId), flowLoaded);
    traceViewCache.set(item, { flowLoaded, view });
    return view;
  };

  const stats = computed(() => buildStatCards(traces.value, t, overviewStats.value));
  const kindCounts = computed(() => countSpanKinds(traces.value));
  const tokenMatrixNodes = computed(() =>
    mergeTokenMatrixNodes(
      traces.value.reduce<LlmTokenMatrixNode[][]>((groups, item) => {
        if (matrixTraceIds.value.has(item.trace_id) && item.token_matrix?.nodes?.length) {
          groups.push(item.token_matrix.nodes);
        }
        return groups;
      }, [])
    )
  );
  /** 已纳入矩阵的 Trace 的 Span 树累加合并；flow 懒加载到达后自动并入，趋势图与矩阵同步逐渐合并视图 */
  const trendFlow = computed<LlmFlowSpan[]>(() =>
    traces.value.reduce<LlmFlowSpan[]>((acc, item) => {
      if (matrixTraceIds.value.has(item.trace_id) && item.flow?.length) acc.push(...item.flow);
      return acc;
    }, [])
  );
  /** 已纳入趋势图的 Trace 中仍有 flow 懒加载中，用于抑制空态闪烁 */
  const trendLoading = computed(() =>
    traces.value.some(item => matrixTraceIds.value.has(item.trace_id) && loadingTraceIds.value.has(item.trace_id))
  );
  /** 仅对已展开的 Trace 计算 flatten 行；筛选/关键字变化时复算 rows，不重复请求接口 */
  const structureBlocks = computed<TraceBlockView[]>(() =>
    traces.value.map(item => {
      const view = resolveTraceView(item);
      const expanded = expandedTraceIds.value.has(item.trace_id);
      return {
        ...view,
        flow: item.flow || [],
        flowLoading: loadingTraceIds.value.has(item.trace_id),
        rows: expanded
          ? flattenVisibleSpanRows(item.flow, {
              expandedSpanIds: expandedSpanIds.value,
              filter: filter.value,
              keyword: keyword.value,
              // 趋势图只展示展开中的 Trace，其框选范围同步过滤该 Trace 的 Span 行
              timeRange: trendRange.value,
            })
          : [],
      };
    })
  );
  const traceBlocks = computed<TraceBlockView[]>(() =>
    structureBlocks.value.map(block => {
      const traceIo = traceIoPreviews.value.get(block.traceId);
      const ioLoading = ioLoadingTraceIds.value.has(block.traceId);
      return {
        ...block,
        ...traceIo,
        title: traceIo?.input || block.title,
        rows: block.rows.map(row => {
          const key = `${block.traceId}:${row.spanId}`;
          const io = ioPreviews.value.get(key) || row.io;
          const cached = spanRowCache.get(key);
          if (cached?.io === io && cached.ioLoading === ioLoading && isSameSpanRowMeta(cached, row)) {
            return cached;
          }
          const next = { ...row, io, ioLoading };
          spanRowCache.set(key, next);
          return next;
        }),
      };
    })
  );

  /** 会话时间线按 start_time 正序；单 Trace 模式仍把当前 Trace 置顶 */
  const sortTraces = (nextTraces: LlmFlowTrace[], currentTraceId: string, useSession: boolean) =>
    [...nextTraces].sort((left, right) => {
      if (useSession) {
        return (left.start_time || 0) - (right.start_time || 0);
      }
      if (left.trace_id === currentTraceId) return -1;
      if (right.trace_id === currentTraceId) return 1;
      return 0;
    });

  const cancelAllDetailFetches = () => {
    for (const cancel of cancelDetailFetches.values()) cancel();
    cancelDetailFetches.clear();
    loadingTraceIds.value = new Set();
  };

  const markTraceLoading = (traceId: string, nextLoading: boolean) => {
    const next = new Set(loadingTraceIds.value);
    if (nextLoading) next.add(traceId);
    else next.delete(traceId);
    loadingTraceIds.value = next;
  };

  const includeMatrixTrace = (traceId: string) => {
    if (!traceId || matrixTraceIds.value.has(traceId)) return;
    matrixTraceIds.value = new Set([...matrixTraceIds.value, traceId]);
  };

  /** 会话模式刷新列表时保留已懒加载过的 flow，避免重复请求 */
  const mergeSessionTraces = (nextTraces: LlmFlowTrace[], prevTraces: LlmFlowTrace[], loadedIds: Set<string>) => {
    const prevMap = new Map(prevTraces.map(item => [item.trace_id, item]));
    return nextTraces.map(item => {
      const prev = prevMap.get(item.trace_id);
      const tokenMatrix = item.token_matrix || prev?.token_matrix;
      if (item.flow?.length) return { ...item, token_matrix: tokenMatrix };
      if (prev && loadedIds.has(item.trace_id)) {
        return { ...item, flow: prev.flow || [], token_matrix: tokenMatrix };
      }
      return { ...item, flow: item.flow || [], token_matrix: tokenMatrix };
    });
  };

  const applyOverviewResponse = (data: LlmFlowsResponse, traceId: string, useSession: boolean, requestId: number) => {
    appliedOverviewRequestId = requestId;
    const nextTraces = sortTraces(data?.traces || [], traceId, useSession);
    const prevMap = new Map(traces.value.map(item => [item.trace_id, item]));
    const merged = useSession
      ? mergeSessionTraces(nextTraces, traces.value, flowLoadedTraceIds.value)
      : nextTraces.map(item => ({
          ...item,
          flow: item.flow || [],
          token_matrix: item.token_matrix || prevMap.get(item.trace_id)?.token_matrix,
        }));
    traces.value = merged;
    overviewStats.value = data
      ? {
          cache_read_input_tokens: data.cache_read_input_tokens,
          cache_write_input_tokens: data.cache_write_input_tokens,
          elapsed_time: data.elapsed_time,
          input_tokens: data.input_tokens,
          output_tokens: data.output_tokens,
          total_tokens: data.total_tokens,
        }
      : null;
    if (!conversationId.value) {
      conversationId.value = pickConversationId(merged);
    }

    const loaded = new Set<string>();
    if (useSession) {
      for (const item of merged) {
        if (item.flow?.length || flowLoadedTraceIds.value.has(item.trace_id)) {
          loaded.add(item.trace_id);
        }
      }
    } else {
      for (const item of merged) loaded.add(item.trace_id);
    }
    flowLoadedTraceIds.value = loaded;
    syncExpandedState(merged, traceId);

    if (useSession) {
      loadMissingSessionFlows(merged, traceId);
    }
  };

  const applyTokenMatrices = (data: LlmFlowsResponse) => {
    const incoming = data?.traces || [];
    if (!incoming.length) return;
    let changed = false;
    const next = traces.value.map(item => {
      const detail = incoming.find(trace => trace.trace_id === item.trace_id);
      if (!detail?.token_matrix) return item;
      changed = true;
      return { ...item, token_matrix: detail.token_matrix };
    });
    if (changed) traces.value = next;
  };

  const applyIoPreviews = (data: LlmFlowsResponse) => {
    applyTokenMatrices(data);
    const nextIo = new Map(ioPreviews.value);
    for (const [key, value] of buildIoPreviews(data?.traces || [])) nextIo.set(key, value);
    ioPreviews.value = nextIo;
    const nextTraceIo = new Map(traceIoPreviews.value);
    for (const trace of data?.traces || []) {
      // 会话预览只含 Trace 摘要，不能据此跳过 Span 预览。
      if (trace.flow?.length) spanIoLoadedTraceIds.add(trace.trace_id);
      nextTraceIo.set(trace.trace_id, {
        input: (trace.input || '').slice(0, 1024),
        output: (trace.output || '').slice(0, 1024),
      });
    }
    traceIoPreviews.value = nextTraceIo;
  };

  const loadIoPreviews = async (params: Record<string, unknown>, requestId: number, traceId?: string) => {
    pendingIoCount.value += 1;
    if (traceId) ioLoadingTraceIds.value = new Set([...ioLoadingTraceIds.value, traceId]);
    try {
      const data: LlmFlowsResponse = await listFlows(
        { ...params, include_input_output: true, input_output_preview: true },
        {
          cancelToken: new CancelToken((cancel: () => void) => {
            if (traceId) cancelDetailFetches.set(`${traceId}:io`, cancel);
            else cancelIoFetch = cancel;
          }),
        }
      );
      if (requestId === overviewRequestId) {
        applyIoPreviews(data);
        if (!traceId && appliedOverviewRequestId !== requestId && data?.traces?.length) {
          applyOverviewResponse(
            data,
            get(options.traceId),
            params.group_field === LLM_CONVERSATION_GROUP_FIELD,
            requestId
          );
          loading.value = false;
        }
      }
    } catch {
      // I/O 失败不影响执行线，完整内容仍可通过 Span 详情查看。
    } finally {
      if (requestId === overviewRequestId) {
        pendingIoCount.value = Math.max(0, pendingIoCount.value - 1);
        if (traceId) {
          cancelDetailFetches.delete(`${traceId}:io`);
          const next = new Set(ioLoadingTraceIds.value);
          next.delete(traceId);
          ioLoadingTraceIds.value = next;
        } else if (params.group_field === LLM_TRACE_GROUP_FIELD) {
          const next = new Set(ioLoadingTraceIds.value);
          next.delete(String(params.group_id));
          ioLoadingTraceIds.value = next;
        }
      }
    }
  };

  /** 会话模式下按 trace_id 二次请求，补齐该 Trace 的 Span 树 */
  const loadTraceFlow = async (traceId: string) => {
    const appName = get(options.appName);
    const bizId = get(options.bizId);
    if (!appName || !bizId || !traceId) return;
    const requestId = overviewRequestId;
    const params = { bk_biz_id: bizId, app_name: appName, group_field: LLM_TRACE_GROUP_FIELD, group_id: traceId };
    // 探测会话或切换模式时可能只缓存了 Span 树，预览需独立补齐。
    if (!spanIoLoadedTraceIds.has(traceId) && !ioLoadingTraceIds.value.has(traceId)) {
      void loadIoPreviews(params, requestId, traceId);
    }
    if (flowLoadedTraceIds.value.has(traceId) || loadingTraceIds.value.has(traceId)) return;

    markTraceLoading(traceId, true);
    try {
      const data: LlmFlowsResponse = await listFlows(
        { ...params, include_input_output: false },
        {
          cancelToken: new CancelToken((cancel: () => void) => {
            cancelDetailFetches.set(traceId, cancel);
          }),
        }
      );
      if (requestId !== overviewRequestId) return;
      if (!traces.value.some(item => item.trace_id === traceId)) return;

      const detail = data?.traces?.find(item => item.trace_id === traceId) || data?.traces?.[0];
      traces.value = traces.value.map(item =>
        item.trace_id === traceId ? { ...item, flow: detail?.flow || [] } : item
      );
      const nextLoaded = new Set(flowLoadedTraceIds.value);
      nextLoaded.add(traceId);
      flowLoadedTraceIds.value = nextLoaded;

      // flow 到达后默认展开全部 Span 子树，便于首屏看到完整执行线
      const nextSpanIds = new Set(expandedSpanIds.value);
      for (const span of collectSpanList(detail?.flow || [])) {
        nextSpanIds.add(span.span_id);
      }
      expandedSpanIds.value = nextSpanIds;
    } catch {
      /* 失败保持未加载，允许再次展开重试 */
    } finally {
      if (requestId === overviewRequestId) {
        cancelDetailFetches.delete(traceId);
        markTraceLoading(traceId, false);
      }
    }
  };

  /** 当前 Trace 必拉 flow；会话 Trace 数 ≤ 阈值时后台预拉其余条，减少展开等待 */
  const loadMissingSessionFlows = (nextTraces: LlmFlowTrace[], currentTraceId: string) => {
    const shouldPreload = nextTraces.length <= SESSION_FLOW_PRELOAD_LIMIT;
    for (const item of nextTraces) {
      if (item.trace_id === currentTraceId || shouldPreload) {
        loadTraceFlow(item.trace_id);
      }
    }
  };

  /** 拉 overview：单 Trace 模式一次带回 flow；会话模式仅 Trace 列表，flow 另走 loadTraceFlow */
  const fetchFlows = async () => {
    cancelFetch();
    cancelIoFetch();
    cancelAllDetailFetches();
    const requestId = ++overviewRequestId;
    pendingIoCount.value = 0;
    const appName = get(options.appName);
    const traceId = get(options.traceId);
    const bizId = get(options.bizId);
    if (!appName || !traceId || !bizId) {
      traces.value = [];
      overviewStats.value = null;
      flowLoadedTraceIds.value = new Set();
      matrixTraceIds.value = new Set();
      loading.value = false;
      return;
    }

    loading.value = true;
    matrixTraceIds.value = new Set();
    const useSession = showSession.value && Boolean(conversationId.value);
    // 首屏开启同会话但会话 ID 未回填：本次仅作探测以取回会话 ID，结果随即被会话维度请求替换，
    // 跳过 I/O 预览请求与其加载态，避免无谓请求与中间态闪烁。
    const discoverConversation = showSession.value && !conversationId.value;
    const params = {
      bk_biz_id: bizId,
      app_name: appName,
      group_field: useSession ? LLM_CONVERSATION_GROUP_FIELD : LLM_TRACE_GROUP_FIELD,
      group_id: useSession ? conversationId.value : traceId,
    };
    if (!discoverConversation) {
      ioLoadingTraceIds.value = new Set(useSession ? [] : [traceId]);
      loadIoPreviews(params, requestId);
    }
    try {
      const data: LlmFlowsResponse = await listFlows(
        {
          bk_biz_id: bizId,
          app_name: appName,
          group_field: useSession ? LLM_CONVERSATION_GROUP_FIELD : LLM_TRACE_GROUP_FIELD,
          group_id: useSession ? conversationId.value : traceId,
          include_input_output: false,
        },
        {
          cancelToken: new CancelToken((cancel: () => void) => {
            cancelFetch = cancel;
          }),
        }
      );
      if (requestId !== overviewRequestId) return;

      if (appliedOverviewRequestId !== requestId) applyOverviewResponse(data, traceId, useSession, requestId);
      // 探测后仍无会话 ID：回退为 trace 维度，补齐跳过的 I/O 预览
      if (discoverConversation && !conversationId.value) {
        ioLoadingTraceIds.value = new Set([traceId]);
        loadIoPreviews(params, requestId);
      }
    } catch {
      if (requestId !== overviewRequestId || appliedOverviewRequestId === requestId) return;
      traces.value = [];
      overviewStats.value = null;
      flowLoadedTraceIds.value = new Set();
      matrixTraceIds.value = new Set();
    } finally {
      if (requestId === overviewRequestId) {
        loading.value = false;
      }
    }
  };

  /** 概览刷新后：仅展开当前 Trace，并展开其下全部 Span */
  const syncExpandedState = (nextTraces: LlmFlowTrace[], currentTraceId: string) => {
    const nextTraceIds = new Set<string>([currentTraceId]);
    const nextSpanIds = new Set<string>();
    for (const item of nextTraces) {
      if (item.trace_id === currentTraceId) {
        for (const span of collectSpanList(item.flow)) {
          nextSpanIds.add(span.span_id);
        }
      }
    }
    expandedTraceIds.value = nextTraceIds;
    expandedSpanIds.value = nextSpanIds;
    includeMatrixTrace(currentTraceId);
  };

  const handleSessionChange = (checked: boolean) => {
    showSession.value = checked;
    // AIDev 打开恒为默认勾选，不写偏好，避免污染普通入口的默认值
    if (!isAidevEmbed()) writeShowSessionPreference(checked);
  };

  const handleFilterChange = (next: LlmExecutionFilter) => {
    filter.value = next;
  };

  /** 页内命中序列：分类定位仅统计当前 Trace 的命中，否则按关键词跨全部已加载 flow 收集；顺序与树一致 */
  const searchMatchSpanIds = computed<string[]>(() => {
    const classify = errorClassifyFilter.value;
    if (classify) {
      const currentTraceId = get(options.traceId);
      return traces.value
        .filter(item => item.trace_id === currentTraceId)
        .flatMap(item => collectErrorClassifyMatchSpanIds(item.flow || [], classify.spanTypes));
    }
    return keyword.value.trim() ? traces.value.flatMap(item => collectSearchMatchSpanIds(item.flow || [], keyword.value)) : [];
  });
  const searchMatchCount = computed(() => searchMatchSpanIds.value.length);
  /** 搜索框是否处于分类条件态：此时展示条件名称而非关键词 */
  const isErrorClassifyActive = computed(() => Boolean(errorClassifyFilter.value));

  /**
   * 换词后延迟定位首条：用可取消的定时器而非 nextTick，避免 Enter（先 commit 换词再切下一条）
   * 时两次定位互相覆盖，最终停在错误的命中项。
   */
  let pendingSearchLocate = 0;
  /** 分类条件已生效但 flow 尚未返回时暂存自动首条定位，待命中序列首次非空时补执行 */
  let pendingErrorClassifyLocate = false;
  const scheduleSearchLocate = (index: number) => {
    window.clearTimeout(pendingSearchLocate);
    pendingSearchLocate = window.setTimeout(() => locateSearchMatch(index), 0);
  };

  const handleKeywordChange = (value: string) => {
    // 开始编辑关键词即退出分类查找，仅按用户输入搜索，不把分类名称拼入关键词
    errorClassifyFilter.value = null;
    pendingErrorClassifyLocate = false;
    keyword.value = value;
    // 换词后命中序列重算，序号从第一条重新数并定位；先清空锚点，避免被旧 span 拉回
    searchActiveIndex.value = 0;
    searchActiveSpanId.value = '';
    if (value.trim()) scheduleSearchLocate(0);
    else window.clearTimeout(pendingSearchLocate);
  };

  /** 顶部错误分项点击：注入分类条件并定位当前 Trace 内首条命中；不改筛选 Tab 与同会话勾选 */
  const applyErrorClassify = (classify: LlmErrorClassifyFilter) => {
    errorClassifyFilter.value = classify;
    keyword.value = '';
    searchActiveIndex.value = 0;
    searchActiveSpanId.value = '';
    pendingErrorClassifyLocate = true;
    scheduleSearchLocate(0);
  };

  /** 清空搜索框：同时移除分类条件与关键词 */
  const clearErrorClassify = () => {
    errorClassifyFilter.value = null;
    pendingErrorClassifyLocate = false;
    keyword.value = '';
    searchActiveIndex.value = 0;
    searchActiveSpanId.value = '';
    window.clearTimeout(pendingSearchLocate);
  };

  /** 左右切换命中项：循环推进下标并滚动定位（不清空关键字） */
  const handleSearchStep = (step: number) => {
    const total = searchMatchSpanIds.value.length;
    if (!total) return;
    window.clearTimeout(pendingSearchLocate);
    const next = (searchActiveIndex.value + step + total) % total;
    searchActiveIndex.value = next;
    locateSearchMatch(next);
  };

  // flow 懒加载 / 更靠前 Trace 展开会往命中序列里插入新命中，按数字下标会改指到另一个 span；
  // 改按 spanId 锚定：序列变化时把下标跟到同一 span，锚点已消失时再收敛越界下标
  watch(searchMatchSpanIds, ids => {
    // 分类条件生效时 flow 可能尚未返回，命中序列首次非空时补定位首条
    if (pendingErrorClassifyLocate && ids.length) {
      searchActiveIndex.value = 0;
      locateSearchMatch(0);
      return;
    }
    const anchor = searchActiveSpanId.value;
    if (!anchor || !ids.length) return;
    const nextIndex = ids.indexOf(anchor);
    if (nextIndex >= 0) searchActiveIndex.value = nextIndex;
    else if (searchActiveIndex.value >= ids.length) searchActiveIndex.value = ids.length - 1;
  });

  /** Trace 块手风琴：再次点击已展开项则全部收起 */
  const toggleTrace = (traceId: string) => {
    if (expandedTraceIds.value.has(traceId)) {
      expandedTraceIds.value = new Set();
      return;
    }
    // 切换展开的 Trace 后趋势图重建，旧的框选范围不再适用
    trendRange.value = null;
    expandedTraceIds.value = new Set([traceId]);
    includeMatrixTrace(traceId);
    loadTraceFlow(traceId);
  };

  /** 趋势图框选 / 复位：同步趋势图自身与 Span 列表的时间范围 */
  const handleTrendSelect = (range: LlmTrendTimeRange | null) => {
    trendRange.value = range;
  };

  /** Span 子树可同时展开多个，Trace 块仅展开一项。 */
  const toggleSpan = (spanId: string) => {
    const next = new Set(expandedSpanIds.value);
    if (next.has(spanId)) next.delete(spanId);
    else next.add(spanId);
    expandedSpanIds.value = next;
  };

  /** 展开祖先链后滚到目标 Span，并短暂高亮 */
  const locateSpan = (traceId: string, spanId: string) => {
    const item = traces.value.find(trace => trace.trace_id === traceId);
    if (!item) return;
    filter.value = 'all';
    keyword.value = '';
    errorClassifyFilter.value = null;
    pendingErrorClassifyLocate = false;
    // 目标 Span 可能落在框选范围外，定位前清空时间范围避免行被过滤
    trendRange.value = null;
    // Trace 列表为手风琴，收起块的 Span 行不渲染；跨 Trace 定位需把目标 Trace 切为展开项
    expandedTraceIds.value = new Set([traceId]);
    const next = new Set(expandedSpanIds.value);
    for (const ancestorId of collectAncestorSpanIds(item.flow, spanId)) {
      next.add(ancestorId);
    }
    expandedSpanIds.value = next;
    highlightedSpanId.value = spanId;
    window.clearTimeout(highlightTimer);
    highlightTimer = window.setTimeout(() => {
      if (highlightedSpanId.value === spanId) highlightedSpanId.value = '';
    }, 2400);
    nextTick(() => {
      requestAnimationFrame(() => {
        document.getElementById(`llm-span-${spanId}`)?.scrollIntoView({ behavior: 'auto', block: 'center' });
      });
    });
  };

  /** 定位第 index 个搜索命中：跨 Trace 找到归属，展开 Trace 与祖先链后滚动；必要时放开类型/时间限制保证行可见 */
  const locateSearchMatch = (index: number) => {
    const spanId = searchMatchSpanIds.value[index];
    if (!spanId) return;
    pendingErrorClassifyLocate = false;
    // 记录实际定位到的 span，作为命中序列变化时的锚点
    searchActiveSpanId.value = spanId;
    const owner = traces.value.find(trace => collectSpanList(trace.flow).some(span => span.span_id === spanId));
    if (!owner) return;
    const target = collectSpanList(owner.flow).find(span => span.span_id === spanId);
    // 目标被类型筛选或框选时间范围隐藏时，放开限制以保证该行渲染出来
    if (target && !spanMatches(target, filter.value, trendRange.value)) {
      filter.value = 'all';
      trendRange.value = null;
    }
    // Trace 列表为手风琴，收起块的 Span 行不渲染；跨 Trace 定位需把目标 Trace 切为展开项
    expandedTraceIds.value = new Set([owner.trace_id]);
    const next = new Set(expandedSpanIds.value);
    for (const ancestorId of collectAncestorSpanIds(owner.flow, spanId)) {
      next.add(ancestorId);
    }
    expandedSpanIds.value = next;
    nextTick(() => {
      requestAnimationFrame(() => {
        document.getElementById(`llm-span-${spanId}`)?.scrollIntoView({ behavior: 'auto', block: 'center' });
      });
    });
  };

  /** 趋势图为跨 Trace 合并视图，按 spanId 找到归属 Trace 后展开定位 */
  const locateMergedSpan = (spanId: string) => {
    if (!spanId) return;
    for (const trace of traces.value) {
      if (!collectSpanList(trace.flow).some(span => span.span_id === spanId)) continue;
      locateSpan(trace.trace_id, spanId);
      return;
    }
  };

  /** 工具叶子点击：在已累加矩阵对应的 Trace 中定位同名 TOOL Span */
  const locateToolByName = (toolName: string) => {
    const name = toolName.trim();
    if (!name) return;
    // 已累加矩阵的 Trace 优先，其余兜底；一次排序分组，保持各组内原顺序
    const ordered = [...traces.value].sort(
      (left, right) =>
        Number(matrixTraceIds.value.has(right.trace_id)) - Number(matrixTraceIds.value.has(left.trace_id))
    );
    for (const trace of ordered) {
      let target: LlmFlowSpan | undefined;
      // 单次遍历：同时判断类型、名称与最早 start_time，省去多次 filter 和 sort
      for (const span of collectSpanList(trace.flow)) {
        if (resolveSpanKind(span) !== 'TOOL') continue;
        if (pickSpanName(span, 'TOOL') !== name) continue;
        if (!target || span.start_time < target.start_time) target = span;
      }
      if (!target) continue;
      locateSpan(trace.trace_id, target.span_id);
      return;
    }
  };

  /** 切换 Trace / 应用 / 空间时清空会话模式与筛选，避免沿用上一 Trace 的 UI 状态 */
  watch(
    () => [get(options.appName), get(options.traceId), get(options.bizId)] as const,
    () => {
      traces.value = [];
      ioPreviews.value = new Map();
      traceIoPreviews.value = new Map();
      spanIoLoadedTraceIds.clear();
      ioLoadingTraceIds.value = new Set();
      conversationId.value = '';
      filter.value = 'all';
      keyword.value = '';
      errorClassifyFilter.value = null;
      pendingErrorClassifyLocate = false;
      trendRange.value = null;
      overviewStats.value = null;
      flowLoadedTraceIds.value = new Set();
      matrixTraceIds.value = new Set();
      loadingTraceIds.value = new Set();
      highlightedSpanId.value = '';
      searchActiveIndex.value = 0;
      searchActiveSpanId.value = '';
      spanRowCache.clear();
    }
  );

  /** showSession 切换会改 group_field，需重新拉 overview；immediate 覆盖首屏进入 */
  watch(
    () => [get(options.appName), get(options.traceId), get(options.bizId), showSession.value] as const,
    fetchFlows,
    { immediate: true }
  );

  /**
   * 首屏按 trace 维度拉取，会话 ID 需等 overview 回填；此时若已开启同会话（AIDev 默认或历史偏好），
   * 在 ID 回填后再按会话维度重拉一次，避免「勾了却没进入会话模式」。
   */
  watch(conversationId, (next, prev) => {
    if (next && !prev && showSession.value) fetchFlows();
  });

  onScopeDispose(() => {
    ++overviewRequestId;
    window.clearTimeout(highlightTimer);
    window.clearTimeout(pendingSearchLocate);
    cancelFetch();
    cancelIoFetch();
    cancelAllDetailFetches();
  });

  return {
    applyErrorClassify,
    clearErrorClassify,
    conversationId,
    errorClassifyFilter,
    expandedSpanIds,
    expandedTraceIds,
    filter,
    handleFilterChange,
    handleKeywordChange,
    handleSearchStep,
    handleSessionChange,
    handleTrendSelect,
    hasTraces,
    highlightedSpanId,
    isErrorClassifyActive,
    keyword,
    kindCounts,
    loading,
    locateSpan,
    locateMergedSpan,
    locateToolByName,
    ioLoading,
    searchActiveIndex,
    searchMatchCount,
    searchMatchSpanIds,
    showSession,
    stats,
    tokenMatrixNodes,
    trendFlow,
    trendLoading,
    trendRange,
    toggleSpan,
    toggleTrace,
    traceBlocks,
  };
}
