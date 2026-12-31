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

import { RumRatingEnum, SPAN_TYPE_META } from '../../constants';
import { formatUnitValue } from '../../utils';
import { buildWaterfall, matchRating } from '../composables/use-detail-sections';
import {
  RATING_FALLBACK_META,
  RUM_VIEW_LOADING_TYPE_ALIAS,
  RumTimelineTagToneEnum,
  SectionKeyEnum,
  TIMELINE_ACTION_FRUSTRATION_ALIAS,
  TIMELINE_LONG_TASK_ALIAS,
  TIMELINE_REQUEST_RESOURCE_TYPES,
  TIMELINE_STATIC_RESOURCE_EXTENSIONS,
  VITAL_METRIC_META,
} from '../constants';
import { RumSectionTypeEnum } from '../constants';

import type { IRumTraceInfo, RumSortOrder } from '../../typings';
import type { IRumWaterfallData } from '../typings';
import type {
  IRumTimelineFoldTag,
  IRumTimelineNode,
  IRumTimelineRecord,
  IRumTimelineScript,
  IRumTimelineSpanVM,
  IRumTimelineSupplementPanel,
  IRumTimelineSupplementSegment,
  IRumTimelineViewVM,
  IRumTimelineVitalVM,
  RumTimelineSortFieldType,
  RumTimelineTagToneType,
} from '../typings';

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
  /** 是否把相邻的同名同类事件合并为一个可折叠行 */
  collapseActionChildren: boolean;
  /** 是否把 Action 关联的子事件收进折叠 Tag */
  collapseSameTypes: boolean;
  currentSpanId: string;
  /** 已就地展开的折叠 Tag，键为 `same:<spanId>` 或 `children:<spanId>` */
  expandedFolds: Set<string>;
  /** 搜索命中的 span_id 集合（高亮展示，不裁行） */
  matchSpanIds: Set<string>;
  recordMap: Map<string, IRumTimelineRecord>;
  /** 已检索到所属应用的关联 Trace，未命中的 trace_id 不展示入口 */
  traceInfoMap: Map<string, IRumTraceInfo>;
}

/** 折叠分组只依赖节点树、记录索引与两个折叠开关，用于遍历折叠组而不牵动展开态 */
export type IRumTimelineFoldCtx = Omit<IRumTimelineBuildCtx, 'expandedFolds' | 'traceInfoMap'>;

/** 同名同类事件折叠 Tag 的展开键 */
export const sameFoldKey = (spanId: string) => `same:${spanId}`;

/** Action 关联子事件折叠 Tag 的展开键 */
export const childrenFoldKey = (spanId: string) => `children:${spanId}`;

/** 不参与「连续同类事件」合并的类型：View / Session 始终独占一行 */
const MERGE_EXCLUDED_TYPES = new Set(['view', 'session']);

const isValidNumber = (value: unknown) => value !== null && value !== undefined && Number.isFinite(Number(value));

const getAttributes = (record?: IRumTimelineRecord): Record<string, any> => record?.origin_data?.attributes ?? {};

const getSectionData = (record: IRumTimelineRecord | undefined, key: string) =>
  record?.sections?.find(section => section.key === key)?.data as Record<string, any> | undefined;

/** @description 按 span_id 索引节点详情 */
export function buildRecordMap(records: IRumTimelineRecord[] = []) {
  return new Map(records.map(record => [record.span_id, record]));
}

/**
 * @description 把一层子节点翻译成事件列表行：先按「连续同类事件」合并相邻项、按「Action 关联事件」收起子事件，
 * 再按展开状态决定折叠内容是否就地铺开。折叠项通过 Tag 展开，展开后的子事件按 depth 逐层缩进。
 */
export function buildTimelineItems(
  nodes: IRumTimelineNode[] | undefined,
  ctx: IRumTimelineBuildCtx,
  depth = 0
): IRumTimelineSpanVM[] {
  if (!nodes?.length) return [];
  const items: IRumTimelineSpanVM[] = [];
  let index = 0;
  while (index < nodes.length) {
    const node = nodes[index];
    const sameSiblings: IRumTimelineNode[] = [];
    if (ctx.collapseSameTypes) {
      let next = index + 1;
      while (next < nodes.length && isSameEvent(node, nodes[next], ctx.recordMap)) {
        sameSiblings.push(nodes[next]);
        next++;
      }
      index = next;
    } else {
      index++;
    }
    const children = node.children ?? [];
    const sameExpanded = ctx.expandedFolds.has(sameFoldKey(node.span_id));
    const childrenExpanded = ctx.expandedFolds.has(childrenFoldKey(node.span_id));
    /** 收起 Action 子事件时收进折叠 Tag；不收起时空铺平铺展示 */
    const foldChildren = ctx.collapseActionChildren && !!children.length;
    const folds: IRumTimelineFoldTag[] = [];
    if (foldChildren) {
      folds.push({
        kind: 'children',
        count: children.length,
        errorCount: children.filter(child => isTimelineError(ctx.recordMap.get(child.span_id))).length,
        expanded: childrenExpanded,
      });
    }
    if (sameSiblings.length) {
      folds.push({
        kind: 'same',
        count: sameSiblings.length,
        errorCount: sameSiblings.filter(sibling => isTimelineError(ctx.recordMap.get(sibling.span_id))).length,
        expanded: sameExpanded,
      });
    }
    const row = buildSpanVM(node, ctx, folds, depth);
    /** 同层展开的同类兄弟行：镜像 Tag 让每个兄弟行都带「收起」入口，点击统一收起组首行所辖整组 */
    const siblingRows: IRumTimelineSpanVM[] = [];
    if (sameExpanded) {
      const mirrorFold: IRumTimelineFoldTag = {
        kind: 'same',
        count: sameSiblings.length,
        errorCount: 0,
        expanded: true,
        groupSpanId: node.span_id,
      };
      for (const sibling of sameSiblings) {
        siblingRows.push({
          ...buildSpanVM(sibling, ctx, [], depth),
          folds: [{ ...mirrorFold }],
        });
      }
    }
    /** 折叠的同类兄弟与 Action 子事件就地铺开，直接复用同一套行渲染 */
    const childItems = (foldChildren ? childrenExpanded : !!children.length)
      ? buildTimelineItems(children, ctx, depth + 1)
      : [];
    /**
     * 仅第一级父行在其展开的子事件区间内吸顶：用 groupSize 标出父子连续区间，父行在该区间内粘性固定。
     * 子事件内联可见即成立（折叠 Tag 展开，或「Action 关联事件」折叠关闭时始终平铺）；
     * 同层展开的同类兄弟行会打断父子连续性，此时不分组。
     */
    if (depth === 0 && childItems.length && !siblingRows.length) {
      row.groupSize = 1 + childItems.length;
    }
    items.push(row, ...siblingRows, ...childItems);
  }
  return items;
}

/**
 * @description View 头部视图模型，取值口径见 timeline 接口协议 2.12.3
 * @param formatField 字段格式化函数，路由类型取 view_config 里的枚举别名
 */
export function buildViewVM(
  viewNode: IRumTimelineNode,
  recordMap: Map<string, IRumTimelineRecord>,
  currentSpanId: string,
  formatField: (fieldName: string, value: unknown) => string
): IRumTimelineViewVM {
  const record = recordMap.get(viewNode.span_id);
  const attributes = getAttributes(record);
  const children = viewNode.children ?? [];
  const keyInfo = getSectionData(record, SectionKeyEnum.KEY_INFO);
  /** 停留时长：key_info.duration 分组下发 { duration（微秒）, is_active } */
  const duration = keyInfo?.duration?.duration;
  /**
   * 页面活跃状态取自本页面自身的 key_info.duration.is_active，而非根级会话 status：
   * 同一会话里可能同时存在已关闭与仍活跃的页面，用会话 status 会误标每个页面。
   * 仅 true / false 有效，缺失或 null 表示生命周期未知，不展示状态标签。
   */
  const isActive = typeof keyInfo?.duration?.is_active === 'boolean' ? keyInfo.duration.is_active : undefined;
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
    isActive,
    timeText: formatViewTime(record?.origin_data),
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
    errorCount: countSubtree(children, recordMap, item => isTimelineError(item)),
    durationText: isValidNumber(duration) ? formatUnitValue(Number(duration), 'us') : '',
  };
}

/** @description 收集全部折叠组的展开键，筛选生效时用于就地铺开所有命中项 */
export function collectAllFoldKeys(nodes: IRumTimelineNode[] = [], ctx: IRumTimelineFoldCtx): string[] {
  return collectFoldGroups(nodes, ctx).map(group => group.key);
}

/**
 * @description 收集当前 Span 所在折叠组的展开键：当前 Span 被合并进同类折叠或收进 Action 子事件时，
 * 默认展开所在组，保证进入详情后当前行可见。
 */
export function collectCurrentFoldKeys(nodes: IRumTimelineNode[] = [], ctx: IRumTimelineFoldCtx): string[] {
  return collectFoldKeysForSpan(nodes, ctx, ctx.currentSpanId);
}

/**
 * @description 收集指定 span_id 所在折叠组的展开键：该 span 被合并进同类折叠或收进 Action 子事件时，
 * 展开所在组即可让其行可见。
 */
export function collectFoldKeysForSpan(
  nodes: IRumTimelineNode[] = [],
  ctx: IRumTimelineFoldCtx,
  spanId: string
): string[] {
  if (!spanId) return [];
  return collectFoldGroups(nodes, ctx).reduce<string[]>((keys, group) => {
    if (group.members.includes(spanId)) {
      keys.push(group.key);
    }
    return keys;
  }, []);
}

/**
 * @description 收集任一命中 span_id 所在折叠组的展开键：搜索命中项被合并进同类折叠或收进 Action 子事件时，
 * 展开所在组保证命中行可见（高亮不过滤，未命中的组保持用户设置）。
 */
export function collectMatchFoldKeys(nodes: IRumTimelineNode[] = [], ctx: IRumTimelineFoldCtx): string[] {
  return collectFoldGroups(nodes, ctx).reduce<string[]>((keys, group) => {
    if (group.members.some(member => ctx.matchSpanIds.has(member))) {
      keys.push(group.key);
    }
    return keys;
  }, []);
}

/**
 * @description 按事件列表的渲染顺序收集命中 span_id：与 `buildTimelineItems` 的行序一致
 * （同层锚点行 → 同类兄弟 → 递归子事件），且始终下钻折叠组，不受 `expandedFolds` 影响。
 *
 * 这样 `n / total` 与翻页定位覆盖全部命中行（含仍收起的折叠成员），不会因用户手动收起命中组而丢失。
 * 顶层 View 由调用方按渲染范围排除，不在此收集。
 */
export function collectOrderedMatchIds(nodes: IRumTimelineNode[] = [], ctx: IRumTimelineFoldCtx): string[] {
  const ordered: string[] = [];
  const seen = new Set<string>();
  const push = (spanId: string) => {
    if (!ctx.matchSpanIds.has(spanId) || seen.has(spanId)) return;
    seen.add(spanId);
    ordered.push(spanId);
  };
  const walk = (list: IRumTimelineNode[]) => {
    let index = 0;
    while (index < list.length) {
      const node = list[index];
      const sameSiblings: IRumTimelineNode[] = [];
      if (ctx.collapseSameTypes) {
        let next = index + 1;
        while (next < list.length && isSameEvent(node, list[next], ctx.recordMap)) {
          sameSiblings.push(list[next]);
          next++;
        }
        index = next;
      } else {
        index++;
      }
      push(node.span_id);
      for (const sibling of sameSiblings) push(sibling.span_id);
      walk(node.children ?? []);
    }
  };
  walk(nodes);
  return ordered;
}

/**
 * @description 按 span_id 去重节点树，保留首次出现的节点
 *
 * timeline 的 `tree` 是关联图而非严格树：携带 `attributes.action.ids` 的 Resource / Error / Long Task 会挂到每个命中的 Action 下，
 * 同一 `span_id` 因此可能出现在多个父节点下。事件列表按 `tree` 展开时须保证每个 Span 只出现一次（子事件归属其首个命中的 Action），
 * 否则「定位当前」等按 span_id 匹配的标识会命中多行。
 */
export function dedupeTreeNodes(nodes: IRumTimelineNode[] = []): IRumTimelineNode[] {
  const visited = new Set<string>();
  const walk = (list: IRumTimelineNode[]): IRumTimelineNode[] => {
    const result: IRumTimelineNode[] = [];
    for (const node of list) {
      if (visited.has(node.span_id)) continue;
      visited.add(node.span_id);
      /** Action 是否「单独成行」须按接口树判定：去重会把后挂载 Action 的重复子节点清空，不能只看去重后的 children */
      const hadChildren = !!node.children?.length;
      result.push({ ...node, hadChildren, children: walk(node.children ?? []) });
    }
    return result;
  };
  return walk(nodes);
}

/** @description 判断一条记录是否表达错误：错误类型、error 标记或 status.code 为 2（口径同 2.12.4） */
export function isTimelineError(record?: IRumTimelineRecord): boolean {
  const attributes = getAttributes(record);
  return (
    String(attributes.span_type ?? '') === 'error' ||
    attributes.error === true ||
    record?.origin_data?.status?.code === 2
  );
}

/**
 * @description 按排序态重排顶层节点：与 `buildTimelineItems` 的顶层行序一致（排序键缺失排末尾、等值稳定），
 * 供命中项翻页定位按当前展示顺序收集时使用。
 */
export function sortTopLevelNodes(
  nodes: IRumTimelineNode[],
  field: RumTimelineSortFieldType,
  order: RumSortOrder,
  recordMap: Map<string, IRumTimelineRecord>
): IRumTimelineNode[] {
  if (!field || !order) return nodes;
  const key = SORT_KEY_MAP[field];
  const direction = order === 'asc' ? 1 : -1;
  return nodes
    .map((node, index) => ({ node, index }))
    .sort((a, b) => {
      const diff = compareSortValue(
        buildSortKeys(recordMap.get(a.node.span_id))[key],
        buildSortKeys(recordMap.get(b.node.span_id))[key],
        direction
      );
      return diff === 0 ? a.index - b.index : diff;
    })
    .map(entry => entry.node);
}

/** 构造事件名称后的灰色徽章，口径同 timeline 接口协议 2.12.4 徽章表 */
function buildChips(spanType: string, record?: IRumTimelineRecord): { label: string; tone: RumTimelineTagToneType }[] {
  const attributes = getAttributes(record);
  const chips: { label: string; tone: RumTimelineTagToneType }[] = [];
  const gray = RumTimelineTagToneEnum.GRAY;
  const isRequest = TIMELINE_REQUEST_RESOURCE_TYPES.has(String(attributes['resource.type'] ?? ''));
  switch (spanType) {
    case 'resource': {
      const resourceType = attributes['resource.type'];
      if (resourceType) chips.push({ label: String(resourceType), tone: gray });
      if (isRequest && attributes['http.request.method'])
        chips.push({ label: String(attributes['http.request.method']), tone: gray });
      if (isRequest && attributes['http.response.status_code'] !== undefined)
        chips.push({ label: String(attributes['http.response.status_code']), tone: gray });
      break;
    }
    case 'action': {
      /** click 的「操作元素」已并入事件名称展示（见 buildSpanVM），不再重复渲染灰色 click 徽章 */
      const actionType = String(attributes['action.type'] ?? '');
      if (actionType && actionType !== 'click') chips.push({ label: actionType, tone: gray });
      if (attributes['action.target.tag']) chips.push({ label: `<${attributes['action.target.tag']}>`, tone: gray });
      const frustration = String(attributes['action.frustration.type'] ?? '');
      if (frustration)
        chips.push({
          label: TIMELINE_ACTION_FRUSTRATION_ALIAS[frustration] ?? frustration,
          tone: RumTimelineTagToneEnum.WARNING,
        });
      break;
    }
    case 'long_task': {
      const entryType = String(attributes['long_task.entry_type'] ?? '');
      if (entryType)
        chips.push({ label: TIMELINE_LONG_TASK_ALIAS[entryType] ?? entryType, tone: RumTimelineTagToneEnum.WARNING });
      break;
    }
    case 'error': {
      const exceptionType = String(
        getSectionData(record, SectionKeyEnum.KEY_INFO)?.error_type?.['events.attributes.exception.type'] ?? ''
      );
      if (exceptionType) chips.push({ label: exceptionType, tone: RumTimelineTagToneEnum.DANGER });
      break;
    }
    default: {
      /** Custom 等类型 status.code 为 2 时展示「失败」 */
      if (record?.origin_data?.status?.code === 2)
        chips.push({ label: window.i18n.t('失败'), tone: RumTimelineTagToneEnum.DANGER });
      break;
    }
  }
  return chips;
}

/**
 * @description 构造「补充信息」列段：单一 KV 只展示值、多组 KV 完整展示 Key Value，口径同 2.12.4「补充信息」表。
 * Action 的目标元素 Selector、Long Task 的脚本列表为可悬浮展开的交互段，悬浮时打开对应面板。
 */
function buildSupplement(spanType: string, record?: IRumTimelineRecord): IRumTimelineSupplementSegment[] {
  const attributes = getAttributes(record);
  switch (spanType) {
    case 'resource': {
      const url = attributes['url.full'] ?? attributes['resource.url'] ?? '';
      return url ? [{ text: String(url) }] : [];
    }
    case 'action': {
      const selector = String(attributes['action.target.selector'] ?? '');
      if (!selector) return [];
      const path = Array.isArray(attributes['action.target.path']) ? attributes['action.target.path'] : [];
      /** Selector 与 DOM 层级数同属一个悬浮目标，整段悬浮打开 Selector 面板 */
      const text = path.length > 1 ? `${selector} +${path.length - 1}` : selector;
      return [{ text, panel: { kind: 'selector', selector, path } }];
    }
    case 'error': {
      const segments: IRumTimelineSupplementSegment[] = [];
      const filepath = String(attributes['code.filepath'] ?? '');
      const lineno = attributes['code.lineno'];
      const column = attributes['code.column'];
      const position = filepath
        ? `${filepath}${lineno !== undefined ? `:${lineno}` : ''}${column !== undefined ? `:${column}` : ''}`
        : '';
      if (position) segments.push({ label: window.i18n.t('位置'), text: position });
      const source = String(attributes['error.source'] ?? '');
      if (source) segments.push({ label: window.i18n.t('来源'), text: source });
      return segments;
    }
    case 'long_task': {
      const segments: IRumTimelineSupplementSegment[] = [];
      const blocking = attributes['long_task.blocking_duration'];
      if (isValidNumber(blocking))
        segments.push({ label: window.i18n.t('阻塞'), text: formatUnitValue(Number(blocking), 'ms') });
      segments.push(...buildScriptSegments(record));
      return segments;
    }
    case 'custom': {
      const message = String(record?.origin_data?.status?.message ?? '');
      return message ? [{ text: message }] : [];
    }
    default:
      return [];
  }
}

/**
 * 构造事件名称：click 类型的 Action 将「操作元素」以尖括号追加在名称后，与设计稿 click <查询> 一致。
 * 操作元素单独返回，供渲染层对 <操作元素> 内容单独做省略联动；非 click 或无操作元素时为空串。
 */
function buildTitle(
  spanType: string,
  origin: Record<string, any>,
  node: IRumTimelineNode
): { target: string; title: string } {
  const attributes: Record<string, any> = origin.attributes ?? {};
  const base = origin.span_name || node.span_id;
  if (spanType === 'action' && String(attributes['action.type'] ?? '') === 'click') {
    const targetName = String(attributes['action.target.name'] ?? '').trim();
    if (targetName) return { title: base, target: targetName };
  }
  return { title: base, target: '' };
}

/**
 * @description 遍历节点树收集折叠组：同名同类事件合并组与 Action 关联子事件组，供默认展开判断复用
 * @returns 每个折叠组的展开键与成员 span_id
 */
function collectFoldGroups(nodes: IRumTimelineNode[], ctx: IRumTimelineFoldCtx): { key: string; members: string[] }[] {
  const groups: { key: string; members: string[] }[] = [];
  const walk = (list: IRumTimelineNode[]) => {
    let index = 0;
    while (index < list.length) {
      const node = list[index];
      const sameSiblings: IRumTimelineNode[] = [];
      if (ctx.collapseSameTypes) {
        let next = index + 1;
        while (next < list.length && isSameEvent(node, list[next], ctx.recordMap)) {
          sameSiblings.push(list[next]);
          next++;
        }
        index = next;
      } else {
        index++;
      }
      if (sameSiblings.length) {
        groups.push({ key: sameFoldKey(node.span_id), members: sameSiblings.map(sibling => sibling.span_id) });
      }
      const childNodes = node.children ?? [];
      /** 折叠键是否登记受「Action 关联事件」开关控制；子树遍历始终进行，保证子层「连续同类事件」折叠也被收集 */
      if (ctx.collapseActionChildren && childNodes.length) {
        groups.push({ key: childrenFoldKey(node.span_id), members: childNodes.map(child => child.span_id) });
      }
      if (childNodes.length) walk(childNodes);
    }
  };
  walk(nodes);
  return groups;
}

/** 视口尺寸文本，宽高任一缺失时返回空串 */
function formatViewport(attributes: Record<string, any>): string {
  const width = attributes['browser.viewport.width'];
  const height = attributes['browser.viewport.height'];
  if (!isValidNumber(width) || !isValidNumber(height)) return '';
  return `${Math.round(Number(width))} × ${Math.round(Number(height))}`;
}

/** @description View 开始时间，HH:mm:ss.SSS；接口时间以微秒存储，缺失时返回 -- */
function formatViewTime(originData?: Record<string, any>): string {
  const time = originData?.start_time;
  /** 微秒时间戳量级在 1e15 以上，秒 / 毫秒级的值无法还原日期，直接置空 */
  if (!isValidNumber(time) || Number(time) < 1e15) return '--';
  return dayjs.tz(Number(time) / 1000).format('HH:mm:ss.SSS');
}

/** @description 页面地址去掉协议与域名，保留路径、查询与 hash；用于头部展示与复制 */
function formatViewUrl(attributes: Record<string, any>): string {
  const url = String(attributes['view.url'] ?? '');
  return url.replace(/^https?:\/\/[^/]+/i, '');
}

/**
 * @description 判断两个相邻节点是否可合并为「连续同类事件」，口径同 timeline 接口协议 2.12.3「3）折叠、计数与筛选」
 *
 * - Action：仅有子节点的 Action 需单独成行，`children` 缺省或为 `[]` 时才参与合并，组内 `span_name` 可不同；
 *   是否「有子节点」按接口树口径（`hadChildren`），避免去重清空后挂载 Action 的子节点后误判为可合并；
 * - Fetch 静态资源：`resource.type = fetch` 且 URL 命中静态资源后缀时仅按 `resource.type` 合并，`span_name` 可不同；
 * - 请求 Resource：`resource.type` 为 `xhr` 或未命中静态资源后缀的 `fetch` 时须与 `span_name` 同时相同；
 * - 静态 Resource：其余 Resource 仅按 `resource.type` 合并；
 * - 其他 Span：其余类型按 `span_name` 合并。
 */
function isSameEvent(a: IRumTimelineNode, b: IRumTimelineNode, recordMap: Map<string, IRumTimelineRecord>): boolean {
  const attrA = getAttributes(recordMap.get(a.span_id));
  const attrB = getAttributes(recordMap.get(b.span_id));
  const type = String(attrA.span_type ?? '');
  if (MERGE_EXCLUDED_TYPES.has(type) || type !== String(attrB.span_type ?? '')) return false;
  /** 有子节点的 Action 单独成行，前后分别分组，不参与合并 */
  if (type === 'action') {
    const hasChildren = (node: IRumTimelineNode) => node.hadChildren === true || !!node.children?.length;
    return !(hasChildren(a) || hasChildren(b));
  }
  const spanNameA = String(recordMap.get(a.span_id)?.origin_data?.span_name ?? '');
  const spanNameB = String(recordMap.get(b.span_id)?.origin_data?.span_name ?? '');
  const resourceTypeA = String(attrA['resource.type'] ?? '');
  if (type === 'resource') {
    if (resourceTypeA !== String(attrB['resource.type'] ?? '')) return false;
    const staticFetchA = resourceTypeA === 'fetch' && isStaticFetchResource(attrA);
    const staticFetchB = resourceTypeA === 'fetch' && isStaticFetchResource(attrB);
    /** Fetch 静态资源仅按 resource.type 合并，span_name 可不同 */
    if (staticFetchA && staticFetchB) return true;
    /** Fetch 静态资源与请求 Resource 属不同类别，即便 span_name 相同也不合并 */
    if (staticFetchA !== staticFetchB) return false;
    /** 请求 Resource（xhr 或未命中静态后缀的 fetch）须同时相同 resource.type 与 span_name */
    if (TIMELINE_REQUEST_RESOURCE_TYPES.has(resourceTypeA)) return spanNameA === spanNameB;
    /** 其余静态 Resource 仅按 resource.type 合并 */
    return true;
  }
  return spanNameA === spanNameB;
}

/**
 * @description fetch 请求是否命中静态资源后缀（口径同 timeline 接口协议 2.12.3）：
 * 取 `attributes.url.full` 路径最后一段的扩展名，忽略大小写、查询参数和片段；URL 缺失、无后缀时按普通请求处理。
 */
function isStaticFetchResource(attributes: Record<string, any>): boolean {
  const url = String(attributes['url.full'] ?? '');
  const lastSegment = url.split(/[?#]/)[0].split('/').pop() ?? '';
  const dotIndex = lastSegment.lastIndexOf('.');
  if (dotIndex < 0) return false;
  return TIMELINE_STATIC_RESOURCE_EXTENSIONS.has(lastSegment.slice(dotIndex + 1).toLowerCase());
}

/** 脚本耗时（毫秒），缺失或非数值时为 null */
const getScriptDuration = (event: any): null | number => {
  const duration = event?.attributes?.['long_task.script.duration'];
  return isValidNumber(duration) ? Number(duration) : null;
};

/** @description 逐条事件配对脚本 URL 与耗时，取末段文件名；无有效 source_url 的事件跳过 */
function buildScriptList(record?: IRumTimelineRecord): { duration: null | number; name: string }[] {
  const events = record?.origin_data?.events;
  if (!Array.isArray(events)) return [];
  return events
    .map(event => {
      const sourceUrl = String(event?.attributes?.['long_task.script.source_url'] ?? '');
      if (!sourceUrl) return null;
      return { name: sourceUrl.split('/').pop() || sourceUrl, duration: getScriptDuration(event) };
    })
    .filter((script): script is { duration: null | number; name: string } => script !== null);
}

/**
 * @description 构造长任务的脚本补充信息段：「脚本耗时 <总耗时>」聚合段 + 「脚本 <首个文件名> +N」折叠段，
 * 两段都悬浮打开脚本列表面板；总耗时为各条已上报耗时之和，无脚本时返回空数组。
 */
function buildScriptSegments(record?: IRumTimelineRecord): IRumTimelineSupplementSegment[] {
  const list = buildScriptList(record);
  if (!list.length) return [];
  const total = list.reduce((sum, script) => sum + (script.duration ?? 0), 0);
  const scripts: IRumTimelineScript[] = list.map(script => ({
    name: script.name,
    duration: script.duration === null ? '--' : formatUnitValue(script.duration, 'ms'),
  }));
  const [first, ...rest] = scripts;
  const panel: IRumTimelineSupplementPanel = { kind: 'script', scripts };
  return [
    { label: window.i18n.t('脚本耗时'), text: formatUnitValue(total, 'ms'), panel },
    { label: window.i18n.t('脚本'), text: rest.length ? `${first.name} +${rest.length}` : first.name, panel },
  ];
}

/** 资源大小文本（字节自适应换算），非 Resource 或缺失时返回 -- */
function buildSizeText(spanType: string, record?: IRumTimelineRecord): string {
  if (spanType !== 'resource') return '--';
  const size = getAttributes(record)['resource.size'];
  return isValidNumber(size) ? formatUnitValue(Number(size), 'bytes') : '--';
}

/** 「资源大小」列排序键：resource.size（字节），非 Resource 或缺失时为 null */
function buildSortSize(spanType: string, record?: IRumTimelineRecord): null | number {
  if (spanType !== 'resource') return null;
  const size = getAttributes(record)['resource.size'];
  return isValidNumber(size) ? Number(size) : null;
}

/** 可排序列字段 → 行上的排序键 */
const SORT_KEY_MAP: Record<Exclude<RumTimelineSortFieldType, ''>, 'sortDuration' | 'sortSize' | 'sortStartTime'> = {
  time: 'sortStartTime',
  size: 'sortSize',
  duration: 'sortDuration',
};

/**
 * @description 按排序态重排事件列表行：只对顶层行（depth = 0）成组重排，子事件跟随父行，
 * 保持缩进引导线与吸顶分组的父子连续关系；排序键缺失值统一排末尾，等值按原始顺序稳定排列。
 */
export function sortTimelineItems(
  items: IRumTimelineSpanVM[],
  field: RumTimelineSortFieldType,
  order: RumSortOrder
): IRumTimelineSpanVM[] {
  if (!field || !order) return items;
  const key = SORT_KEY_MAP[field];
  const direction = order === 'asc' ? 1 : -1;
  /** 收集每条顶层行及其后续的子事件行，作为一个整体参与排序 */
  const groups: IRumTimelineSpanVM[][] = [];
  for (const item of items) {
    if (item.depth === 0 || !groups.length) {
      groups.push([item]);
    } else {
      groups[groups.length - 1].push(item);
    }
  }
  return groups
    .map((group, index) => ({ group, index }))
    .sort((a, b) => {
      const diff = compareSortValue(a.group[0][key], b.group[0][key], direction);
      return diff === 0 ? a.index - b.index : diff;
    })
    .flatMap(entry => entry.group);
}

/** 行 / 节点的三个排序键：与展示文本同源，非法或缺失为 null（缺失值统一排末尾） */
function buildSortKeys(record?: IRumTimelineRecord): {
  sortDuration: null | number;
  sortSize: null | number;
  sortStartTime: null | number;
} {
  const origin = record?.origin_data ?? {};
  const spanType = String(getAttributes(record).span_type ?? '');
  return {
    sortStartTime: isValidNumber(origin.start_time) ? Number(origin.start_time) : null,
    sortDuration: isValidNumber(origin.elapsed_time) ? Number(origin.elapsed_time) : null,
    sortSize: buildSortSize(spanType, record),
  };
}

function buildSpanVM(
  node: IRumTimelineNode,
  ctx: IRumTimelineBuildCtx,
  folds: IRumTimelineFoldTag[],
  depth: number
): IRumTimelineSpanVM {
  const record = ctx.recordMap.get(node.span_id);
  const origin = record?.origin_data ?? {};
  const attributes: Record<string, unknown> = origin.attributes ?? {};
  const spanType = String(attributes.span_type ?? '');
  const meta = SPAN_TYPE_META[spanType];
  const error = isTimelineError(record);
  const isCurrent = node.span_id === ctx.currentSpanId;
  /** 原始关联的 trace_id 与检索结果分开：先渲染行，检索到所属应用后才展示入口 */
  const traceId = String(origin.links?.[0]?.trace_id ?? '');
  const { title, target: titleTarget } = buildTitle(spanType, origin, node);
  return {
    spanId: node.span_id,
    spanType,
    title,
    titleTarget,
    /** 开始时间以微秒存储，按毫秒交给 dayjs，展示到毫秒 */
    timeText: isValidNumber(origin.start_time)
      ? dayjs.tz(Number(origin.start_time) / 1000).format('HH:mm:ss.SSS')
      : '--',
    durationText: isValidNumber(origin.elapsed_time) ? formatUnitValue(Number(origin.elapsed_time), 'us') : '--',
    icon: meta?.icon || '',
    error,
    depth,
    chips: buildChips(spanType, record),
    folds,
    supplement: buildSupplement(spanType, record),
    sizeText: buildSizeText(spanType, record),
    /** 与展示文本同源的原始数值，供表头按「时间」「资源大小」「耗时」排序；缺失为 null 排到末尾 */
    ...buildSortKeys(record),
    traceId,
    trace: ctx.traceInfoMap.get(traceId),
    isCurrent,
    isMatch: ctx.matchSpanIds.has(node.span_id),
  };
}

/**
 * @description 按固定顺序构造 View 头部的指标列表，口径与列表侧 vital 卡片一致
 *
 * 缺失的指标保留占位，保证不同 View 卡片的指标位置对齐；占位同样带上指标说明，
 * 与有值时一致展示点线下划与 hover 说明窗。
 */
function buildVitalMetricsVM(data?: Record<string, any>): IRumTimelineVitalVM[] {
  return TIMELINE_VITAL_ORDER.map(key => {
    const vital = data?.[key];
    const rawValue = vital?.['attributes.vital.value'];
    if (!vital || !isValidNumber(rawValue)) {
      return {
        key,
        label: key.toUpperCase(),
        valueText: '--',
        color: VITAL_PLACEHOLDER_COLOR,
        hover: vital?.hover,
      };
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

/** 比较两个排序键：缺失值（null）统一排到末尾，与方向无关；其余按 direction（1 升序 / -1 降序）比较 */
function compareSortValue(av: null | number, bv: null | number, direction: number): number {
  if (av === null && bv === null) return 0;
  if (av === null) return 1;
  if (bv === null) return -1;
  return (av - bv) * direction;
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
