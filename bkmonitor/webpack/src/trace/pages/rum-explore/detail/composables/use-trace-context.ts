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
import { RUM_DETAIL_SPAN_TYPES } from '../../constants';
import { formatUnitValue } from '../../utils';
import { getRumSpanTypeLabel } from '../../utils/span-type-formatter';
import {
  RumTimelineEllipsisEnum,
  RumTimelineFilterCategoryEnum,
  RumTimelineSearchKeyEnum,
  RumTimelineSortEnum,
  TIMELINE_REQUEST_RESOURCE_TYPES,
  TIMELINE_RESOURCE_TYPE_OPTIONS,
} from '../constants';
import { getSessionTimeline, getViewTimeline } from '../services';
import {
  buildRecordMap,
  buildTimelineItems,
  buildViewVM,
  childrenFoldKey,
  collectAllFoldKeys,
  collectCurrentFoldKeys,
  collectFoldKeysForSpan,
  collectMatchFoldKeys,
  collectOrderedMatchIds,
  dedupeTreeNodes,
  isTimelineError,
  sameFoldKey,
  sortTimelineItems,
  sortTopLevelNodes,
} from '../utils/timeline-transform';

import type {
  IRumTimelineCardVM,
  IRumTimelineNode,
  IRumTimelineRecord,
  IRumTimelineResponse,
  RumTimelineSortFieldType,
  RumTimelineEllipsisType,
  RumTimelineFilterCategoryType,
  RumTimelineSearchKeyType,
  RumTimelineSortType,
} from '../typings';
import type { IRumTimelineBuildCtx, IRumTimelineFoldCtx } from '../utils/timeline-transform';
import type { ISearchValue } from 'bkui-vue/lib/search-select/utils';
import type { RumSortOrder } from '../../typings';

/** 慢节点阈值：耗时超过 500ms（elapsed_time 以微秒存储） */
const SLOW_NODE_THRESHOLD_US = 500 * 1000;

/** 已登记的搜索 Key 集合；搜索项 id 命中则作为过滤 Key，未命中（自由文本）回退 Span 名称模糊匹配 */
const RUM_SEARCH_KEY_VALUES = new Set<string>(Object.values(RumTimelineSearchKeyEnum));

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

/** 搜索项内的单个过滤条件：key 为搜索 Key，values 为该 Key 的取值 */
interface IRumSearchCondition {
  key: RumTimelineSearchKeyType;
  values: string[];
}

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
  const { observeRows, reset: resetTraceLinks, traceInfoMap } = useVisibleTraceLinks({ active, bizId, scrollRoot });

  const timeline = shallowRef<IRumTimelineResponse | null>(null);
  const loading = shallowRef(false);
  /** 接口失败，与「无数据」区分展示 */
  const error = shallowRef(false);
  /** 已就地展开的折叠 Tag：键为 `same:<spanId>` 或 `children:<spanId>` */
  const expandedFolds = shallowRef(new Set<string>());
  /** 卡片事件列表的排序态：卡片 key → 排序字段与方向，空串字段表示不排序 */
  const eventSortState = shallowRef(new Map<string, { field: RumTimelineSortFieldType; order: RumSortOrder }>());
  /**
   * 搜索框的取值（SearchSelect 模型）：按 Action ID 匹配 attributes.action.id 精确匹配，可多值（或关系）。
   */
  const searchValues = shallowRef<ISearchValue[]>([]);
  const filterCategory = shallowRef<RumTimelineFilterCategoryType>(RumTimelineFilterCategoryEnum.ALL);
  /** View 卡片的排序方向：按 View 开始时间排序，只影响顶层 View 的顺序 */
  const sortOrder = shallowRef<RumTimelineSortType>(RumTimelineSortEnum.ASC);
  /** 是否合并相邻的同名同类事件为一个折叠行，默认勾选 */
  const collapseSameTypes = shallowRef(true);
  /** 是否把 Action 关联的子事件收进折叠 Tag，默认勾选 */
  const collapseActionChildren = shallowRef(true);
  /** 「事件名称」「补充信息」列文本超出的省略位置，默认省略前面 */
  const ellipsis = shallowRef<RumTimelineEllipsisType>(RumTimelineEllipsisEnum.START);
  /** 当前定位到的命中序号（0 起）：n / total 中的 n 与滚动定位目标 */
  const activeMatchIndex = shallowRef(0);
  /** 请求序号，用于丢弃过期响应 */
  let requestId = 0;
  /** 已请求过的 `${appName}|${dimension}`，相同时不重复请求 */
  let fetchedKey = '';

  /** 当前详情的 Span，会话时间轴没有当前 Span 时为空串 */
  const currentSpan = computed(() => unref(currentSpanId) ?? '');
  const recordMap = computed(() => buildRecordMap(timeline.value?.records));

  /** 去重后的节点树：同一 span_id 只保留首个命中的父节点，避免事件列表出现重复行与重复「当前」标识 */
  const tree = computed(() => dedupeTreeNodes(timeline.value?.tree ?? []));
  /** 搜索是否生效（搜索框有取值）；类别筛选单独判断，两者共同决定 hasFilter */
  const hasSearch = computed(() => searchValues.value.length > 0);
  /** 顶层 View 节点的 span_id 集合：搜索只作用于事件行，View 自身不进入行级翻页序号 */
  const topLevelViewIds = computed(() => new Set(tree.value.map(node => node.span_id)));

  /**
   * 搜索命中的 span_id 集合：每个搜索项各自匹配，项与项之间为与关系。
   * 关键字只标记高亮、不裁行，整条时间轴保持完整。
   * 关联计数卡片写入「Action ID」与「Span 类型」两个独立搜索项，两者同时生效：
   * 命中「当前 Action ID 关联的指定类型 Span」，Action 自身与其它类型不命中。
   * 「连接 ID」按 attributes.websocket.connection.id 精确匹配，WebSocket 各相位 Span 同 View 可见。
   * 「Span 名称」为自由文本，按 span_name 不区分大小写模糊匹配。
   * 顶层 View 在事件列表中不成行，命中与否都不进入行级高亮与翻页，故在此排除。
   */
  const matchSpanIds = computed(() => {
    const matched = new Set<string>();
    if (!hasSearch.value) return matched;
    const conditions = searchValues.value.flatMap(resolveSearchConditions).filter(condition => condition.values.length);
    if (!conditions.length) return matched;
    for (const [spanId, record] of recordMap.value) {
      /** 顶层 View 在事件列表中表现为卡片头部而非行，不参与命中计数与翻页定位 */
      if (topLevelViewIds.value.has(spanId)) continue;
      const attributes: Record<string, unknown> = record?.origin_data?.attributes ?? {};
      const actionIds = getActionRelatedIds(attributes);
      const spanType = String(attributes.span_type ?? '');
      const resourceType = String(attributes['resource.type'] ?? '');
      const connectionId = String(attributes['websocket.connection.id'] ?? '');
      const spanName = String(record?.origin_data?.span_name ?? '').toLowerCase();
      const hit = conditions.every(condition => {
        if (condition.key === RumTimelineSearchKeyEnum.SPAN_TYPE) {
          return condition.values.includes(spanType);
        }
        if (condition.key === RumTimelineSearchKeyEnum.RESOURCE_TYPE) {
          return !!resourceType && condition.values.includes(resourceType);
        }
        if (condition.key === RumTimelineSearchKeyEnum.WEBSOCKET_CONNECTION_ID) {
          return !!connectionId && condition.values.includes(connectionId);
        }
        if (condition.key === RumTimelineSearchKeyEnum.SPAN_NAME) {
          return condition.values.some(term => spanName.includes(term.toLowerCase()));
        }
        return actionIds.some(id => condition.values.includes(id));
      });
      if (hit) matched.add(spanId);
    }
    return matched;
  });

  /** 是否有生效的筛选：类别筛选会裁行，关键字搜索只高亮 */
  const hasFilter = computed(() => hasSearch.value || filterCategory.value !== RumTimelineFilterCategoryEnum.ALL);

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
    matchSpanIds: matchSpanIds.value,
    traceInfoMap: traceInfoMap.value,
  }));

  /** 折叠分组上下文：不含展开态与关联 Trace，供遍历折叠组时使用，避免与展开态互相触发 */
  const foldCtx = computed<IRumTimelineFoldCtx>(() => ({
    recordMap: recordMap.value,
    currentSpanId: currentSpan.value,
    collapseSameTypes: collapseSameTypes.value,
    collapseActionChildren: collapseActionChildren.value,
    matchSpanIds: matchSpanIds.value,
  }));

  /**
   * 构造某张卡片的行上下文：处于「排序模式」的卡片取消「连续同类事件」合并，
   * 铺开全部行参与排序；其余卡片沿用全局折叠开关。
   */
  function buildCardCtx(cardKey: string): IRumTimelineBuildCtx {
    if (!eventSortState.value.has(cardKey)) return buildCtx.value;
    return { ...buildCtx.value, collapseSameTypes: false };
  }

  /** 每个可见 View 一张卡片，卡片内为该 View 的事件列表 */
  const cards = computed<IRumTimelineCardVM[]>(() =>
    views.value.map(({ node, children }) => {
      const sort = eventSortState.value.get(node.span_id);
      const field = sort?.field ?? '';
      const order = sort?.order ?? '';
      return {
        key: node.span_id,
        view: buildViewVM(node, recordMap.value, currentSpan.value, formatField),
        items: sortTimelineItems(buildTimelineItems(children, buildCardCtx(node.span_id)), field, order),
        sortField: field,
        sortOrder: order,
      };
    })
  );

  /**
   * 命中项的翻页与滚动定位顺序：按事件列表的当前展示顺序收集。
   * `views` 已按 View 开始时间排序、子事件已按类别筛选裁行，与 `buildTimelineItems` 的产出顺序一致；
   * 处于排序模式的卡片按同一排序态重排顶层行并取消同类合并，保证「首个命中」与翻页目标即视觉上的首条 / 相邻行。
   * 收集时始终下钻折叠组，覆盖仍收起的命中行，不受 `expandedFolds` 影响，避免用户收起命中组后命中丢失。
   * 顶层 View 已在 `matchSpanIds` 中排除，不参与行级翻页。
   */
  const orderedMatchIds = computed(() =>
    views.value.flatMap(view => {
      const sort = eventSortState.value.get(view.node.span_id);
      if (sort) {
        const nodes = sortTopLevelNodes(view.children, sort.field, sort.order, recordMap.value);
        return collectOrderedMatchIds(nodes, { ...foldCtx.value, collapseSameTypes: false });
      }
      return collectOrderedMatchIds(view.children, foldCtx.value);
    })
  );

  const matchCount = computed(() => orderedMatchIds.value.length);
  /** 当前定位到的命中项 span_id：无命中时为空串 */
  const activeMatchSpanId = computed(() => orderedMatchIds.value[activeMatchIndex.value] ?? '');

  /** 当前 Span 所在折叠组的展开键：定位当前时用于就地铺开所在组 */
  const currentFoldKeys = computed(() => {
    if (!currentSpan.value) return [];
    const target = tree.value.find(node => containsSpan(node, currentSpan.value));
    if (!target) return [];
    return collectCurrentFoldKeys([target], foldCtx.value);
  });

  /**
   * 命中项所在折叠组的展开键：关键字搜索高亮时用于铺开被合并 / 收起的命中行，
   * 命中集合变化时由下方 watch 写回 expandedFolds，保证命中行可见。
   */
  const matchFoldKeys = computed(() =>
    matchSpanIds.value.size ? collectMatchFoldKeys(tree.value, foldCtx.value) : []
  );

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
      eventSortState.value = new Map();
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

  /** 命中项数量变化后，把当前定位序号收敛回有效范围 */
  watch(matchCount, count => {
    if (!count) {
      activeMatchIndex.value = 0;
      return;
    }
    if (activeMatchIndex.value > count - 1) activeMatchIndex.value = count - 1;
  });

  /**
   * 翻页定位到被合并 / 收起的命中行时，先铺开其所在折叠组，保证该行进入 DOM 可供滚动定位。
   * 只增补命中组、不覆盖用户其它展开设置；用户手动收起当前命中组时不在此重开。
   */
  watch(activeMatchSpanId, spanId => {
    if (!spanId) return;
    const keys = visibleViews.value.flatMap(view => collectFoldKeysForSpan(view.children, foldCtx.value, spanId));
    if (!keys.length) return;
    const next = new Set(expandedFolds.value);
    let changed = false;
    for (const key of keys) {
      if (next.has(key)) continue;
      next.add(key);
      changed = true;
    }
    if (!changed) return;
    expandedFolds.value = next;
  });

  /** 折叠开关或筛选变化时重置折叠：类别筛选生效时铺开全部可见组，关键字搜索只铺开命中组 */
  watch([hasFilter, collapseSameTypes, collapseActionChildren, visibleViews, matchFoldKeys], () => {
    if (!hasFilter.value) {
      expandedFolds.value = new Set();
      return;
    }
    /** 仅类别筛选会裁行，此时铺开全部可见折叠组；关键字搜索只铺开命中组，不覆盖用户的展开设置 */
    expandedFolds.value = new Set(
      filterCategory.value === RumTimelineFilterCategoryEnum.ALL
        ? matchFoldKeys.value
        : collectAllFoldKeys(
            visibleViews.value.map(view => ({ span_id: view.node.span_id, children: view.children })),
            foldCtx.value
          )
    );
  });

  /** 搜索框里的可选 Key：Action ID 精确匹配、连接 ID 精确匹配、Span 类型精确匹配（附带全部 span 类型候选）、资源类型精确匹配 */
  const searchKeyOptions = [
    {
      id: RumTimelineSearchKeyEnum.SPAN_TYPE,
      name: t('Span 类型'),
      multiple: true,
      async: false,
      /** 顶层 View / 会话不在事件列表中成行，不提供为搜索候选，避免选中后必然「无结果」 */
      children: Array.from(RUM_DETAIL_SPAN_TYPES).reduce<{ id: string; name: string }[]>((acc, value) => {
        if (value !== 'view' && value !== 'session') {
          acc.push({ id: value, name: getRumSpanTypeLabel(value) });
        }
        return acc;
      }, []),
    },
    {
      id: RumTimelineSearchKeyEnum.RESOURCE_TYPE,
      name: t('资源类型'),
      multiple: true,
      async: false,
      children: TIMELINE_RESOURCE_TYPE_OPTIONS.map(option => ({ id: option.id, name: option.name })),
    },
    { id: RumTimelineSearchKeyEnum.ACTION_ID, name: 'Action ID', multiple: true, async: false },
    { id: RumTimelineSearchKeyEnum.WEBSOCKET_CONNECTION_ID, name: t('连接 ID'), multiple: true, async: false },
  ];

  /**
   * 把搜索框取值拆成过滤条件：每个搜索项对应一个 Key（Action ID / Span 类型 / 资源类型 / 连接 ID 各自成项），
   * 同项内多个取值为或关系，项与项之间为与关系（如关联计数写入的 Action ID + Span 类型同时命中）。
   * Span 类型 / 资源类型候选项的展示名可能是别名（如 Long task），匹配时取其原始 id（long_task）。
   * 未选 Key 直接输入（自由文本）时按 Span 名称模糊匹配，此时候选取值缺失，回退到搜索项自身的 id / name。
   */
  function resolveSearchConditions(value: ISearchValue): IRumSearchCondition[] {
    const key = (
      RUM_SEARCH_KEY_VALUES.has(value.id) ? value.id : RumTimelineSearchKeyEnum.SPAN_NAME
    ) as RumTimelineSearchKeyType;
    const raw = value.values?.length ? value.values : [{ id: value.id, name: value.name }];
    /** Span 类型 / 资源类型按候选项 id 精确匹配，其余按 name 文本匹配 */
    const matchByOptionId =
      key === RumTimelineSearchKeyEnum.SPAN_TYPE || key === RumTimelineSearchKeyEnum.RESOURCE_TYPE;
    const terms = raw.reduce<string[]>((acc, item) => {
      const term = String(matchByOptionId ? item.id : (item.name ?? item.id ?? '')).trim();
      if (term) acc.push(term);
      return acc;
    }, []);
    if (!terms.length) return [];
    return [{ key, values: terms }];
  }

  /** 记录的 action 关联 ID 列表：Action 取 attributes.action.id，其余 Span 取 attributes.action.ids */
  function getActionRelatedIds(attributes: Record<string, unknown>): string[] {
    const ids: string[] = [];
    const actionId = attributes['action.id'];
    if (actionId !== undefined && actionId !== null && actionId !== '') ids.push(String(actionId));
    const actionIds = attributes['action.ids'];
    if (Array.isArray(actionIds)) {
      for (const id of actionIds) {
        if (id !== undefined && id !== null && id !== '') ids.push(String(id));
      }
    } else if (actionIds) {
      ids.push(String(actionIds));
    }
    return ids;
  }

  /** 节点自身或其子树中是否包含目标 Span */
  function containsSpan(node: IRumTimelineNode, spanId: string): boolean {
    if (node.span_id === spanId) return true;
    return (node.children ?? []).some(child => containsSpan(child, spanId));
  }

  /** 节点是否命中当前类别筛选（关键字只标记高亮，不参与裁行） */
  function matchRecord(record: IRumTimelineRecord | undefined) {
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

  /**
   * View 的开始时间（微秒），作为排序依据：取记录根级 start_time，缺失时按 0 处理。
   */
  function getViewStartedAt(spanId: string) {
    const origin = recordMap.value.get(spanId)?.origin_data;
    return toFiniteNumber(origin?.start_time) ?? 0;
  }

  /** 定位当前：展开当前 Span 所在的折叠组，使其行可见；默认不展开，保持收起 */
  const expandCurrentFolds = () => {
    expandedFolds.value = new Set(currentFoldKeys.value);
  };

  /** 翻到下一个 / 上一个命中项（循环） */
  const nextMatch = () => {
    if (!matchCount.value) return;
    activeMatchIndex.value = (activeMatchIndex.value + 1) % matchCount.value;
  };
  const prevMatch = () => {
    if (!matchCount.value) return;
    activeMatchIndex.value = (activeMatchIndex.value - 1 + matchCount.value) % matchCount.value;
  };

  /** 更新搜索取值：取值变化后重置定位序号到首个命中 */
  const updateSearchValues = (values: ISearchValue[]) => {
    searchValues.value = values;
    activeMatchIndex.value = 0;
  };

  /**
   * @description 供「关联操作：点击查看详情」调用：把 Action ID 写入搜索框并定位首个命中。
   * 未命中任何记录时也保留搜索条件（展示「无结果」语义），由渲染层给出空态。
   */
  const locateByActionIds = (actionIds: string[]) => {
    const terms = actionIds.map(id => String(id).trim()).filter(Boolean);
    if (!terms.length) return;
    updateSearchValues([
      {
        id: RumTimelineSearchKeyEnum.ACTION_ID,
        name: 'Action ID',
        values: terms.map(id => ({ id, name: id })),
      },
    ]);
  };

  /**
   * @description 供 Action「关联计数」卡片调用：按当前 Action ID 与关联的指定类型 Span 分别写入两个搜索项并定位首个命中。
   * 两项各自独立成搜索项（Action ID / Span 类型），匹配时项与项之间为与关系；
   * 未命中任何记录时也保留搜索条件，由渲染层给出空态。
   */
  const locateByActionSpanType = (spanType: string, actionId: string) => {
    const action = String(actionId ?? '').trim();
    const type = String(spanType ?? '').trim();
    if (!action || !type) return;
    updateSearchValues([
      {
        id: RumTimelineSearchKeyEnum.ACTION_ID,
        name: 'Action ID',
        values: [{ id: action, name: action }],
      },
      {
        id: RumTimelineSearchKeyEnum.SPAN_TYPE,
        name: t('Span 类型'),
        values: [{ id: type, name: getRumSpanTypeLabel(type) }],
      },
    ]);
  };

  /**
   * @description 供 WebSocket「查看连接记录」调用：把连接 ID 与 Websocket 类型分别写入两个搜索项并定位首个命中。
   * 两项各自独立成搜索项（连接 ID / Span 类型），匹配时项与项之间为与关系，共同收敛到同一连接的各相位 Span；
   * 未命中任何记录时也保留搜索条件，由渲染层给出空态。
   */
  const locateByConnectionId = (connectionId: string) => {
    const id = String(connectionId ?? '').trim();
    if (!id) return;
    updateSearchValues([
      {
        id: RumTimelineSearchKeyEnum.WEBSOCKET_CONNECTION_ID,
        name: t('连接 ID'),
        values: [{ id, name: id }],
      },
      {
        id: RumTimelineSearchKeyEnum.SPAN_TYPE,
        name: t('Span 类型'),
        values: [{ id: 'websocket', name: getRumSpanTypeLabel('websocket') }],
      },
    ]);
  };

  /**
   * @description 供 View「访问概况」计数卡（请求 / 错误 / 动作）调用：把卡片口径翻译成搜索条件写入搜索框并定位首个命中。
   * 不再走类别胶囊的裁行过滤，统一以关键字高亮定位：
   * - 请求：span_type=resource 且 resource.type ∈ {xhr, fetch}（与计数卡片口径一致，见 related-data 的 resourceCount）
   * - 错误：span_type=error
   * - 动作：span_type=action
   * 未命中任何记录时也保留搜索条件（展示「无结果」语义），由渲染层给出空态。
   */
  const locateByCategory = (category: RumTimelineFilterCategoryType) => {
    const spanTypeEntry = (type: string) => ({
      id: RumTimelineSearchKeyEnum.SPAN_TYPE,
      name: t('Span 类型'),
      values: [{ id: type, name: getRumSpanTypeLabel(type) }],
    });
    if (category === RumTimelineFilterCategoryEnum.REQUEST) {
      updateSearchValues([
        spanTypeEntry('resource'),
        {
          id: RumTimelineSearchKeyEnum.RESOURCE_TYPE,
          name: t('资源类型'),
          values: Array.from(TIMELINE_REQUEST_RESOURCE_TYPES).map(type => ({ id: type, name: type.toUpperCase() })),
        },
      ]);
      return;
    }
    const spanType =
      category === RumTimelineFilterCategoryEnum.ERROR
        ? 'error'
        : category === RumTimelineFilterCategoryEnum.ACTION
          ? 'action'
          : '';
    if (!spanType) return;
    updateSearchValues([spanTypeEntry(spanType)]);
  };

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

  /**
   * 设置某张卡片的事件列表排序态：排序时取消「连续同类事件」合并、铺开全部行参与排序；
   * 取消排序（字段或方向为空）后移出集合，恢复合并与折叠交互。行序与命中定位顺序由 `cards` / `orderedMatchIds` 统一按此态推导。
   */
  const setEventSorting = (cardKey: string, field: RumTimelineSortFieldType, order: RumSortOrder) => {
    const next = new Map(eventSortState.value);
    if (field && order) {
      next.set(cardKey, { field, order });
    } else {
      next.delete(cardKey);
    }
    eventSortState.value = next;
  };

  /** 清空全部卡片的排序态：抽屉关闭等场景下让事件列表恢复「连续同类事件」合并 */
  const clearEventSorting = () => {
    if (eventSortState.value.size) eventSortState.value = new Map();
  };

  return {
    loading,
    error,
    cards,
    hasFilter,
    /** 当前 Span 是否存在于当前事件列表中 */
    hasCurrentSpan,
    searchValues,
    searchKeyOptions,
    filterCategory,
    sortOrder,
    collapseSameTypes,
    collapseActionChildren,
    ellipsis,
    durationText,
    beginDateText,
    endDurationText,
    /** 命中项总数与当前定位序号（n / total 展示），无命中时为 0 */
    matchCount,
    activeMatchIndex,
    /** 当前定位到的命中项 span_id，命中行高亮据此区分「当前命中」 */
    activeMatchSpanId,
    handleToggleFold,
    /** 设置某张卡片的事件列表排序态：排序时取消「连续同类事件」合并，取消后恢复 */
    setEventSorting,
    /** 清空全部卡片的排序态，让事件列表恢复「连续同类事件」合并 */
    clearEventSorting,
    /** 定位当前：铺开当前 Span 所在的折叠组，使其行可见 */
    expandCurrentFolds,
    /** 更新搜索取值（SearchSelect 双向绑定） */
    updateSearchValues,
    /** 翻到下一个 / 上一个命中项 */
    nextMatch,
    prevMatch,
    /** 「关联操作」跳转：把 Action ID 写入搜索框并定位首个命中 */
    locateByActionIds,
    /** Action「关联计数」卡片：按 Action ID + Span 类型写入搜索条件并定位首个命中 */
    locateByActionSpanType,
    /** WebSocket「查看连接记录」：按连接 ID + Websocket 类型写入搜索条件并定位首个命中 */
    locateByConnectionId,
    /** View「访问概况」计数卡（请求 / 错误 / 动作）：按卡片口径写入搜索条件并定位首个命中 */
    locateByCategory,
    /** DOM 更新后同步当前时间轴滚动容器中的 Trace 行标记。 */
    observeRows,
  };
}
