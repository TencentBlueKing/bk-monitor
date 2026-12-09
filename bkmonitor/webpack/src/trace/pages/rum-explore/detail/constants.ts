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
import { RumRatingEnum, RumViewLoadingTypeEnum } from '../constants';

import type { RumCardToneType } from './typings/enum';

/** 统计卡片主值的语义配色，卡片描述符声明语义、样式层决定具体色值（仅详情侧消费） */
export const RumCardToneEnum = {
  /** 默认（深灰文本） */
  DEFAULT: 'default',
  /** 成功（绿） */
  SUCCESS: 'success',
  /** 警告（橙） */
  WARNING: 'warning',
  /** 危险（红） */
  DANGER: 'danger',
  /** 链接（蓝，可点击） */
  LINK: 'link',
} as const;

/**
 * 详情区块的展示类型，取值需与 record_detail 接口的 sections[].type 对齐。
 * 新增展示类型时：这里加枚举 -> section-registry 注册渲染组件，其余代码无需改动。
 */
export const RumSectionTypeEnum = {
  /** 统计卡片组 */
  SUMMARY_CARDS: 'summary_cards',
  /** 瀑布时序图 */
  WATERFALL: 'waterfall',
  /** 指标评级条 */
  RATING_BAR: 'rating_bar',
  /** 平铺键值列表（前端扩展类型，用于「版本关联」这类无对应接口结构的区块） */
  KEY_VALUE_LIST: 'key_value_list',
} as const;

/** 详情抽屉的 Tab */
export const RumDetailTabEnum = {
  /** 基础信息 */
  BASIC: 'basic',
  /** 链路上下文 */
  TRACE_CONTEXT: 'trace_context',
} as const;

/** 链路上下文单张 View 卡片内的子 tab */
export const RumTimelineViewTabEnum = {
  /** 事件列表 */
  EVENTS: 'events',
  /** 页面加载时序 */
  WATERFALL: 'waterfall',
} as const;

/** 链路上下文列表的快捷筛选类别，取值口径见 timeline 接口协议 2.12.3 */
export const RumTimelineFilterCategoryEnum = {
  /** 全部 */
  ALL: 'all',
  /** 动作 */
  ACTION: 'action',
  /** 慢节点 */
  SLOW_NODE: 'slow_node',
  /** 请求 */
  REQUEST: 'request',
  /** 第三方资源 */
  THIRD_PARTY: 'third_party',
  /** 异常 */
  ERROR: 'error',
} as const;

/** 时间轴 View 卡片的排序方向，按 View 开始时间（view.started_at）排列 */
export const RumTimelineSortEnum = {
  /** 正序：开始时间由早到晚 */
  ASC: 'asc',
  /** 倒序：开始时间由晚到早 */
  DESC: 'desc',
} as const;

/** 事件列表「事件名称」「补充信息」列文本超出时的省略位置 */
export const RumTimelineEllipsisEnum = {
  /** 省略尾部：保留开头，末尾省略 */
  END: 'end',
  /** 省略中间 */
  MIDDLE: 'middle',
  /** 省略头部：保留结尾，开头省略（设计稿默认） */
  START: 'start',
} as const;

/**
 * 事件列表标签语义色调：类型 Tag 与行内徽章统一取灰，仅异常黄 / 错误红例外。
 * 具体色值由样式层决定。
 */
export const RumTimelineTagToneEnum = {
  /** 默认灰 */
  GRAY: 'gray',
  /** 异常黄 */
  WARNING: 'warning',
  /** 错误红 */
  DANGER: 'danger',
} as const;

/** 路由类型的默认别名，view_config 未配置枚举别名时兜底展示 */
export const RUM_VIEW_LOADING_TYPE_ALIAS: Record<string, string> = {
  [RumViewLoadingTypeEnum.INITIAL_LOAD]: window.i18n.t('初始加载'),
  [RumViewLoadingTypeEnum.ROUTE_CHANGE]: window.i18n.t('路由切换'),
  [RumViewLoadingTypeEnum.SESSION_RENEWAL]: window.i18n.t('续期重建'),
  [RumViewLoadingTypeEnum.BF_CACHE]: window.i18n.t('缓存恢复'),
};

/** 后端计算字段的前缀，此类字段的别名与格式化值由后端直接给出 */
export const DISPLAY_FIELD_PREFIX = 'display.';

/** 以蓝色可点击样式展示的公共信息项 */
export const OVERVIEW_LINK_FIELDS = new Set([
  'attributes.view.url_template',
  'attributes.session.id',
  'attributes.view.id',
]);

/** 详情头部跳转时只按点击的 ID 检索、不携带当前页面其他过滤条件的公共信息项 */
export const OVERVIEW_ISOLATED_LINK_FIELDS = new Set(['attributes.session.id', 'attributes.view.id']);

/** 以微秒时间戳存储、需按日期时间展示的公共信息项 */
export const OVERVIEW_DATETIME_FIELDS = new Set(['start_time', 'end_time', 'attributes.view.started_at']);

/** 耗时类徽标的字段，统一渲染为灰蓝底 + 计时器图标 */
export const DURATION_BADGE_FIELDS = new Set(['elapsed_time', 'attributes.vital.value', 'display.view.duration']);

/** 类型类徽标的字段，统一渲染为主蓝底 */
export const TYPE_BADGE_FIELDS = new Set([
  'attributes.resource.type',
  'attributes.action.type',
  'attributes.long_task.entry_type',
]);

/** 徽标配色 */
export const BADGE_COLOR = {
  /** 耗时徽标 */
  duration: { bgColor: '#8F9FBD', color: '#FFFFFF' },
  /** 类型徽标 */
  type: { bgColor: '#3A84FF', color: '#FFFFFF' },
  /** 未命中任何规则时的兜底 */
  default: { bgColor: '#8F9FBD', color: '#FFFFFF' },
} as const;

/** status.code  */
export const STATUS_CODE_META: Record<string, { bgColor: string; color: string; text: string }> = {
  0: {
    text: window.i18n.t('未设置'),
    bgColor: '#8F9FBD',
    color: '#FFFFFF',
  },
  1: {
    text: window.i18n.t('正常'),
    bgColor: '#21A380',
    color: '#FFFFFF',
  },
  2: {
    text: window.i18n.t('异常'),
    bgColor: '#EA3636',
    color: '#FFFFFF',
  },
};

/** Web Vitals 评级的展示配置 */
export const RATING_META: Record<string, { alias: string; badgeBgColor: string; barColor: string; color: string }> = {
  [RumRatingEnum.GOOD]: {
    alias: window.i18n.t('良好'),
    color: '#1D8F70',
    barColor: '#21A380',
    badgeBgColor: '#E5F6F0',
  },
  [RumRatingEnum.NEEDS_IMPROVEMENT]: {
    alias: window.i18n.t('需改进'),
    color: '#E58D05',
    barColor: '#F8B64F',
    badgeBgColor: '#FDF4E8',
  },
  [RumRatingEnum.POOR]: {
    alias: window.i18n.t('差'),
    color: '#DB2C2C',
    barColor: '#EA3636',
    badgeBgColor: '#FDE7E7',
  },
};

/** 评级未命中枚举时的兜底配置 */
export const RATING_FALLBACK_META = {
  alias: '',
  color: '#4D4F56',
  barColor: '#C1CDE5',
  badgeBgColor: '#F0F1F5',
};

/**
 * Web Vitals 指标的展示元数据。
 * unit 为空表示无量纲分数（CLS），评级刻度与指标值都不拼单位。
 */
export const VITAL_METRIC_META: Record<string, { label: string; unit: string }> = {
  lcp: { label: window.i18n.t('最大内容绘制（Largest Contentful Paint，LCP）') as string, unit: 'ms' },
  fcp: { label: window.i18n.t('首次内容绘制（First Contentful Paint，FCP）') as string, unit: 'ms' },
  inp: { label: window.i18n.t('交互到下一次绘制（Interaction to Next Paint，INP）') as string, unit: 'ms' },
  ttfb: { label: window.i18n.t('首字节响应（Time to First Byte，TTFB）') as string, unit: 'ms' },
  /** cls 为 0~1 的无量纲分数，unit 为空表示不拼时间单位 */
  cls: { label: window.i18n.t('累积布局偏移（Cumulative Layout Shift，CLS）') as string, unit: '' },
};

/** 统计卡片主值的语义配色 */
export const CARD_TONE_COLOR: Record<RumCardToneType, string> = {
  [RumCardToneEnum.DEFAULT]: '#313238',
  [RumCardToneEnum.SUCCESS]: '#21A380',
  [RumCardToneEnum.WARNING]: '#F59500',
  [RumCardToneEnum.DANGER]: '#EA3636',
  [RumCardToneEnum.LINK]: '#3A84FF',
};

/** 结果类型对应的卡片语义配色（当前仅详情侧预留使用） */
export const OUTCOME_TYPE_TONE_MAP = {
  success: RumCardToneEnum.SUCCESS,
  warning: RumCardToneEnum.WARNING,
  error: RumCardToneEnum.DANGER,
  timeout: RumCardToneEnum.DANGER,
  abort: RumCardToneEnum.DEFAULT,
};

/**
 * 瀑布图阶段色块的取色板，取自 Figma「新风格」两张色板（node 553-24828），共 20 个色值。
 * 阶段集合由后端 groups[].phases[].key 决定，渲染时按阶段 key 从此色板中取色。
 */
export const WATERFALL_BLOCK_COLORS = [
  '#3370EB',
  '#56CCBC',
  '#FAC20A',
  '#FF7763',
  '#FB99ED',
  '#51CFFD',
  '#A1E0E7',
  '#986CFB',
  '#FF9F43',
  '#62BD88',
  '#FF4757',
  '#4B4ADE',
  '#2DA6FF',
  '#E3DAA3',
  '#89D7C7',
  '#D0B0DB',
  '#FFA985',
  '#77C5D9',
  '#EAB543',
  '#E2739E',
];

/**
 * 瀑布图中被合并成一条说明线的连续阶段。
 * 命中时这些阶段不单独占行，改为在上一行下方渲染「连接复用：DNS、TCP、TLS」的说明。
 */
export const WATERFALL_MERGED_PHASES: Record<string, string> = {
  dns: 'DNS',
  connect: 'TCP',
  tls: 'TLS',
};

/** 瀑布图中代表 TTFB 时间点的标记 key，缺失时不推导 TTFB 分解说明 */
export const WATERFALL_TTFB_MARKER_KEY = 'TTFB';

/** 区块标识，与接口 sections[].key 对齐 */
export const SectionKeyEnum = {
  /** 关键信息 */
  KEY_INFO: 'key_info',
  /** 资源详情 */
  RESOURCE_INFO: 'resource_info',
  /** 请求时序 */
  LOADING_TIMING: 'loading_timing',
  /** 指标评级 */
  VITAL_RATING: 'vital_rating',
  /** 网页指标 */
  WEB_VITALS: 'web_vitals',
  /** 影响面统计（前端扩展区块） */
  IMPACT: 'impact',
  /** 版本关联（前端扩展区块） */
  VERSION: 'version',
} as const;

/** 区块标题，key 未登记时不渲染标题行 */
export const SECTION_TITLE_MAP: Record<string, string> = {
  [SectionKeyEnum.KEY_INFO]: window.i18n.t('关键信息'),
  [SectionKeyEnum.RESOURCE_INFO]: window.i18n.t('资源详情'),
  [SectionKeyEnum.LOADING_TIMING]: window.i18n.t('请求时序'),
  [SectionKeyEnum.WEB_VITALS]: window.i18n.t('网页指标'),
  [SectionKeyEnum.IMPACT]: window.i18n.t('影响面统计'),
  [SectionKeyEnum.VERSION]: window.i18n.t('版本关联'),
};

/** 一行最多放几张统计卡片，超出换行 */
export const CARDS_PER_ROW = 5;

/**
 * 统计卡片分组的标题映射，key 为 `${spanType}.${sectionKey}`，未命中回退 `${sectionKey}`。
 * 登记的区块按分组形态渲染（组标题栏 + 组内卡片平铺，外层不再渲染区块标题行），
 * 未登记的保持原有的一字排开形态。
 */
export const CARD_GROUP_TITLE_MAP: Record<string, string> = {
  [`view.${SectionKeyEnum.KEY_INFO}`]: window.i18n.t('核心结果'),
  [`view.${SectionKeyEnum.WEB_VITALS}`]: 'Web Vitals',
};

/** origin_data 中不参与 Span 折叠块展示的嵌套字段（各自已有独立折叠块） */
export const ORIGIN_NESTED_KEYS = new Set(['attributes', 'resource', 'events', 'links']);

export const MILESTONES_KEY_MAP = {
  dom_complete: 'DOM Complete',
  load_event: window.i18n.t('Load 完成'),
  page_stable: window.i18n.t('页面稳定'),
};

/** 计入 View「请求数」的 resource.type */
export const TIMELINE_REQUEST_RESOURCE_TYPES = new Set(['xhr', 'fetch']);

/**
 * Action 异常点击枚举别名（口径同 2.12.4 徽章表），未命中直接展示原值。
 */
export const TIMELINE_ACTION_FRUSTRATION_ALIAS: Record<string, string> = {
  dead_click: window.i18n.t('无响应点击'),
  rage_click: window.i18n.t('愤怒点击'),
  error_click: window.i18n.t('错误点击'),
};

/** Long Task 类型枚举别名（口径同 2.12.4 徽章表），未命中直接展示原值 */
export const TIMELINE_LONG_TASK_ALIAS: Record<string, string> = {
  'long-animation-frame': window.i18n.t('长动画帧'),
};
