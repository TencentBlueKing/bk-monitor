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
import { computed, unref } from 'vue';
import type { MaybeRef } from 'vue';

import { formatUnitValue } from '../../utils';
import {
  ACTION_TARGET_SELECTOR_FIELD,
  CARDS_PER_ROW,
  KEY_INFO_COPY_FIELDS,
  KEY_INFO_MONO_FIELDS,
  KEY_INFO_MUTED_FIELDS,
  LONG_TASK_ACTION_IDS_FIELD,
  MILESTONES_KEY_MAP,
  RATING_FALLBACK_META,
  RATING_META,
  RESOURCE_TRANSFER_IMAGE_FIELDS,
  RumSectionTypeEnum,
  SECTION_TITLE_MAP,
  VITAL_METRIC_META,
  WATERFALL_BLOCK_COLORS,
  WATERFALL_MERGED_PHASES,
  WEBSOCKET_CONNECTION_ID_FIELD,
} from '../constants';
import { EMPTY_TEXT, getCardDescriptor, itemToCard } from '../registry/card-registry';
import { transformSections } from '../registry/section-transform-registry';
import { getSpanTypeDetailConfig } from '../registry/span-type-registry';
import { formatDuration } from '@/components/trace-view/utils/date';

import type { RumRatingType } from '../../typings/enum';
import type { IRumExtraCardBuilder } from '../registry/span-type-registry';
import type {
  IRumCardHandlers,
  IRumCardResolveCtx,
  IRumDetailItem,
  IRumDetailSection,
  IRumDetailSectionVM,
  IRumKeyInfoRowVM,
  IRumRatingBarData,
  IRumRatingBarVM,
  IRumRatingConfig,
  IRumRatingSegmentVM,
  IRumRecordDetail,
  IRumRelatedData,
  IRumSummaryCardVM,
  IRumTransferRowVM,
  IRumWaterfallData,
  IRumWaterfallGroupVM,
  IRumWaterfallVM,
} from '../typings';

const t = (text: string) => window.i18n.t(text) as string;

/** 紧凑格式化耗时：与卡片 / 标签展示口径一致，去掉 formatDuration 在双单位之间的空格 */
const formatCompactDuration = (duration: number, unit: string) =>
  formatDuration(Number(duration) || 0, '', 2, unit).replace(/ /g, '');

/**
 * @description 瀑布图区块：把绝对时序换算成百分比布局
 *
 * DNS / TCP / TLS 耗时为 0 时说明连接被复用，这三段合并成一条说明线而不单独占行。
 */
export function buildWaterfall(data: IRumWaterfallData, spanType: string): IRumWaterfallVM {
  const groups = data.groups || [];
  const unit = data.unit || 'us';
  const allPhases = groups.flatMap(group => group.phases || []);
  const total =
    data.total_duration || allPhases.reduce((max, phase) => Math.max(max, phase.start + phase.duration), 0) || 1;
  /** 本图取色池：按阶段集合洗牌，行按顺序取色以保证同图内颜色互不重复（色板 20 色，行数超出时循环复用） */
  const colorPool = shuffleWaterfallBlockColors(allPhases.map(phase => phase.key).join('|'));
  let colorIndex = 0;
  const groupVMs: IRumWaterfallGroupVM[] = groups.map((group, groupIndex) => {
    const mergedNames: string[] = [];
    const rows = (group.phases || [])
      .filter(phase => {
        const mergedName = WATERFALL_MERGED_PHASES[phase.key];
        if (mergedName && phase.duration <= 0) {
          mergedNames.push(mergedName);
          return false;
        }
        return true;
      })
      .map(phase => ({
        key: phase.key,
        hover: phase.hover,
        label: phase.alias || phase.key,
        durationText: formatCompactDuration(phase.duration, unit),
        startPercent: Math.min((phase.start / total) * 100, 100),
        durationPercent: Math.max(Math.min((phase.duration / total) * 100, 100), phase.duration > 0 ? 1 : 0),
        color: colorPool[colorIndex++ % colorPool.length],
      }));
    return { key: `${group.alias || 'group'}_${groupIndex}`, alias: group.alias, rows, mergedNames };
  });
  const rows = groupVMs.flatMap(group => group.rows);
  return {
    rows,
    groups: groupVMs,
    durationTotal: total,
    unit,
    behavior: spanType === 'view' ? 'complex' : 'simplicity',
    markers: (data.markers || []).map(marker => ({
      key: marker.key,
      hover: marker.hover,
      label: marker.field_name || marker.key,
      percent: Math.min((marker.value / total) * 100, 100),
      value: marker.value,
      color: RATING_META[matchRating(marker.value, marker['display.rating_config'])].color,
      valueText: formatCompactDuration(marker.value, unit),
    })),
    milestones: data.milestones
      ?.filter(item => item.value)
      .map(item => ({
        key: item.key,
        hover: item.hover,
        name: MILESTONES_KEY_MAP[item.key],
        value: formatCompactDuration(item.value, unit),
      })),
  };
}

/**
 * @description 按评级阈值配置匹配指标值的评级：value 不超过某个配置的上界（value ≦ config.value）时
 * 命中该配置的 rating，不带 value 的配置视为无上界兜底；配置为空时返回空串
 */
export function matchRating(value: number, ratingConfig: IRumRatingConfig[]): RumRatingType | string {
  if (!ratingConfig.length) return '';
  let hitRating = ratingConfig[ratingConfig.length - 1].rating;
  for (const config of ratingConfig) {
    if (config.value === undefined || value <= config.value) {
      hitRating = config.rating;
      break;
    }
  }
  return hitRating;
}

/**
 * @description 区块视图模型：接口区块归一化 + 按 span 类型注册的扩展卡片 / 扩展区块
 *
 * 渲染层只消费返回的 IRumDetailSectionVM[]，新增 span 类型或展示形态都不需要改这里。
 * @param handlers 抽屉交互能力，注入 ctx.handlers 供注册表产出可点击卡片的回调
 */
export function useDetailSections(
  detail: MaybeRef<IRumRecordDetail | null>,
  spanType: MaybeRef<string>,
  related: MaybeRef<IRumRelatedData>,
  baseCtx: MaybeRef<IRumCardResolveCtx>,
  relatedLoading: MaybeRef<boolean>,
  handlers: IRumCardHandlers
) {
  const sectionVMs = computed<IRumDetailSectionVM[]>(() => {
    const data = unref(detail);
    if (!data) return [];
    const type = unref(spanType);
    const isRelatedLoading = unref(relatedLoading);
    const ctx: IRumCardResolveCtx = {
      ...unref(baseCtx),
      handlers,
      originData: data.origin_data || {},
      related: unref(related),
      relatedLoading: isRelatedLoading,
    };
    const {
      extraCards = {},
      extraKeyInfoRows = {},
      extraSections = [],
      hiddenSections,
      sectionTitles = {},
    } = getSpanTypeDetailConfig(type);
    /** 静态数组直接使用；谓词形式按上下文（如资源类型）动态给出隐藏集合 */
    const hiddenSectionKeys = typeof hiddenSections === 'function' ? hiddenSections(ctx) : (hiddenSections ?? []);
    const buildExtraCards = (builders: IRumExtraCardBuilder[], keyPrefix: string) =>
      builders
        .map((build, index) => {
          const card = build(ctx);
          return card ? { ...card, key: `${keyPrefix}_${index}` } : null;
        })
        .filter(Boolean) as IRumSummaryCardVM[];

    const vms = (data?.sections || []).reduce((acc, section) => {
      /** 类型已声明的冗余区块直接跳过（如 Action 的关键信息，信息由操作信息行覆盖） */
      if (hiddenSectionKeys.includes(section.key)) return acc;
      const base: IRumDetailSectionVM = {
        key: section.key,
        type: section.type,
        /** 标题优先取 span 类型按资源类型等上下文动态给出的覆盖值 */
        title: sectionTitles[section.key]?.(ctx) || SECTION_TITLE_MAP[section.key] || '',
      };
      switch (section.type) {
        case RumSectionTypeEnum.SUMMARY_CARDS: {
          const cards = buildSummaryCards(section, type, ctx);
          /** 追加卡片依赖关联数据，未就绪时先展示占位值，不把整个区块挡在 loading 后面 */
          const extras = extraCards[section.key]
            ? buildExtraCards(extraCards[section.key], `${section.key}_extra`)
            : [];
          /** 分组与排序等按 span 类型的编排交给各类型区块组件，这里只产出逐行卡片 */
          acc.push({ ...base, cardRows: chunkCards([...cards, ...extras]) });
          break;
        }
        case RumSectionTypeEnum.WATERFALL: {
          const waterfallData = (section.data || { groups: [], unit: 'ms' }) as IRumWaterfallData;
          const waterfall = buildWaterfall(waterfallData, type);
          acc.push({
            ...base,
            waterfall,
            /** 资源传输信息面板仅在接口下发 resource_transfer 时渲染；image 类型按设计稿仅保留三项 */
            transferRows: buildTransferRows(waterfallData.resource_transfer, ctx),
            subTitle: waterfallData.total_duration
              ? `${t('总耗时')}：${formatCompactDuration(waterfallData.total_duration, waterfallData.unit || 'us')}`
              : '',
            spanType: type,
          });
          break;
        }
        case RumSectionTypeEnum.RATING_BAR:
          acc.push({ ...base, ratingBar: buildRatingBar(section.data as IRumRatingBarData) });
          break;
        case RumSectionTypeEnum.KEY_VALUE_LIST: {
          /** 接口下发的关键信息（items）走横向键值行；按 span 类型追加的扩展行在末尾补上 */
          const extraRows = extraKeyInfoRows[section.key]?.(ctx) ?? [];
          const rows = [...buildKeyInfoRows(section.items, ctx), ...extraRows];
          if (!rows.length) {
            acc.push(base);
            break;
          }
          acc.push({
            ...base,
            type: RumSectionTypeEnum.KEY_INFO_LIST,
            keyInfoRows: rows,
          });
          break;
        }
        default:
          acc.push(base);
      }
      return acc;
    }, [] as IRumDetailSectionVM[]);
    for (const extra of extraSections) {
      const base: IRumDetailSectionVM = {
        key: extra.key,
        type: extra.type,
        title: SECTION_TITLE_MAP[extra.key] || '',
        loading: isRelatedLoading,
      };
      /** 归因脚本取自 origin_data，不依赖关联数据，无脚本时直接不渲染 */
      if (extra.type === RumSectionTypeEnum.SCRIPT_TABLE) {
        const scriptRows = extra.scriptRows?.(ctx) ?? [];
        if (!scriptRows.length) continue;
        vms.push({ ...base, loading: false, scriptRows });
        continue;
      }
      if (extra.type === RumSectionTypeEnum.KEY_VALUE_LIST) {
        const keyValues = extra.keyValues?.(ctx) ?? [];
        if (!keyValues.length && !isRelatedLoading) continue;
        vms.push({ ...base, keyValues });
        continue;
      }
      const cards = extra.cards ? buildExtraCards(extra.cards, extra.key) : [];
      if (!cards.length && !isRelatedLoading) continue;
      vms.push({ ...base, cardRows: chunkCards(cards) });
    }

    /** 归一化后按 span 类型做区块级编排，返回的就是渲染层直接消费的最终视图模型 */
    return transformSections(type, vms);
  });

  return { sectionVMs };
}

/**
 * @description 关键信息横向键值行：把接口 key_info_list 的平铺字段项翻译成一行 label：value
 *
 * 标题取字段别名（display. 字段由后端给出 field_alias），取值优先取后端格式化别名，
 * 否则按字段元信息格式化；完整地址这类字段登记为等宽字体并提供复制。
 * 目标元素选择器额外带上悬浮面板数据，并标记为独占整行。
 */
function buildKeyInfoRows(items: IRumDetailSection['items'], ctx: IRumCardResolveCtx): IRumKeyInfoRowVM[] {
  /** 目标元素的 DOM 层级（从外到内），缺失时交由 SelectorPanel 按 selector 顶层拆分 */
  const rawTargetPath = ctx.originData?.attributes?.['action.target.path'];
  const targetPath = Array.isArray(rawTargetPath) ? rawTargetPath.map(value => String(value)) : [];
  return (items ?? []).map(item => {
    const value = item.alias ?? ctx.formatField(item.field_name, item.value);
    const isSelector = item.field_name === ACTION_TARGET_SELECTOR_FIELD;
    /** WebSocket 连接 ID：行内追加「查看连接记录」动作，切到链路上下文按连接 ID 过滤定位（见协议 3.5） */
    const isConnectionId = item.field_name === WEBSOCKET_CONNECTION_ID_FIELD;
    const locateConnectionRecords = ctx.handlers?.locateConnectionRecords;
    /** Long Task 关联操作 ID 列表：点击跳转链路上下文并高亮定位到关联 Action（见设计稿「关联操作」备注） */
    const isLongTaskAction = item.field_name === LONG_TASK_ACTION_IDS_FIELD;
    const locateRelatedAction = ctx.handlers?.locateRelatedAction;
    const actionIds = isLongTaskAction
      ? (Array.isArray(item.value) ? item.value : [item.value]).map(id => String(id ?? '')).filter(Boolean)
      : [];
    return {
      key: item.field_name,
      label: `${item.field_alias || ctx.getFieldAlias(item.field_name)}：`,
      value: value || '',
      mono: KEY_INFO_MONO_FIELDS.has(item.field_name),
      muted: KEY_INFO_MUTED_FIELDS.has(item.field_name),
      copy: KEY_INFO_COPY_FIELDS.has(item.field_name) && !!value,
      link: isLongTaskAction && !!value,
      onClick:
        isLongTaskAction && actionIds.length && locateRelatedAction ? () => locateRelatedAction(actionIds) : undefined,
      action:
        isConnectionId && value && locateConnectionRecords
          ? { label: t('查看连接记录'), onClick: () => locateConnectionRecords(String(item.value ?? value)) }
          : undefined,
      /** 选择器独占整行，悬浮展开完整 Selector 与 DOM 层级 */
      fullWidth: isSelector,
      panel: isSelector ? { selector: String(item.value ?? ''), path: targetPath } : undefined,
    };
  });
}

/**
 * @description 评级条区块：按 rating_config 的阈值切分等宽分段，并算出指标值在整条上的落点
 */
function buildRatingBar(data: IRumRatingBarData): IRumRatingBarVM {
  const metric = String(data['attributes.vital.metric'] || '').toLowerCase();
  const value = Number(data['attributes.vital.value'] ?? 0);
  const configs = data['display.rating_config'] || [];
  const meta = VITAL_METRIC_META[metric];
  const unit = meta?.unit ?? 'ms';
  /**
   * 数值展示口径与列表侧 vital 值列一致（span-scenario）：
   * lcp / fcp / inp / ttfb 为毫秒耗时，按 ms 自适应换算展示（如 2.5s、180ms）；
   * cls 为 0~1 的无量纲分数，原样展示，不拼时间单位
   */
  const formatValue = (num: number) => (unit ? formatUnitValue(num, unit) : String(num));
  const segments: IRumRatingSegmentVM[] = [];
  let thumbPercent = 0;
  /** 指标值可能恰好落在 0%，不能用 thumbPercent 自身判断是否已定位 */
  let thumbResolved = false;
  const hitRating = matchRating(value, configs);

  let lower = 0;
  for (const [index, config] of configs.entries()) {
    const ratingMeta = RATING_META[config.rating] || RATING_FALLBACK_META;
    const upper = config.value;
    const isLast = index === configs.length - 1;
    segments.push({
      rating: config.rating,
      color: ratingMeta.barColor,
      hover: config.hover,
      label: isLast
        ? `${config.alias || ratingMeta.alias} > ${formatValue(lower)}`
        : `${config.alias || ratingMeta.alias} ≦ ${formatValue(Number(upper))}`,
      threshold: isLast ? '' : formatValue(Number(upper)),
    });
    /** 落在本段内时按段内比例定位指针；最后一段无上界，按前一段阈值作为虚拟段宽 */
    if (!thumbResolved && (isLast || value <= upper)) {
      const span = isLast ? Math.max(lower, 1) : Math.max(upper - lower, 1);
      const ratio = Math.min(Math.max((value - lower) / span, 0), 1);
      thumbPercent = ((index + ratio) / configs.length) * 100;
      thumbResolved = true;
    }
    lower = upper ?? lower;
  }

  const hitMeta = RATING_META[hitRating] || RATING_FALLBACK_META;
  return {
    hover: data.hover,
    metricLabel: meta?.label || metric.toUpperCase(),
    valueText: formatValue(value),
    rating: hitRating,
    ratingAlias: hitMeta.alias,
    segments,
    thumbPercent,
  };
}

/**
 * @description 统计卡片区块：data（字段分组）走描述符注册表，items（平铺字段）走通用映射
 */
function buildSummaryCards(section: IRumDetailSection, spanType: string, ctx: IRumCardResolveCtx) {
  if (section.items?.length) {
    return section.items.map(item => itemToCard(item, ctx));
  }
  const data = (section.data ?? {}) as Record<string, Record<string, unknown>>;
  const cards: IRumSummaryCardVM[] = [];
  for (const [groupKey, groupData] of Object.entries(data)) {
    const descriptor = getCardDescriptor(spanType, section.key, groupKey);
    if (!descriptor) continue;
    for (const [index, card] of descriptor({ ...groupData, key: groupKey }, ctx).entries()) {
      cards.push({ ...card, key: `${groupKey}_${index}` });
    }
  }
  return cards;
}

/**
 * @description 资源传输信息行：把接口 loading_timing.data.resource_transfer 的字段项翻译成一行 label：value
 *
 * 标题取字段别名（display. 字段由后端给出 field_alias），取值优先取后端格式化别名，
 * 否则按字段元信息格式化（数值类字段的信封大小经 field_unit=bytes 换算，如 3.2 KiB）。
 * image 类型按设计稿仅保留资源发起方式、资源获取方式与资源大小三项，其余类型沿用接口下发的全部字段。
 */
function buildTransferRows(items: IRumDetailItem[] | undefined, ctx: IRumCardResolveCtx): IRumTransferRowVM[] {
  const isImage = String(ctx.originData?.attributes?.['resource.type'] ?? '').toLowerCase() === 'image';
  return (items ?? []).reduce<IRumTransferRowVM[]>((rows, item) => {
    if (!isImage || RESOURCE_TRANSFER_IMAGE_FIELDS.has(item.field_name)) {
      rows.push({
        key: item.field_name,
        label: item.field_alias || ctx.getFieldAlias(item.field_name),
        value: item.alias || ctx.formatField(item.field_name, item.value) || EMPTY_TEXT,
      });
    }
    return rows;
  }, []);
}

/** 把卡片列表按每行固定张数切行 */
function chunkCards(cards: IRumSummaryCardVM[]): IRumSummaryCardVM[][] {
  const rows: IRumSummaryCardVM[][] = [];
  for (let i = 0; i < cards.length; i += CARDS_PER_ROW) {
    rows.push(cards.slice(i, i + CARDS_PER_ROW));
  }
  return rows;
}

/**
 * @description 为本张瀑布图生成取色序列：以本图阶段集合为种子对色板做确定性 Fisher-Yates 洗牌，
 * 同一张图内按顺序取色即可保证各色块颜色互不重复；数据不变时序列稳定，视图模型重算不会导致颜色跳变。
 */
function shuffleWaterfallBlockColors(seedKey: string): string[] {
  let seed = 0;
  for (let i = 0; i < seedKey.length; i++) {
    seed = (seed * 31 + seedKey.charCodeAt(i)) >>> 0;
  }
  /** xorshift32 的 0 状态是不动点，空种子时替换为非零常量，避免退化成固定置换 */
  if (seed === 0) seed = 0x9e3779b9;
  /** xorshift32 伪随机，保证同一种子得到同一洗牌结果 */
  const nextRandom = () => {
    seed ^= seed << 13;
    seed >>>= 0;
    seed ^= seed >>> 17;
    seed >>>= 0;
    seed ^= seed << 5;
    seed >>>= 0;
    return seed;
  };
  const colors = WATERFALL_BLOCK_COLORS.slice();
  for (let i = colors.length - 1; i > 0; i--) {
    const j = nextRandom() % (i + 1);
    [colors[i], colors[j]] = [colors[j], colors[i]];
  }
  return colors;
}
