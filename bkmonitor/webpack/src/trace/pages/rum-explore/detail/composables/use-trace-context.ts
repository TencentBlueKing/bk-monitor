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
import { computed, shallowRef, unref, watch } from 'vue';
import type { MaybeRef } from 'vue';

import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import { useVisibleTraceLinks } from '../../composables/use-visible-trace-links';
import { formatUnitValue } from '../../utils';
import {
  RumTimelineEllipsisEnum,
  RumTimelineFilterCategoryEnum,
  RumTimelineSortEnum,
  TIMELINE_REQUEST_RESOURCE_TYPES,
} from '../constants';
import { getSessionTimeline, getViewTimeline } from '../services';
import {
  buildRecordMap,
  buildTimelineItems,
  buildViewVM,
  childrenFoldKey,
  collectAllFoldKeys,
  collectCurrentFoldKeys,
  dedupeTreeNodes,
  isTimelineError,
  sameFoldKey,
} from '../utils/timeline-transform';

import type {
  IRumTimelineCardVM,
  IRumTimelineNode,
  IRumTimelineRecord,
  IRumTimelineResponse,
  RumTimelineEllipsisType,
  RumTimelineFilterCategoryType,
  RumTimelineSortType,
} from '../typings';
import type { IRumTimelineBuildCtx, IRumTimelineFoldCtx } from '../utils/timeline-transform';

/** 慢节点阈值：耗时超过 500ms（elapsed_time 以微秒存储） */
const SLOW_NODE_THRESHOLD_US = 500 * 1000;

/** 数值字段转数字：null / undefined / 空串与非法值返回 null，用于区分缺失与 0 */
const toFiniteNumber = (value: unknown) => {
  if (value === null || value === undefined || value === '') return null;
  const num = Number(value);
  return Number.isFinite(num) ? num : null;
};

/** 星期文案，时间轴开始分隔条使用，按 dayjs 的 day() 索引取值 */
const WEEKDAY_LABELS = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];

/** 类别筛选谓词，口径同 timeline 接口协议 2.12.3 */
const CATEGORY_PREDICATES: Record<
  Exclude<RumTimelineFilterCategoryType, typeof RumTimelineFilterCategoryEnum.ALL>,
  (record: IRumTimelineRecord | undefined) => boolean
> = {
  [RumTimelineFilterCategoryEnum.ACTION]: record =>
    String(record?.origin_data?.attributes?.span_type ?? '') === RumTimelineFilterCategoryEnum.ACTION,
  [RumTimelineFilterCategoryEnum.ERROR]: record => isTimelineError(record),
  [RumTimelineFilterCategoryEnum.SLOW_NODE]: record => {
    const elapsed = record?.origin_data?.elapsed_time;
    return elapsed !== null && elapsed !== undefined && Number(elapsed) > SLOW_NODE_THRESHOLD_US;
  },
  [RumTimelineFilterCategoryEnum.REQUEST]: record =>
    TIMELINE_REQUEST_RESOURCE_TYPES.has(record?.origin_data?.attributes?.['resource.type']),
  [RumTimelineFilterCategoryEnum.THIRD_PARTY]: record => {
    const attributes: Record<string, unknown> = record?.origin_data?.attributes ?? {};
    return (
      String(attributes.span_type ?? '') === 'resource' &&
      !TIMELINE_REQUEST_RESOURCE_TYPES.has(String(attributes['resource.type'] ?? ''))
    );
  },
};

export type UseTraceContextReturn = ReturnType<typeof useTraceContext>;

interface IUseTraceContextOptions {
  /** tab 是否激活，未激活时不发请求 */
  active: MaybeRef<boolean>;
  /** 当前会话或 View 所属的 RUM 应用名。 */
  appName: MaybeRef<string>;
  /** 业务 ID，用于检索关联 Trace 所属应用 */
  bizId: MaybeRef<number | string | undefined>;
  /** 当前详情的 span_id，决定高亮与折叠锚点；会话时间轴不传 */
  currentSpanId?: MaybeRef<string>;
  /** 数据维度：会话 ID 或 View ID，为空时不请求 */
  dimension: MaybeRef<string>;
  /** 取数维度类型：会话时间轴按 session_id 查询，链路上下文按 view_id 查询 */
  scope: 'session' | 'view';
  /** 抽屉里实际滚动的容器，作为行可见性观察的 root */
  scrollRoot: MaybeRef<Element | null>;
  /** 字段格式化函数，来自 useDetailFormatter */
  formatField: (fieldName: string, value: unknown) => string;
}

/**
 * @description RUM 时间线：按会话或 View 拉取时间线并维护筛选、展开状态，产出可直接渲染的卡片列表
 *
 * 会话时间轴与链路上下文共用同一套产出：按 session_id 查询返回多个顶层 View（每个 View 一张卡片），
 * 按 view_id 查询只返回当前 View，差异只在传入的维度与 scope。
 * 同一维度下切换 Span 不重复请求，只重新定位高亮与默认展开的祖先节点；筛选生效时丢弃未命中的 View 卡片，
 * 并平铺展示命中项、自动展开其祖先。关联 Trace 在行进入视口后按批检索。
 * @param {IUseTraceContextOptions} options 查询维度、应用和时间轴的显示上下文
 * @returns 时间轴卡片、筛选状态及交互方法
 */
export function useTraceContext({
  active,
  appName,
  bizId,
  currentSpanId,
  dimension,
  formatField,
  scope,
  scrollRoot,
}: IUseTraceContextOptions) {
  const { t } = useI18n();
  const timeline = shallowRef<IRumTimelineResponse | null>(null);
  const loading = shallowRef(false);
  /** 接口失败，与「无数据」区分展示 */
  const error = shallowRef(false);
  /** 已就地展开的折叠 Tag：键为 `same:<spanId>` 或 `children:<spanId>` */
  const expandedFolds = shallowRef(new Set<string>());
  /** 快捷筛选：Span 名称关键字与类别，均为前端过滤 */
  const filterKeyword = shallowRef('');
  const filterCategory = shallowRef<RumTimelineFilterCategoryType>(RumTimelineFilterCategoryEnum.ALL);
  /** View 卡片的排序方向：按 View 开始时间排序，只影响顶层 View 的顺序 */
  const sortOrder = shallowRef<RumTimelineSortType>(RumTimelineSortEnum.ASC);
  /** 是否合并相邻的同名同类事件为一个折叠行，默认勾选 */
  const collapseSameTypes = shallowRef(true);
  /** 是否把 Action 关联的子事件收进折叠 Tag，默认勾选 */
  const collapseActionChildren = shallowRef(true);
  /** 「事件名称」「补充信息」列文本超出的省略位置，默认省略中间 */
  const ellipsis = shallowRef<RumTimelineEllipsisType>(RumTimelineEllipsisEnum.MIDDLE);
  /** 请求序号，用于丢弃过期响应 */
  let requestId = 0;
  /** 已请求过的 `${appName}|${dimension}`，相同时不重复请求 */
  let fetchedKey = '';
  const { observeRows, reset: resetTraceLinks, traceInfoMap } = useVisibleTraceLinks({ active, bizId, scrollRoot });

  /** 当前详情的 Span，会话时间轴没有当前 Span 时为空串 */
  const currentSpan = computed(() => unref(currentSpanId) ?? '');

  /**
   * @description 切换查询维度时清除旧的关联 Trace，再加载当前会话或 View 的时间轴。
   * @param {string} app RUM 应用名
   * @param {string} dim 当前查询维度对应的会话 ID 或 View ID
   * @returns {Promise<void>} 当前请求回填结果或因过期被丢弃后完成
   */
  async function fetchTimeline(app: string, dim: string) {
    const seq = ++requestId;
    loading.value = true;
    timeline.value = null;
    error.value = false;
    resetTraceLinks();
    const res =
      scope === 'session'
        ? await getSessionTimeline({ app_name: app, session_id: dim })
        : await getViewTimeline({ app_name: app, view_id: dim });
    if (seq !== requestId) return;
    timeline.value = res;
    error.value = !res;
    loading.value = false;
  }

  watch(
    () => [unref(active), unref(appName), unref(dimension)] as const,
    ([isActive, app, dim]) => {
      if (!isActive) {
        /** tab 失活时清空缓存键，保证下次切回该 tab 时重新拉取最新数据 */
        fetchedKey = '';
        return;
      }
      const key = `${app}|${dim}`;
      if (key === fetchedKey) return;
      fetchedKey = key;
      expandedFolds.value = new Set();
      if (!dim) {
        requestId++;
        timeline.value = null;
        error.value = false;
        loading.value = false;
        resetTraceLinks();
        return;
      }
      fetchTimeline(app, dim);
    },
    { immediate: true }
  );

  const recordMap = computed(() => buildRecordMap(timeline.value?.records));

  /** 去重后的节点树：同一 span_id 只保留首个命中的父节点，避免事件列表出现重复行与重复「当前」标识 */
  const tree = computed(() => dedupeTreeNodes(timeline.value?.tree ?? []));

  /** 节点自身或其子树中是否包含目标 Span */
  function containsSpan(node: IRumTimelineNode, spanId: string): boolean {
    if (node.span_id === spanId) return true;
    return (node.children ?? []).some(child => containsSpan(child, spanId));
  }

  /** 节点是否命中当前筛选条件 */
  function matchRecord(record: IRumTimelineRecord | undefined) {
    const keyword = filterKeyword.value.trim().toLowerCase();
    if (
      keyword &&
      !String(record?.origin_data?.span_name ?? '')
        .toLowerCase()
        .includes(keyword)
    )
      return false;
    if (
      filterCategory.value !== RumTimelineFilterCategoryEnum.ALL &&
      !CATEGORY_PREDICATES[filterCategory.value](record)
    )
      return false;
    return true;
  }

  /** 保留命中的节点与其祖先链，未命中子树整枝裁掉 */
  function filterNodes(nodes: IRumTimelineNode[] = []): IRumTimelineNode[] {
    const result: IRumTimelineNode[] = [];
    for (const node of nodes) {
      const children = filterNodes(node.children);
      if (matchRecord(recordMap.value.get(node.span_id)) || children.length) {
        result.push({ ...node, children });
      }
    }
    return result;
  }

  const hasFilter = computed(
    () => filterKeyword.value.trim() !== '' || filterCategory.value !== RumTimelineFilterCategoryEnum.ALL
  );

  /** 筛选生效后可见的 View：未命中的 View 整张卡片丢弃，View 头部仍按全量统计 */
  const visibleViews = computed(() => {
    const nodes = tree.value;
    if (!hasFilter.value) return nodes.map(node => ({ node, children: node.children ?? [] }));
    return nodes.reduce<{ children: IRumTimelineNode[]; node: IRumTimelineNode }[]>((result, node) => {
      const children = filterNodes(node.children);
      if (matchRecord(recordMap.value.get(node.span_id)) || children.length) {
        result.push({ node, children });
      }
      return result;
    }, []);
  });

  /** 当前 Span 是否存在于筛选后的可见事件列表中：折叠组内成员仍视为存在，仅被筛选裁掉的才算不存在 */
  const hasCurrentSpan = computed(() => {
    if (!currentSpan.value) return false;
    return visibleViews.value.some(
      ({ node, children }) =>
        node.span_id === currentSpan.value || children.some(child => containsSpan(child, currentSpan.value))
    );
  });

  /**
   * View 的开始时间（微秒），作为排序依据：优先取记录根级 start_time，
   * 旧数据回退到 attributes 里的 view.started_at，均缺失时按 0 处理。
   */
  function getViewStartedAt(spanId: string) {
    const origin = recordMap.value.get(spanId)?.origin_data;
    return toFiniteNumber(origin?.start_time) ?? toFiniteNumber(origin?.attributes?.['view.started_at']) ?? 0;
  }

  /** 时间轴总耗时（毫秒）：优先取接口 duration，接口未返回时用起止时间差兜底 */
  const duration = computed(() => {
    const rawDuration = timeline.value?.duration;
    if (rawDuration !== null && rawDuration !== undefined) {
      const value = Number(rawDuration);
      if (Number.isFinite(value) && value > 0) return value;
    }
    const startTime = timeline.value?.start_time;
    const endTime = timeline.value?.end_time;
    if (startTime === null || startTime === undefined || endTime === null || endTime === undefined) return 0;
    const diff = Number(endTime) - Number(startTime);
    return Number.isFinite(diff) && diff > 0 ? diff : 0;
  });

  const durationText = computed(() => (duration.value ? formatUnitValue(duration.value, 'ms') : ''));

  /** 时间轴开始日期（如 1月22日 周四），用于首部分隔条；接口未返回开始时间时为空 */
  const beginDateText = computed(() => {
    const startTime = timeline.value?.start_time;
    if (startTime === null || startTime === undefined) return '';
    const startDate = dayjs.tz(startTime);
    return t('{0}月{1}日 {2}', [startDate.month() + 1, startDate.date(), t(WEEKDAY_LABELS[startDate.day()])]);
  });

  /** 时间轴总时长：仅 status 为 ended 时展示结束分隔条，active / expired 返回的 end_time 是观测截止时间 */
  const endDurationText = computed(() => {
    if (timeline.value?.status !== 'ended') return '';
    return durationText.value;
  });

  /** 按 View 开始时间排列顶层 View 卡片，View 内部的 Span 行顺序不受影响 */
  const views = computed(() => {
    const direction = sortOrder.value === RumTimelineSortEnum.ASC ? 1 : -1;
    return [...visibleViews.value].sort(
      (a, b) => (getViewStartedAt(a.node.span_id) - getViewStartedAt(b.node.span_id)) * direction
    );
  });

  /** 构造事件列表行的上下文：折叠开关与已展开的折叠组 */
  const buildCtx = computed<IRumTimelineBuildCtx>(() => ({
    recordMap: recordMap.value,
    currentSpanId: currentSpan.value,
    collapseSameTypes: collapseSameTypes.value,
    collapseActionChildren: collapseActionChildren.value,
    expandedFolds: expandedFolds.value,
    traceInfoMap: traceInfoMap.value,
  }));

  /** 折叠分组上下文：不含展开态与关联 Trace，供遍历折叠组时使用，避免与展开态互相触发 */
  const foldCtx = computed<IRumTimelineFoldCtx>(() => ({
    recordMap: recordMap.value,
    currentSpanId: currentSpan.value,
    collapseSameTypes: collapseSameTypes.value,
    collapseActionChildren: collapseActionChildren.value,
  }));

  /** 每个可见 View 一张卡片，卡片内为该 View 的事件列表 */
  const cards = computed<IRumTimelineCardVM[]>(() =>
    views.value.map(({ node, children }) => ({
      key: node.span_id,
      view: buildViewVM(node, recordMap.value, currentSpan.value, formatField, timeline.value?.status ?? 'active'),
      items: buildTimelineItems(children, buildCtx.value),
    }))
  );

  /** 当前 Span 所在折叠组的展开键：定位当前时用于就地铺开所在组 */
  const currentFoldKeys = computed(() => {
    if (!currentSpan.value) return [];
    const target = tree.value.find(node => containsSpan(node, currentSpan.value));
    if (!target) return [];
    return collectCurrentFoldKeys([target], foldCtx.value);
  });

  /** 定位当前：展开当前 Span 所在的折叠组，使其行可见；默认不展开，保持收起 */
  const expandCurrentFolds = () => {
    expandedFolds.value = new Set(currentFoldKeys.value);
  };

  /** 折叠开关或筛选变化时重置折叠：筛选生效时铺开全部命中组，否则全部收起 */
  watch([hasFilter, collapseSameTypes, collapseActionChildren, visibleViews], () => {
    if (!hasFilter.value) {
      expandedFolds.value = new Set();
      return;
    }
    const tree = visibleViews.value.map(view => ({ span_id: view.node.span_id, children: view.children }));
    expandedFolds.value = new Set(collectAllFoldKeys(tree, foldCtx.value));
  });

  /** 切换折叠 Tag 的展开 / 收起：同类折叠与 Action 关联折叠各自独立 */
  const handleToggleFold = (spanId: string, kind: 'children' | 'same') => {
    const key = kind === 'same' ? sameFoldKey(spanId) : childrenFoldKey(spanId);
    const next = new Set(expandedFolds.value);
    if (next.has(key)) {
      next.delete(key);
    } else {
      next.add(key);
    }
    expandedFolds.value = next;
  };

  return {
    loading,
    error,
    cards,
    hasFilter,
    /** 当前 Span 是否存在于当前事件列表中 */
    hasCurrentSpan,
    filterKeyword,
    filterCategory,
    sortOrder,
    collapseSameTypes,
    collapseActionChildren,
    ellipsis,
    durationText,
    beginDateText,
    endDurationText,
    handleToggleFold,
    /** 定位当前：铺开当前 Span 所在的折叠组，使其行可见 */
    expandCurrentFolds,
    /** DOM 更新后同步当前时间轴滚动容器中的 Trace 行标记。 */
    observeRows,
  };
}
