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
import { RumModeEnum } from '../../constants';
import { formatUnitValue } from '../../utils';
import {
  ERROR_STACK_ROW_KEY,
  EXCEPTION_STACKTRACE_FIELD,
  RUM_EVENT_NAME_EXCEPTION,
  RUM_EVENT_NAME_LONG_TASK_SCRIPT,
  RumCardToneEnum,
  RumSectionTypeEnum,
  RumTimelineFilterCategoryEnum,
  SectionKeyEnum,
} from '../constants';
import { getActionRelated, getErrorRelated, getLongTaskRelated, getViewRelated } from '../services';
import { RumActionRelatedSpanTypeEnum } from '../typings/related';
import { EMPTY_TEXT, formatCount } from './card-registry';

import type { IRumFilter, IRumTimeRange, RumModeType } from '../../typings';
import type {
  IRumCardResolveCtx,
  IRumDetailContext,
  IRumKeyInfoRowVM,
  IRumRecordDetail,
  IRumRelatedData,
  IRumScriptRowVM,
  IRumSparklinePoint,
  IRumSummaryCardVM,
  RumActionRelatedSpanType,
  RumSectionType,
  RumTimelineFilterCategoryType,
} from '../typings';

const t = (text: string) => window.i18n.t(text) as string;

/** 额外卡片的构造器，返回 null 表示不渲染该卡片 */
export type IRumExtraCardBuilder = (ctx: IRumCardResolveCtx) => null | Omit<IRumSummaryCardVM, 'key'>;

/**
 * span 类型的详情扩展配置。
 * 新增类型时在 SPAN_TYPE_DETAIL_CONFIG 里补一条即可，composables 与渲染组件均无需改动。
 */
export interface IRumSpanTypeDetailConfig {
  /** 追加到指定区块尾部的卡片，key 为区块标识 */
  extraCards?: Record<string, IRumExtraCardBuilder[]>;
  /** 追加到指定键值行区块尾部的行，key 为区块标识 */
  extraKeyInfoRows?: Record<string, (ctx: IRumCardResolveCtx) => IRumKeyInfoRowVM[]>;
  /** 追加在接口区块之后的前端扩展区块 */
  extraSections?: IRumExtraSection[];
  /**
   * 前端不展示的接口区块标识（信息已由扩展区块或键值行覆盖）。
   * 传数组时对所有情况生效；传谓词时按上下文（如资源类型）动态给出隐藏集合。
   */
  hiddenSections?: ((ctx: IRumCardResolveCtx) => string[]) | string[];
  /** 覆盖指定区块的标题，key 为区块标识；返回空串时沿用 SECTION_TITLE_MAP 的兜底 */
  sectionTitles?: Record<string, (ctx: IRumCardResolveCtx) => string>;
  /** 关联数据加载器，结果注入卡片推导上下文的 related */
  loadRelated?: (
    context: IRumDetailContext,
    mode: RumModeType,
    detail: IRumRecordDetail,
    timeRange: IRumTimeRange
  ) => Promise<IRumRelatedData | null>;
}

/** 接口未覆盖、由前端按 span 类型补充的区块 */
interface IRumExtraSection {
  /** summary_cards 区块的卡片构造器 */
  cards?: IRumExtraCardBuilder[];
  key: string;
  type: RumSectionType;
  /** key_value_list 区块的行构造器 */
  keyValues?: (ctx: IRumCardResolveCtx) => Array<{ label: string; value: string }>;
  /** script_table 区块的行构造器 */
  scriptRows?: (ctx: IRumCardResolveCtx) => IRumScriptRowVM[];
}

/**
 * 计数类卡片：传了 onClick 的卡片有值时以可点击样式呈现（主值下划线 + 手型光标），
 * 0 或缺失时退化为普通文本且不可点击；clickableWhenEmpty 用于 Action「关联计数」这类
 * 无论计数是否为 0 都需要点击定位的卡片（主值始终带下划线可点击）；
 * keepTone 用于纯展示计数卡，保留声明的主值配色；
 * skeleton 用于关联接口较慢、需在加载期展示主值骨架条的卡片（标题保留，仅主值区占位）。
 * @param onClick 点击处理，通过 ctx.handlers 使用抽屉的交互能力
 */
const countCard =
  (
    config: Omit<IRumSummaryCardVM, 'key' | 'value'>,
    relatedKey: keyof IRumRelatedData,
    onClick?: (ctx: IRumCardResolveCtx) => void,
    options?: { clickableWhenEmpty?: boolean; keepTone?: boolean; skeleton?: boolean }
  ): IRumExtraCardBuilder =>
  ctx => {
    const count = Number(ctx.related[relatedKey] ?? Number.NaN);
    const hasValue = Number.isFinite(count);
    const clickable = !!onClick && (options?.clickableWhenEmpty || (hasValue && count > 0));
    const click = clickable && onClick ? () => onClick(ctx) : undefined;
    /** 骨架态只在数据未就绪且仍加载时生效，返回后即使为空也切回占位值展示 */
    const loading = !!options?.skeleton && ctx.relatedLoading && !hasValue;
    return {
      ...config,
      loading,
      value: hasValue ? formatCount(count) : EMPTY_TEXT,
      tone: options?.keepTone
        ? config.tone
        : clickable
          ? (config.tone ?? RumCardToneEnum.LINK)
          : RumCardToneEnum.DEFAULT,
      click,
    };
  };

/** 点击后切到「链路上下文」tab 并套用对应类别的快捷筛选 */
const switchTraceContext =
  (category: RumTimelineFilterCategoryType): ((ctx: IRumCardResolveCtx) => void) =>
  ctx =>
    ctx.handlers?.switchTraceContext(category);

/** Action「关联计数」卡片：点击后切到链路上下文，按当前 Action ID 关联的指定类型 Span 高亮定位 */
const locateRelatedCount =
  (spanType: RumActionRelatedSpanType): ((ctx: IRumCardResolveCtx) => void) =>
  ctx => {
    const actionId = String(ctx.related.targetActionId ?? '');
    if (!actionId) return;
    ctx.handlers?.locateRelatedCount?.(spanType, actionId);
  };

/** Error 来源缺失时按 window.error 的字段口径兜底（见接口协议 3.3 注 [1]） */
const DEFAULT_ERROR_SOURCE = 'window.error';

/** origin_data.attributes 内的字段前缀 */
const ATTRIBUTES_FIELD_PREFIX = 'attributes.';

/** 主 exception 事件内的字段前缀（落在 events.attributes.exception.*） */
const EVENTS_ATTRIBUTES_FIELD_PREFIX = 'events.attributes.';

/**
 * 各错误来源下用于定位「同一个错误」的匹配字段（对齐接口协议 3.3）；
 * attributes.* 取自 origin_data.attributes，events.attributes.exception.* 取自主 exception 事件。
 */
const ERROR_SOURCE_MATCH_FIELDS: Record<string, string[]> = {
  'window.error': [
    'attributes.code.filepath',
    'attributes.code.lineno',
    'attributes.code.column',
    'events.attributes.exception.type',
  ],
  resource: ['attributes.url.full'],
  csp: ['attributes.csp.effective_directive', 'attributes.csp.disposition', 'attributes.csp.blocked_uri'],
  blank_screen: ['attributes.view.url_template', 'attributes.blank_screen.reason'],
  unhandledrejection: ['events.attributes.exception.message', 'events.attributes.exception.type'],
  console: ['events.attributes.exception.message', 'events.attributes.exception.type'],
  custom: ['events.attributes.exception.message', 'events.attributes.exception.type'],
};

/**
 * Error「异常信息」追加的「堆栈信息」行：
 * 直接取 origin_data.events[] 中 name = exception 的事件，堆栈落在 attributes['exception.stacktrace']；
 * 未上报堆栈时隐藏入口。点击后展开原始数据面板 Events 块内的全部折叠分组并滚动过去。
 */
function buildErrorExtraRows(ctx: IRumCardResolveCtx): IRumKeyInfoRowVM[] {
  const stacktrace = pickEventsByName(ctx.originData, RUM_EVENT_NAME_EXCEPTION)
    .map(event => String(event?.attributes?.[EXCEPTION_STACKTRACE_FIELD] ?? ''))
    .find(value => !!value);
  if (!stacktrace) return [];
  return [
    {
      key: ERROR_STACK_ROW_KEY,
      label: `${t('堆栈信息')}：`,
      value: t('点击定位'),
      link: true,
      onClick: ctx.handlers?.locateErrorStack,
    },
  ];
}

/**
 * 从 Error 的 origin_data 还原「同一个错误」的过滤条件（接口协议 3.3）：
 * 按 attributes.error.source 选择匹配字段，来源存在时一并下发 error.source 的 equal 过滤；
 * 字段取值优先取 attributes.*，异常消息 / 类型取主 exception 事件；缺失时按 window.error 兜底。
 */
function buildErrorFilters(detail: IRumRecordDetail): IRumFilter[] {
  const attributes = (detail.origin_data?.attributes ?? {}) as Record<string, unknown>;
  const rawSource = attributes['error.source'];
  const source = rawSource === undefined || rawSource === null || rawSource === '' ? '' : String(rawSource);
  const matchFields = ERROR_SOURCE_MATCH_FIELDS[source] ?? ERROR_SOURCE_MATCH_FIELDS[DEFAULT_ERROR_SOURCE];
  const exceptionEvents = pickEventsByName(detail.origin_data, RUM_EVENT_NAME_EXCEPTION);

  /** 逐条扫描 exception 事件取首个非空值，等价于取主 exception 事件的该字段 */
  const readExceptionField = (field: string): unknown => {
    for (const event of exceptionEvents) {
      const value = event?.attributes?.[field];
      if (value !== undefined && value !== null && value !== '') return value;
    }
    return undefined;
  };

  const filters: IRumFilter[] = [];
  if (source) {
    filters.push({ key: 'attributes.error.source', operator: 'equal', value: [source] });
  }
  for (const field of matchFields) {
    const value = field.startsWith(EVENTS_ATTRIBUTES_FIELD_PREFIX)
      ? readExceptionField(field.slice(EVENTS_ATTRIBUTES_FIELD_PREFIX.length))
      : attributes[field.slice(ATTRIBUTES_FIELD_PREFIX.length)];
    if (value === undefined || value === null || value === '') continue;
    filters.push({ key: field, operator: 'equal', value: [String(value)] });
  }
  return filters;
}

/** XHR / Fetch 资源地址标题，其余静态资源展示「资源地址」（与设计稿两种类型一致） */
function buildResourceAddressTitle(ctx: IRumCardResolveCtx): string {
  const resourceType = String(ctx.originData?.attributes?.['resource.type'] ?? '').toLowerCase();
  const isXhrLike = resourceType === 'xhr' || resourceType === 'fetch';
  return isXhrLike ? t('请求地址') : t('资源地址');
}

/**
 * 从 origin_data.events 逐条提取 name = long_task.script 的事件，组装归因脚本表格的行。
 * 每个脚本事件对应一行，四个字段都从同一条事件内取，不从 source_url 解析；耗时缺失展示 --。
 */
function buildScriptRows(ctx: IRumCardResolveCtx): IRumScriptRowVM[] {
  return pickEventsByName(ctx.originData, RUM_EVENT_NAME_LONG_TASK_SCRIPT).map((event, index) => {
    const attributes = event?.attributes ?? {};
    const sourceUrl = String(attributes['long_task.script.source_url'] ?? '');
    const rawDuration = attributes['long_task.script.duration'];
    const hasDuration =
      rawDuration !== null && rawDuration !== undefined && rawDuration !== '' && Number.isFinite(Number(rawDuration));
    return {
      key: `${index}:${sourceUrl}`,
      sourceUrl,
      invoker: String(attributes['long_task.script.invoker'] ?? ''),
      position: String(attributes['long_task.script.source_char_position'] ?? ''),
      duration: hasDuration ? formatUnitValue(rawDuration, 'ms') : '',
    };
  });
}

/**
 * 从 origin_data.events 里按事件名取事件：堆栈与长任务脚本都逐字段取自同一条事件，
 * 不从 display 字段或 source_url 反解析。事件缺失时返回空数组。
 */
function pickEventsByName(
  originData: Record<string, unknown> | undefined,
  name: string
): Array<{ attributes?: Record<string, unknown> }> {
  const events = originData?.events;
  if (!Array.isArray(events)) return [];
  return events.filter(event => String(event?.name ?? '') === name);
}

export const SPAN_TYPE_DETAIL_CONFIG: Record<string, IRumSpanTypeDetailConfig> = {
  resource: {
    /**
     * Resource 详情按设计稿只有「请求地址」「请求时序 + 资源传输信息」两组内容：
     * 关键信息（Method / 总耗时 / HTTP 状态 / 响应大小 四张卡片）已由请求地址区块与资源传输信息面板覆盖，不再渲染；
     * 「资源详情」区块（资源类型 / 路径模板 / 协议 三张卡片）按设计稿对所有资源类型统一移除。
     */
    hiddenSections: [SectionKeyEnum.KEY_INFO, SectionKeyEnum.RESOURCE_INFO] as string[],
    /** 请求地址 / 资源地址标题按资源类型区分，XHR / Fetch 才有「请求地址」语义 */
    sectionTitles: {
      [SectionKeyEnum.KEY_INFO_LIST]: buildResourceAddressTitle,
    },
  },

  action: {
    /**
     * Action 详情按设计稿只有「操作信息」与「关联计数」两个区块：
     * 交互类型、目标元素已在操作信息的键值行里给出，关键信息区块不再重复渲染
     */
    hiddenSections: [SectionKeyEnum.KEY_INFO],
    extraSections: [
      {
        key: SectionKeyEnum.RELATED_COUNT,
        type: RumSectionTypeEnum.SUMMARY_CARDS,
        cards: [
          countCard(
            { label: t('资源数（同 ID 记录）'), tone: RumCardToneEnum.LINK, cardCls: 'related-count-card' },
            'resourceCount',
            locateRelatedCount(RumActionRelatedSpanTypeEnum.RESOURCE),
            { keepTone: true, clickableWhenEmpty: true }
          ),
          countCard(
            { label: t('异常数（同 ID 记录）'), tone: RumCardToneEnum.DANGER, cardCls: 'related-count-card' },
            'errorCount',
            locateRelatedCount(RumActionRelatedSpanTypeEnum.ERROR),
            { keepTone: true, clickableWhenEmpty: true }
          ),
          countCard(
            { label: t('长任务数量（同 ID 记录）'), tone: RumCardToneEnum.WARNING, cardCls: 'related-count-card' },
            'longTaskCount',
            locateRelatedCount(RumActionRelatedSpanTypeEnum.LONG_TASK),
            { keepTone: true, clickableWhenEmpty: true }
          ),
        ],
      },
    ],
    loadRelated: (context, mode, detail) => getActionRelated(context, mode, detail),
  },

  long_task: {
    /** 归因脚本取自 origin_data.events，关键信息区块的字段已在「长任务信息」键值行覆盖 */
    hiddenSections: [SectionKeyEnum.KEY_INFO],
    extraSections: [
      {
        key: SectionKeyEnum.SCRIPT,
        type: RumSectionTypeEnum.SCRIPT_TABLE,
        scriptRows: buildScriptRows,
      },
    ],
    loadRelated: (context, mode, detail) => {
      const keyInfo = detail.sections?.find(section => section.key === SectionKeyEnum.KEY_INFO);
      const data = (keyInfo?.data ?? {}) as Record<string, Record<string, unknown>>;
      const actionIds = (data.action?.['attributes.action.ids'] as string[]) ?? [];
      return getLongTaskRelated(context, mode, actionIds, detail);
    },
  },

  error: {
    /**
     * Error 详情按设计稿只有「异常信息」与「影响范围」两个区块：
     * 关键信息（错误类型 / 来源文件）已被头部徽标与「异常信息」行覆盖，不再渲染。
     */
    hiddenSections: [SectionKeyEnum.KEY_INFO],
    extraKeyInfoRows: {
      [SectionKeyEnum.KEY_INFO_LIST]: buildErrorExtraRows,
    },
    extraSections: [
      {
        key: SectionKeyEnum.IMPACT,
        type: RumSectionTypeEnum.SUMMARY_CARDS,
        cards: [
          countCard(
            { label: t('发生次数'), tone: RumCardToneEnum.LINK, cardCls: 'impact-card' },
            'occurrenceCount',
            undefined,
            {
              keepTone: true,
            }
          ),
          countCard(
            { label: t('影响用户数'), tone: RumCardToneEnum.WARNING, cardCls: 'impact-card' },
            'userCount',
            undefined,
            {
              keepTone: true,
            }
          ),
          countCard(
            { label: t('影响会话数'), tone: RumCardToneEnum.WARNING, cardCls: 'impact-card' },
            'sessionCount',
            undefined,
            {
              keepTone: true,
            }
          ),
          ctx => {
            /** 关联数据已是 { time, value } 结构，直接透传给 sparkline；无趋势数据时整张卡片不渲染 */
            const trend = (ctx.related.trend ?? []) as IRumSparklinePoint[];
            if (!trend.length) return null;
            return {
              label: t('24 小时趋势'),
              value: '',
              hint: t('每 1h 一桶'),
              sparkline: trend,
              cardCls: 'impact-card',
            };
          },
        ],
      },
      {
        key: SectionKeyEnum.VERSION,
        type: RumSectionTypeEnum.KEY_VALUE_LIST,
        keyValues: ctx => {
          const version = ctx.related.version as undefined | { current: string; first: string; note: string };
          if (!version) return [];
          return [
            { label: t('当前版本'), value: version.current },
            { label: t('首次出现版本'), value: version.first },
            { label: t('说明'), value: version.note },
          ];
        },
      },
    ],
    /** 影响面统计以 detail.origin_data 内的 Span end_time 为时间基准，详见 getErrorRelated */
    loadRelated: (context, mode, detail) => getErrorRelated(context, mode, buildErrorFilters(detail), detail),
  },

  session: {
    /**
     * Session 详情按设计稿只有「会话概况」一组卡片：
     * 接口以 key_info（summary_cards）一次性下发 duration 与 counts 两个分组，
     * 卡片描述符见 card-registry 的 session.key_info.*，区块编排见 section-transform-registry 的 buildSessionSections。
     */
    sectionTitles: {
      [SectionKeyEnum.KEY_INFO]: () => t('会话概况'),
    },
  },

  view: {
    extraCards: {
      [SectionKeyEnum.KEY_INFO]: [
        countCard(
          { label: t('请求'), tone: RumCardToneEnum.LINK, cardCls: 'view-card' },
          'resourceCount',
          switchTraceContext(RumTimelineFilterCategoryEnum.REQUEST),
          { skeleton: true }
        ),
        countCard(
          { label: t('错误'), tone: RumCardToneEnum.DANGER, cardCls: 'view-card' },
          'errorCount',
          switchTraceContext(RumTimelineFilterCategoryEnum.ERROR),
          { skeleton: true }
        ),
        countCard(
          { label: t('动作'), tone: RumCardToneEnum.LINK, cardCls: 'view-card' },
          'spanCount',
          switchTraceContext(RumTimelineFilterCategoryEnum.ACTION),
          { skeleton: true }
        ),
      ],
    },
    /** 三项计数都是「当前 View 下原始 Span」的统计，必须走 span 层级；传 view 会被后端限定 span_type=view 而恒为空 */
    loadRelated: (context, _mode, detail) => {
      return getViewRelated(context, RumModeEnum.SPAN, detail);
    },
  },
};

/** @description 取 span 类型的详情扩展配置，未登记的类型只渲染接口返回的区块 */
export function getSpanTypeDetailConfig(spanType: string): IRumSpanTypeDetailConfig {
  return SPAN_TYPE_DETAIL_CONFIG[spanType] ?? {};
}
