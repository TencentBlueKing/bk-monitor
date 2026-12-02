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

import { hexToRgba } from 'monitor-common/utils/colorHelpers';

import ActionIcon from '../../static/img/rum-explore/span-type/action.svg';
import CustomIcon from '../../static/img/rum-explore/span-type/custom.svg';
import ErrorIcon from '../../static/img/rum-explore/span-type/error.svg';
import LongTaskIcon from '../../static/img/rum-explore/span-type/long-task.svg';
import ResourceIcon from '../../static/img/rum-explore/span-type/resource.svg';
import ViewIcon from '../../static/img/rum-explore/span-type/view.svg';
import VitalIcon from '../../static/img/rum-explore/span-type/vital.svg';
import WebsocketIcon from '../../static/img/rum-explore/span-type/websocket.svg';

import type { IRumColumnLayoutPreset, RumModeType } from './typings';

/** Span 调用类型（kind）列展示配置：与 trace 检索 kind 列同源，RUM 侧统一从此处引入 */
export { SPAN_KIND_MAPS } from '../trace-explore/components/trace-explore-table/constants';

/** 检索视角，取值需与检索接口的 mode 字段对齐 */
export const RumModeEnum = {
  /** 会话视角 */
  SESSION: 'session',
  /** Span 视角 */
  SPAN: 'span',
  /** 页面视角 */
  VIEW: 'view',
} as const;

/** 字段展示类型（仅特殊渲染的字段才返回此字段，取值需与 view_config 接口对齐） */
export const RumFieldDisplayEnum = {
  /** 日期时间字段，按时间列渲染 */
  DATETIME: 'datetime',
  /** 耗时字段，按 duration 列渲染 */
  DURATION: 'duration',
} as const;

/**
 * Web Vitals 指标评级，取值需与 view_config / record_detail 下发的 rating_config[].rating 对齐。
 * 列表着色与详情评级展示共用同一协议枚举，统一收敛到 constants（详情侧通过 re-export 引用）。
 */
export const RumRatingEnum = {
  /** 良好 */
  GOOD: 'good',
  /** 需改进 */
  NEEDS_IMPROVEMENT: 'needs_improvement',
  /** 差 */
  POOR: 'poor',
} as const;

/**
 * HTTP 状态码分组，取值即状态码的百位数字，可直接由 Math.floor(code / 100) 查得。
 */
export const RumHttpStatusCodeGroupEnum = {
  /** 2xx 成功 */
  SUCCESS: 2,
  /** 3xx 重定向 */
  REDIRECT: 3,
  /** 4xx 客户端错误 */
  CLIENT_ERROR: 4,
  /** 5xx 服务端错误 */
  SERVER_ERROR: 5,
} as const;

/** View 的页面加载类型，与接口的 loading_type 字段对齐。 */
export const RumViewLoadingTypeEnum = {
  /** 初始加载。 */
  INITIAL_LOAD: 'initial_load',
  /** 路由切换。 */
  ROUTE_CHANGE: 'route_change',
  /** 续期重建。 */
  SESSION_RENEWAL: 'session_renewal',
  /** 缓存恢复。 */
  BF_CACHE: 'bf_cache',
} as const;

/** 检索复合标签与详情时间轴共用的加载类型图标。 */
export const RUM_VIEW_LOADING_TYPE_ICONS = {
  [RumViewLoadingTypeEnum.INITIAL_LOAD]: 'icon-a-Property1chucijiazai',
  [RumViewLoadingTypeEnum.ROUTE_CHANGE]: 'icon-a-Property1luyouqiehuan',
  [RumViewLoadingTypeEnum.SESSION_RENEWAL]: 'icon-shuaxin1',
  [RumViewLoadingTypeEnum.BF_CACHE]: 'icon-a-3yuan-bohui',
};

/** 「类型选择」中代表不限类型的值，非后端枚举 */
export const ALL_SPAN_TYPE = '';

/** 单元格文本省略方式 */
export const RumEllipsisModeEnum = {
  /** 末尾省略：ab... */
  END: 'end',
  /** 中间省略：a...z */
  MIDDLE: 'middle',
  /** 开头省略：...yz */
  START: 'start',
} as const;

export type RumEllipsisModeType = (typeof RumEllipsisModeEnum)[keyof typeof RumEllipsisModeEnum];

/**
 * 省略方式选项。示意图标按设计稿展示 ab... / a...z / ...yz，不参与 i18n；
 * 图标字形来自 monitor-icons，颜色与字重由外层模式按钮控制。
 */
export const RUM_ELLIPSIS_MODE_LIST: { icon: string; value: RumEllipsisModeType }[] = [
  { icon: 'icon-a-Property1ab', value: RumEllipsisModeEnum.END },
  { icon: 'icon-a-Property1az', value: RumEllipsisModeEnum.MIDDLE },
  { icon: 'icon-a-Property1yz', value: RumEllipsisModeEnum.START },
];

/** span 类型对应的字段名，快捷筛选与按类型切列都基于它 */
export const SPAN_TYPE_FIELD = 'attributes.span_type';

/**
 * events 字段前缀。该前缀下的属性值可能是数组（一条 span 携带多个同名事件属性），
 * 需按「值 , 值 +N」的数组样式渲染而非 JSON 序列化。
 * 字段元数据未提供数组标识，故只作为前缀筛选，实际是否为数组仍需运行时判定。
 */
export const EVENTS_FIELD_PREFIX = 'events.';

/** events 抽屉中命中主表当前列的整列高亮类名，表头与单元格同时高亮 */
export const RUM_EVENTS_ACTIVE_COLUMN_CLASS = 'events-col-active';

/** events 抽屉的列宽，与单元格文本省略宽度一致 */
export const RUM_EVENTS_COLUMN_WIDTH = 200;

/** events 抽屉骨架屏最短展示时长（ms），避免一闪而过 */
export const RUM_EVENTS_MIN_SKELETON_DURATION = 300;

/** 表格滚动加载每页条数 */
export const RUM_TABLE_PAGE_LIMIT = 30;

/** 维度统计面板 TopK 展示条数，超出走「更多」抽屉 */
export const RUM_TOPK_LIMIT = 5;

interface ISpanTypeMeta {
  /** 类型主色，与 icon 内置填充色一致，类型标签底色按该色降低透明度得到 */
  color: string;
  /** 图标字体类名，供无设计稿 svg 的类型（如 session）使用；与 icon 二选一，同时存在时以 icon 为准 */
  fontIcon?: string;
  /** 类型图标，取自设计稿导出的 svg 资源，颜色已内置在 svg 中 */
  icon: string;
  label?: string;
}

/**
 * span 类型的展示元数据。
 *
 * 类型列表由 view_config 接口的 span_type_display_fields 驱动，这里提供图标、颜色与文案。
 */
export const SPAN_TYPE_META: Record<string, ISpanTypeMeta> = {
  view: { icon: ViewIcon, label: 'View', color: '#49B4D8' },
  resource: { icon: ResourceIcon, label: 'Resource', color: '#A07CDE' },
  error: { icon: ErrorIcon, label: 'Error', color: '#EA3636' },
  vital: { icon: VitalIcon, label: 'Vital', color: '#5DA7A2' },
  long_task: { icon: LongTaskIcon, label: 'Long task', color: '#F59500' },
  action: { icon: ActionIcon, label: 'Action', color: '#DE7CC7' },
  websocket: { icon: WebsocketIcon, label: 'Websocket', color: '#6DA861' },
  custom: { icon: CustomIcon, label: 'Custom', color: '#8F9FBD' },
  /** session 使用内置字库图标 */
  session: { icon: '', fontIcon: 'icon-monitor icon-Session', label: 'Session', color: '#3A84FF' },
};

export const SPAN_TYPE_META_ICON = {
  view: { icon: 'icon-View', label: 'View' },
  session: { icon: 'icon-Session', label: 'Session' },
  resource: { icon: 'icon-Resource', label: 'Resource' },
  error: { icon: 'icon-ERROR', label: 'Error' },
  vital: { icon: 'icon-a-WebVital', label: 'Vital' },
  long_task: { icon: 'icon-Long-Task', label: 'Long task' },
  action: { icon: 'icon-Action', label: 'Action' },
  websocket: { icon: 'icon-websocket', label: 'Websocket' },
  custom: { icon: 'icon-custom1', label: 'Custom' },
};

/**
 * 字段分组的图标。
 *
 * 分组由接口返回，这里按分组标识做展示层映射，未命中时用默认图标，不阻塞渲染。
 */
export const RUM_FIELD_GROUP_ICON_MAP: Record<string, string> = {
  COMMON: 'icon-gonggongziduan',
  APPLICATION: 'icon-yingyongbanben',
  DEVICE_BROWSER: 'icon-zhongduan',
  NETWORK: 'icon-web1',
  USER: 'icon-user2',
  RESOURCE: 'icon-Resource',
  VIEW: 'icon-View',
  ACTION: 'icon-Action',
  WEB_VITALS: 'icon-a-WebVital',
};

export const DEFAULT_FIELD_GROUP_ICON = 'icon-mc-list';

/** 「原始字段」分组的标识，该分组由前端按 is_real 聚合而来，不来自接口 */
export const RAW_FIELD_GROUP_NAME = '__raw_fields__';

export const RAW_FIELD_GROUP_ICON = 'icon-yuanshiziduan';

/** 微秒级时间戳字段，按日期时间展示而非耗时 */
export const RUM_TIME_FIELDS = new Set(['start_time', 'end_time', 'events.timestamp']);

/** 支持排序的字段类型 */
export const RUM_SORTABLE_FIELD_TYPES = new Set(['date', 'double', 'integer', 'long']);

/** 数值、时间和接口提供的虚拟字段支持列表排序。 */
export const isRumFieldSortable = (field: { name: string; type: string }) =>
  RUM_SORTABLE_FIELD_TYPES.has(field.type) || field.name.startsWith('virtual.');

/** 可打开详情抽屉的 span 类型：列表 span_name 的可点判定与详情「上一条 / 下一条」跳转共用（session 打开会话详情） */
export const RUM_DETAIL_SPAN_TYPES = new Set([
  'view',
  'resource',
  'error',
  'vital',
  'long_task',
  'action',
  'websocket',
  'custom',
  'session',
]);

/** Span 视角列宽（视角私有），未列出的字段使用 DEFAULT_COLUMN_WIDTH */
export const SPAN_COLUMN_WIDTH_MAP: Record<string, number> = {
  span_name: 435,
  'attributes.span_type': 181,
  elapsed_time: 185,
  'virtual.browser': 197,
  end_time: 206,
  'status.code': 120,
  'attributes.view.url_template': 428,
  'attributes.error.source': 200,
  'attributes.resource.size': 113,
  'events.attributes.long_task.script.source_url': 165,
  'resource.user_agent.name': 137,
  'attributes.user.id': 197,
};

/** 不同 Span 类型按真实字段键覆盖默认列宽。 */
export const SPAN_TYPE_COLUMN_WIDTH_MAP: Record<string, Record<string, number>> = {
  view: {
    span_name: 448,
    'attributes.view.loading_time': 246,
    'virtual.browser': 246,
    'attributes.user.id': 246,
    end_time: 246,
  },
  resource: {
    span_name: 448,
    elapsed_time: 113,
    'attributes.view.url_template': 429,
    'virtual.browser': 150,
    'attributes.user.id': 111,
    end_time: 196,
  },
  error: {
    span_name: 473,
    'attributes.view.url_template': 423,
    'virtual.browser': 160,
    'attributes.user.id': 102,
    end_time: 203,
  },
  vital: {
    span_name: 327,
    'attributes.vital.value': 199,
    'attributes.view.url_template': 435,
    'virtual.browser': 199,
    'attributes.user.id': 199,
    end_time: 199,
  },
  long_task: {
    span_name: 279,
    elapsed_time: 122,
    'attributes.long_task.blocking_duration': 122,
    'attributes.view.url_template': 430,
    'virtual.browser': 151,
    'attributes.user.id': 100,
    end_time: 192,
  },
  action: {
    span_name: 358,
    elapsed_time: 198,
    'attributes.view.url_template': 411,
    'virtual.browser': 198,
    'attributes.user.id': 198,
    end_time: 197,
  },
  custom: {
    span_name: 330,
    elapsed_time: 202,
    'attributes.view.url_template': 423,
    'virtual.browser': 202,
    'attributes.user.id': 202,
    end_time: 201,
  },
};

/** View 视角列宽（对齐设计稿），未列出的字段使用 DEFAULT_COLUMN_WIDTH */
export const VIEW_COLUMN_WIDTH_MAP: Record<string, number> = {
  start_time: 220,
  duration: 78,
  'attributes.view.url_template': 434,
  'attributes.view.loading_type': 140,
  'web_vitals.fcp': 110,
  'web_vitals.lcp': 110,
  'web_vitals.cls': 110,
  'web_vitals.inp': 110,
  'web_vitals.ttfb': 110,
  'virtual.browser': 160,
  'attributes.user.id': 90,
  error_count: 88,
  request_count: 88,
  action_count: 88,
  'resource.user_agent.name': 98,
};

/** Session 视角列宽（按字段 key 对齐设计稿，不依赖后端默认列顺序） */
export const SESSION_COLUMN_WIDTH_MAP: Record<string, number> = {
  'attributes.session.id': 380,
  'attributes.user.id': 131,
  'virtual.browser': 150,
  'resource.user_agent.name': 176,
  'resource.user_agent.os.name': 124,
  enter_url_template: 156,
  start_time: 189,
  duration: 129,
  view_count: 131,
  action_count: 131,
  error_count: 129,
};

/** View 视角的页面 ID 字段：表格行唯一键，同时是跨视角检索该页面的条件字段 */
export const VIEW_ID_FIELD = 'attributes.view.id';

/** View 视角的页面 URL 字段：链接列，点击打开 View 详情抽屉 */
export const VIEW_URL_FIELD = 'attributes.view.url_template';

/** Session 视角的行唯一键，同时是跨视角检索该会话的条件字段 */
export const SESSION_ID_FIELD = 'attributes.session.id';

/** 各视角详情记录的唯一键字段：列表取 record_id 与详情标题的 ID 标签共用 */
export const RUM_RECORD_ID_FIELD_MAP: Record<RumModeType, string> = {
  [RumModeEnum.SESSION]: SESSION_ID_FIELD,
  [RumModeEnum.VIEW]: VIEW_ID_FIELD,
  [RumModeEnum.SPAN]: 'span_id',
};

export const DEFAULT_COLUMN_WIDTH = 220;

/** 表格列最小宽度 */
export const DEFAULT_MIN_COLUMN_WIDTH = 100;

/**
 * 表格列拖拽最大宽度：TDesign 在列未配置 resize.maxWidth 时默认限制为 600px，
 * 这里按设计放宽到 1880px。
 */
export const DEFAULT_MAX_COLUMN_WIDTH = 1880;

/**
 * 按字段元信息推导的默认列宽。
 * 用户列宽缓存与视角预设（如 SPAN_COLUMN_WIDTH_MAP）都未命中时才使用，用于让时间/耗时/带单位/枚举类字段
 * 在不逐个登记的情况下也能拿到合适的宽度。
 */
export const RUM_FIELD_DEFAULT_COLUMN_WIDTH = {
  /** 日期时间字段 */
  datetime: 216,
  /** 耗时字段 */
  duration: 120,
  /** 带单位的字段 */
  unit: 146,
  /** 有预设枚举取值的字段 */
  option: 130,
} as const;

/**
 * 各检索视角的列布局预设（视角私有：默认列宽 / 左侧固定列）。
 * 新增视角只需在此登记一条，无需改动 useRumColumnConfig。
 */
export const RUM_COLUMN_LAYOUT_PRESET: Partial<Record<RumModeType, IRumColumnLayoutPreset>> = {
  [RumModeEnum.SESSION]: {
    widthMap: SESSION_COLUMN_WIDTH_MAP,
    minWidth: DEFAULT_MIN_COLUMN_WIDTH,
    leftFixedColumns: new Set([SESSION_ID_FIELD]),
  },
  [RumModeEnum.SPAN]: {
    widthMap: SPAN_COLUMN_WIDTH_MAP,
    leftFixedColumns: new Set(['span_name']),
  },
  [RumModeEnum.VIEW]: {
    widthMap: VIEW_COLUMN_WIDTH_MAP,
    minWidth: 78,
    leftFixedColumns: new Set([VIEW_URL_FIELD]),
  },
};

/** status.code 列的展示配置 */
export const RUM_STATUS_CODE_MAP = {
  0: {
    alias: window.i18n.t('未设置'),
    tagBgColor: '#FFF3E1',
    tagColor: '#FF9C01',
    tagHoverBgColor: hexToRgba('#FFF3E1', 0.8),
    tagHoverColor: hexToRgba('#FF9C01', 0.8),
  },
  1: {
    alias: window.i18n.t('正常'),
    tagBgColor: '#E6F9EB',
    tagColor: '#2DCB56',
    tagHoverBgColor: hexToRgba('#E6F9EB', 0.8),
    tagHoverColor: hexToRgba('#2DCB56', 0.8),
  },
  2: {
    alias: window.i18n.t('异常'),
    tagBgColor: '#FDE7E7',
    tagColor: '#EA3636',
    tagHoverBgColor: hexToRgba('#FDE7E7', 0.8),
    tagHoverColor: hexToRgba('#EA3636', 0.8),
  },
};

/** attributes.outcome.type 列的状态图标与文案。 */
export const RUM_OUTCOME_TYPE_MAP: Record<
  string,
  {
    /** 图标的状态样式类。 */
    className: string;
    /** 字库中的具体字形类。 */
    icon: string;
    /** 字段枚举未提供别名时的备用文案。 */
    label: string;
  }
> = {
  success: { icon: 'icon-mc-check-fill', className: 'outcome-type-icon-success', label: window.i18n.t('成功') },
  warning: { icon: 'icon-mind-fill', className: 'outcome-type-icon-warning', label: window.i18n.t('异常') },
  error: { icon: 'icon-mc-close-fill', className: 'outcome-type-icon-error', label: window.i18n.t('失败') },
  timeout: { icon: 'icon-Long-Task', className: 'outcome-type-icon-timeout', label: window.i18n.t('超时') },
  abort: { icon: 'icon-mc-minus-plus', className: 'outcome-type-icon-abort', label: window.i18n.t('中止') },
};

/** attributes.http.response.status_code 列按状态码分组的展示配置 */
export const RUM_HTTP_STATUS_CODE_MAP: Record<
  number,
  { tagBgColor: string; tagColor: string; tagHoverBgColor: string; tagHoverColor: string }
> = {
  [RumHttpStatusCodeGroupEnum.SUCCESS]: {
    tagBgColor: '#21A380',
    tagColor: '#FFFFFF',
    tagHoverBgColor: hexToRgba('#21A380', 0.8),
    tagHoverColor: hexToRgba('#FFFFFF', 0.8),
  },
  [RumHttpStatusCodeGroupEnum.REDIRECT]: {
    tagBgColor: '#3A84FF',
    tagColor: '#FFFFFF',
    tagHoverBgColor: hexToRgba('#3A84FF', 0.8),
    tagHoverColor: hexToRgba('#FFFFFF', 0.8),
  },
  [RumHttpStatusCodeGroupEnum.CLIENT_ERROR]: {
    tagBgColor: '#F59500',
    tagColor: '#FFFFFF',
    tagHoverBgColor: hexToRgba('#F59500', 0.8),
    tagHoverColor: hexToRgba('#FFFFFF', 0.8),
  },
  [RumHttpStatusCodeGroupEnum.SERVER_ERROR]: {
    tagBgColor: '#EA3636',
    tagColor: '#FFFFFF',
    tagHoverBgColor: hexToRgba('#EA3636', 0.8),
    tagHoverColor: hexToRgba('#FFFFFF', 0.8),
  },
};

/** 视角 Tab 配置 */
export const RUM_MODE_TAB_LIST: Array<{ disabled: boolean; icon: string; label: string; value: RumModeType }> = [
  { value: RumModeEnum.SESSION, label: 'Session', icon: 'icon-Session', disabled: false },
  { value: RumModeEnum.VIEW, label: 'View', icon: 'icon-View', disabled: false },
  { value: RumModeEnum.SPAN, label: 'Span (OT)', icon: 'icon-Span', disabled: false },
];

/** 常驻筛选设置在用户配置中的 key 前缀 */
export const RUM_RESIDENT_SETTING_KEY = 'RUM_EXPLORE_RESIDENT_SETTING';

/** 列配置（显隐/顺序 + 列宽）在用户配置中的 key */
export const RUM_COLUMN_CONFIG_KEY = 'RUM_EXPLORE_COLUMN_CONFIG';

/** 收藏类型标识，需与后端 favorite type 对齐 */
export const RUM_FAVORITE_TYPE = 'rum';

/** 视图根节点 class，同时作为表格滚动容器选择器（.${RUM_EXPLORE_VIEW_CLASS}） */
export const RUM_EXPLORE_VIEW_CLASS = 'rum-explore-view';
