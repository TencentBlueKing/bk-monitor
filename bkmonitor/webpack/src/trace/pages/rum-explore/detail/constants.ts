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
  /** 关键信息横向键值行（接口以 key_value_list 下发，见 SectionKeyEnum.KEY_INFO_LIST） */
  KEY_INFO_LIST: 'key_info_list',
  /** 归因脚本表格（前端扩展类型，数据取自 origin_data.events 的 long_task.script.* 字段） */
  SCRIPT_TABLE: 'script_table',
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

/** 时间轴 View 卡片的排序方向，按 View 开始时间（origin_data.start_time）排列 */
export const RumTimelineSortEnum = {
  /** 正序：开始时间由早到晚 */
  ASC: 'asc',
  /** 倒序：开始时间由晚到早 */
  DESC: 'desc',
} as const;

/**
 * 链路上下文搜索框的搜索 Key（SearchSelect 的选项标识）：
 * 选中「Action ID」时按 attributes.action.id 精确匹配；选中「Span 类型」时按 attributes.span_type 精确匹配；
 * 选中「资源类型」时按 attributes.resource.type 精确匹配；
 * 选中「连接 ID」时按 attributes.websocket.connection.id 精确匹配；
 * 选中「Span 名称」或不选 Key 直接输入时按 span_name 模糊匹配。
 */
export const RumTimelineSearchKeyEnum = {
  /** Action ID：按 attributes.action.id 精确匹配 */
  ACTION_ID: 'action_id',
  /** Span 名称：按 span_name 模糊匹配 */
  SPAN_NAME: 'span_name',
  /** Span 类型：按 attributes.span_type 精确匹配 */
  SPAN_TYPE: 'span_type',
  /** 资源类型：按 attributes.resource.type 精确匹配（口径同 semconv ResourceType） */
  RESOURCE_TYPE: 'resource_type',
  /** 连接 ID：按 attributes.websocket.connection.id 精确匹配 */
  WEBSOCKET_CONNECTION_ID: 'websocket_connection_id',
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
  'resource.service.version'
]);

/**
 * 后端拼装的公共信息项（display.*）到可检索字段的映射。
 * 这类项的 field_name 不是可检索字段，值也是多个字段拼成的展示文本，
 * 点击时需按 separator 截出可检索的那一段，再用映射的 field 生成检索条件：
 * 服务「服务名@版本」取「@」前的服务名，终端「浏览器 · 操作系统」取「·」前的浏览器标识。
 */
export const OVERVIEW_DERIVED_LINK_FIELDS: Record<string, { field: string; separator: string }> = {
  'display.service': { field: 'resource.service.name', separator: '@' },
  'display.terminal': { field: 'virtual.browser', separator: '·' },
};

/**
 * key_info_list 中以等宽字体（并加深文本色）展示的取值字段：完整地址 / 错误位置这类代码化文本。
 */
export const KEY_INFO_MONO_FIELDS = new Set([
  'attributes.view.url',
  'attributes.url.full',
  'attributes.url.template',
  'attributes.server.address',
  'attributes.error.source',
  'display.error.location',
  'attributes.action.id',
  'attributes.action.target.selector',
]);

/** key_info_list 中取值右侧提供复制图标的字段（可复制的完整地址 / 位置 / 操作标识 / 连接 ID） */
export const KEY_INFO_COPY_FIELDS = new Set([
  'attributes.view.url',
  'attributes.url.full',
  'display.error.location',
  'attributes.action.id',
  'attributes.action.target.selector',
  'attributes.websocket.connection.id',
]);

/**
 * key_info_list 中以次级色（#49576b）展示的等宽字段。
 * 与 KEY_INFO_MONO_FIELDS 的深色（#232529）区分：同一区块内来源等信息用深色强调，位置类信息用次级色弱化。
 */
export const KEY_INFO_MUTED_FIELDS = new Set(['display.error.location']);

/** Long Task 详情关联的 Action ID 列表字段：以「关联操作」行展示，点击跳转链路上下文并高亮定位 */
export const LONG_TASK_ACTION_IDS_FIELD = 'attributes.action.ids';

/** Error 详情的堆栈信息行标识（前端扩展行，有堆栈可定位时才展示「点击定位」入口） */
export const ERROR_STACK_ROW_KEY = 'display.error.stack';

/** Error「异常信息」的错误来源行标识（由接口 key_info_list 下发），作为该区块的首行展示 */
export const ERROR_SOURCE_ROW_KEY = 'attributes.error.source';

/**
 * 堆栈信息与长任务脚本都逐条取自 origin_data.events，按事件名取对应事件，字段从同一条事件内取，
 * 不从 source_url 或展示字段反解析。
 */
export const RUM_EVENT_NAME_EXCEPTION = 'exception';
export const RUM_EVENT_NAME_LONG_TASK_SCRIPT = 'long_task.script';

/** 异常事件里承载完整堆栈的 attributes 字段（display.error.location 只是文件路径与行号，不是堆栈） */
export const EXCEPTION_STACKTRACE_FIELD = 'exception.stacktrace';

/** 详情头部跳转时只按点击的 ID 检索、不携带当前页面其他过滤条件的公共信息项 */
export const OVERVIEW_ISOLATED_LINK_FIELDS = new Set(['attributes.session.id', 'attributes.view.id']);

/** 以微秒时间戳存储、需按日期时间展示的公共信息项 */
export const OVERVIEW_DATETIME_FIELDS = new Set(['start_time', 'end_time']);

/**
 * 耗时类徽标的字段，统一渲染为灰蓝底 + 计时器图标。
 * `duration` 为会话 / View 的停留时长（微秒），与 elapsed_time 一样按耗时展示。
 */
export const DURATION_BADGE_FIELDS = new Set(['elapsed_time', 'duration', 'attributes.vital.value']);

/** 存活状态徽标的字段（会话 / View 生命周期）：true 活跃、false 关闭，null 表示未知、不展示徽标 */
export const ACTIVE_BADGE_FIELD = 'is_active';

/** 类型类徽标的字段，统一渲染为主蓝底 */
export const TYPE_BADGE_FIELDS = new Set([
  'attributes.resource.type',
  'attributes.action.type',
  'attributes.long_task.entry_type',
]);

/** Error 详情的异常类型徽标字段，展示实色红底的错误类型（如 TypeError） */
export const EXCEPTION_TYPE_BADGE_FIELD = 'events.attributes.exception.type';

/** 徽标配色 */
export const BADGE_COLOR = {
  /** 耗时徽标 */
  duration: { bgColor: '#7B8BA8', color: '#FFFFFF' },
  /** 类型徽标（span 类型未登记主题色时的兜底蓝） */
  type: { bgColor: '#3A84FF', color: '#FFFFFF' },
  /** Error 异常类型徽标：实色红底，与 Error span 主题色同口径 */
  exception: { bgColor: '#E54040', color: '#FFFFFF' },
  /** 存活状态徽标：白底胶囊 + 状态圆点，活跃绿字 / 关闭灰字，口径与统计卡片、时间轴 View 状态胶囊一致 */
  active: { bgColor: '#FFFFFF', color: '#23AD89' },
  closed: { bgColor: '#FFFFFF', color: '#49576B' },
  /** 未命中任何规则时的兜底 */
  default: { bgColor: '#7B8BA8', color: '#FFFFFF' },
} as const;

/**
 * span 类型主题色：详情头部 LOGO 背景与类型徽标底色按当前 span 类型联动。
 * 未登记的类型（含未选中类型）不覆盖，沿用默认主蓝。
 */
export const SPAN_TYPE_THEME_COLOR: Record<string, string> = {
  resource: '#A07CDE',
  error: '#E54040',
  vital: '#5DA7A2',
  long_task: '#EB9A1C',
  action: '#D677C0',
  view: '#4F90D1',
  websocket: '#6DA861',
};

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
  /** 关键信息横向键值行 */
  KEY_INFO_LIST: 'key_info_list',
  /** 资源详情 */
  RESOURCE_INFO: 'resource_info',
  /** 请求时序 */
  LOADING_TIMING: 'loading_timing',
  /** 资源传输信息（前端扩展区块，Resource 详情请求时序区块右侧面板） */
  RESOURCE_TRANSFER: 'resource_transfer',
  /** 指标评级 */
  VITAL_RATING: 'vital_rating',
  /** 网页指标 */
  WEB_VITALS: 'web_vitals',
  /** 影响面统计（前端扩展区块） */
  IMPACT: 'impact',
  /** 版本关联（前端扩展区块） */
  VERSION: 'version',
  /** 关联计数（前端扩展区块） */
  RELATED_COUNT: 'related-count',
  /** 归因脚本（前端扩展区块，数据取自 origin_data.events） */
  SCRIPT: 'script',
} as const;

/** 区块标题，key 未登记时不渲染标题行 */
export const SECTION_TITLE_MAP: Record<string, string> = {
  [SectionKeyEnum.KEY_INFO]: window.i18n.t('关键信息'),
  [SectionKeyEnum.RESOURCE_INFO]: window.i18n.t('资源详情'),
  [SectionKeyEnum.LOADING_TIMING]: window.i18n.t('请求时序'),
  [SectionKeyEnum.RESOURCE_TRANSFER]: window.i18n.t('资源传输信息'),
  [SectionKeyEnum.WEB_VITALS]: window.i18n.t('网页指标'),
  [SectionKeyEnum.IMPACT]: window.i18n.t('影响范围'),
  [SectionKeyEnum.VERSION]: window.i18n.t('版本关联'),
  [SectionKeyEnum.RELATED_COUNT]: window.i18n.t('关联计数'),
  [SectionKeyEnum.SCRIPT]: window.i18n.t('归因脚本'),
};

/** 卡片主值的语义色调类名，样式层按类名着色（同类卡片可被样式变体覆盖色值） */
export const CARD_TONE_CLASS: Record<RumCardToneType, string> = {
  [RumCardToneEnum.DEFAULT]: 'tone-default',
  [RumCardToneEnum.SUCCESS]: 'tone-success',
  [RumCardToneEnum.WARNING]: 'tone-warning',
  [RumCardToneEnum.DANGER]: 'tone-danger',
  [RumCardToneEnum.LINK]: 'tone-link',
};

/** 一行最多放几张统计卡片，超出换行 */
export const CARDS_PER_ROW = 5;

/** Action 目标元素选择器字段：独占整行展示，并提供悬浮 Selector 面板 */
export const ACTION_TARGET_SELECTOR_FIELD = 'attributes.action.target.selector';

/** WebSocket 连接地址字段（「连接信息」首列） */
export const WEBSOCKET_URL_FIELD = 'attributes.url.full';

/** WebSocket 连接 ID 字段：作为「查看连接记录」的筛选键，见接口协议 3.5 */
export const WEBSOCKET_CONNECTION_ID_FIELD = 'attributes.websocket.connection.id';

/** WebSocket 关闭相关字段前缀（命中时归类到「关闭信息」区块） */
export const WEBSOCKET_CLOSE_FIELD_PREFIX = 'attributes.websocket.close.';

/** WebSocket 错误相关字段前缀（命中时归类到「错误信息」区块） */
export const WEBSOCKET_ERROR_FIELD_PREFIX = 'attributes.websocket.error.';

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
 * 链路上下文「资源类型」搜索候选项，口径同 semconv ResourceType。
 * 用于搜索框下拉与「请求」卡片定位时写入的 resource.type 取值。
 */
export const TIMELINE_RESOURCE_TYPE_OPTIONS: { id: string; name: string }[] = [
  { id: 'xhr', name: 'XHR' },
  { id: 'fetch', name: 'Fetch' },
  { id: 'beacon', name: 'Beacon' },
  { id: 'document', name: 'Document' },
  { id: 'css', name: 'CSS' },
  { id: 'js', name: 'JS' },
  { id: 'image', name: 'Image' },
  { id: 'font', name: 'Font' },
  { id: 'media', name: 'Media' },
  { id: 'other', name: 'Other' },
];

/**
 * fetch 请求按「Fetch 静态资源」合并的静态资源后缀（口径同 timeline 接口协议 2.12.3）。
 * 取 `attributes.url.full` 路径最后一段的扩展名，忽略大小写、查询参数和片段。
 */
export const TIMELINE_STATIC_RESOURCE_EXTENSIONS = new Set([
  'js',
  'mjs',
  'css',
  'png',
  'jpg',
  'jpeg',
  'gif',
  'svg',
  'webp',
  'avif',
  'ico',
  'woff',
  'woff2',
  'ttf',
  'otf',
  'eot',
  'mp3',
  'mp4',
  'webm',
  'ogg',
  'wasm',
]);

/**
 * image 类型 Resource 的资源传输信息面板只展示的字段（设计稿仅「资源发起方式 / 资源获取方式 / 资源大小」三项）。
 * 其余资源类型沿用接口下发的全部字段。
 */
export const RESOURCE_TRANSFER_IMAGE_FIELDS = new Set([
  'attributes.resource.initiator_type',
  'attributes.resource.delivery_type',
  'attributes.resource.size',
]);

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
