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
import {
  ERROR_SOURCE_ROW_KEY,
  ERROR_STACK_ROW_KEY,
  SectionKeyEnum,
  WEBSOCKET_CLOSE_FIELD_PREFIX,
  WEBSOCKET_CONNECTION_ID_FIELD,
  WEBSOCKET_ERROR_FIELD_PREFIX,
  WEBSOCKET_URL_FIELD,
} from '../constants';

import type { IRumDetailSectionVM, IRumKeyInfoRowVM, IRumSummaryCardGroupVM } from '../typings';

/**
 * span 类型 -> 区块编排函数。
 *
 * 编排函数接收归一化后的区块视图模型，按设计稿做区块级的组合、调序与展示形态调整，
 * 返回交给 SectionList 渲染的最终 IRumDetailSectionVM[]。未登记的类型走恒等兜底。
 * 新增 span 类型时只需在此注册一条编排函数，无需再新建组件。
 */
export type IRumSectionTransform = (sections: IRumDetailSectionVM[]) => IRumDetailSectionVM[];

const t = (text: string) => window.i18n.t(text) as string;

/* ---------------------------------- View ---------------------------------- */

/**
 * View 详情区块编排：
 * 1. 关键信息（key_info）与网页指标（web_vitals）合并成一个区块，
 *    以「访问概况 + Web Vitals」两组并排展示，外层不再单独渲染网页指标区块；
 * 2. 合并区块按设计稿不再渲染外层标题，组标题改由卡片组各自承担；
 * 3. 关键信息横向键值行的区块标题按设计稿展示为「页面访问」。
 *
 * 卡片已在 useDetailSections 里归一化为 cardRows，这里只做区块级的组合与调序。
 */
function buildViewSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  const keyInfo = sections.find(section => section.key === SectionKeyEnum.KEY_INFO);
  const webVitals = sections.find(section => section.key === SectionKeyEnum.WEB_VITALS);
  /** 缺关键信息区块时不合并，网页指标保持独立渲染 */
  if (!keyInfo) return sections;

  const cardGroups: IRumSummaryCardGroupVM[] = [
    { key: SectionKeyEnum.KEY_INFO, title: t('访问概况'), rows: keyInfo.cardRows || [] },
  ];
  if (webVitals) {
    cardGroups.push({ key: SectionKeyEnum.WEB_VITALS, title: 'Web Vitals', rows: webVitals.cardRows || [] });
  }

  return sections
    .filter(section => section.key !== SectionKeyEnum.WEB_VITALS)
    .map(section => {
      if (section.key === SectionKeyEnum.KEY_INFO) {
        /**
         * summary-cards 在 groups 非空时优先按分组建模，保留 cardRows 不影响渲染；
         * 置空外层标题以去掉「关键信息」，标题由两个卡片组标题替代。
         */
        return { ...section, title: '', cardGroups };
      }
      if (section.key === SectionKeyEnum.KEY_INFO_LIST) {
        return { ...section, title: t('页面访问') };
      }
      return section;
    });
}

/* --------------------------------- Action --------------------------------- */

/** Action 操作信息横向键值行按每列排布的行数（设计稿为两行一列） */
const ACTION_KEY_INFO_ROWS_PER_COLUMN = 2;

/**
 * Action「操作信息」分列前的字段顺序：设计稿把「操作观察结束原因」排在第二列首位（接口下发顺序不同），
 * 未登记的字段保持接口顺序追加在末尾。
 */
const ACTION_KEY_INFO_FIELD_ORDER = [
  'attributes.action.type',
  'attributes.action.id',
  'attributes.action.end_reason',
  'attributes.action.target.tag',
  'attributes.action.target.name',
];

/**
 * Action 详情区块编排：
 * 1. 操作信息（key_info_list）标题按设计稿展示为「操作信息」，并按每列两行分列、字段顺序对齐设计稿；
 * 2. 关联计数区块的卡片平铺成一排，不逐行一字排开。
 *
 * 冗余的关键信息区块（key_info）已由 useDetailSections 按 span 类型配置过滤，这里不再处理。
 */
function buildActionSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return sections.map(section => {
    if (section.key === SectionKeyEnum.KEY_INFO_LIST && section.keyInfoRows?.length) {
      return {
        ...section,
        title: t('操作信息'),
        keyInfoRowsPerColumn: ACTION_KEY_INFO_ROWS_PER_COLUMN,
        keyInfoRows: orderActionRows(section.keyInfoRows),
      };
    }
    if (section.key === SectionKeyEnum.RELATED_COUNT) {
      return { ...section, cardRows: section.cardRows?.length ? [section.cardRows.flat()] : section.cardRows };
    }
    return section;
  });
}

/** 按设计稿字段顺序重排操作信息行：稳定排序，未登记字段的相对顺序不变 */
function orderActionRows(rows: IRumKeyInfoRowVM[]): IRumKeyInfoRowVM[] {
  const orderIndex = new Map(ACTION_KEY_INFO_FIELD_ORDER.map((name, index) => [name, index]));
  return [...rows].sort(
    (a, b) => (orderIndex.get(a.key) ?? Number.MAX_SAFE_INTEGER) - (orderIndex.get(b.key) ?? Number.MAX_SAFE_INTEGER)
  );
}

/* -------------------------------- Resource -------------------------------- */

/** 请求地址横向键值行每列排布的行数（设计稿为两行一列，路径模板落在第二列） */
const RESOURCE_KEY_INFO_ROWS_PER_COLUMN = 2;

/**
 * 请求地址分列前的字段顺序：设计稿把「路径模板」排在第二列首位（接口下发顺序不同），
 * 未登记的字段保持接口顺序追加在末尾。
 */
const RESOURCE_KEY_INFO_FIELD_ORDER = ['attributes.url.full', 'attributes.server.address', 'attributes.url.template'];

/** 完整地址在分列布局下仍以深色强调（设计稿中该取值深于域名与路径模板） */
const RESOURCE_EMPHASIS_FIELD = 'attributes.url.full';

/**
 * Resource 详情区块编排：
 * 请求地址（key_info_list）按每列两行分列、字段顺序对齐设计稿；
 * 区块标题由 span-type-registry 的 sectionTitles 按资源类型给出（请求地址 / 资源地址）。
 * 资源传输信息由 SectionList 依据请求时序区块的 transferRows 拆成左右双栏渲染，这里无需处理。
 */
function buildResourceSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return sections.map(section => {
    if (section.key === SectionKeyEnum.KEY_INFO_LIST && section.keyInfoRows?.length) {
      return {
        ...section,
        keyInfoRowsPerColumn: RESOURCE_KEY_INFO_ROWS_PER_COLUMN,
        keyInfoRows: orderResourceRows(section.keyInfoRows).map(row => ({
          ...row,
          emphasize: row.key === RESOURCE_EMPHASIS_FIELD,
        })),
      };
    }
    return section;
  });
}

/** 按设计稿字段顺序重排请求地址行：稳定排序，未登记字段的相对顺序不变 */
function orderResourceRows(rows: IRumKeyInfoRowVM[]): IRumKeyInfoRowVM[] {
  const orderIndex = new Map(RESOURCE_KEY_INFO_FIELD_ORDER.map((name, index) => [name, index]));
  return [...rows].sort(
    (a, b) => (orderIndex.get(a.key) ?? Number.MAX_SAFE_INTEGER) - (orderIndex.get(b.key) ?? Number.MAX_SAFE_INTEGER)
  );
}

/* ---------------------------------- Error --------------------------------- */

/** 与错误来源并排展示的明细行分带标识：带内横向排列，带外各自独占一行 */
const ERROR_DETAIL_BAND = 'error-detail';

/**
 * Error 详情区块编排：
 * 1. 异常信息（key_info_list）标题按设计稿展示为「异常信息」；
 * 2. 四类错误来源各有一条「错误来源」行置顶，来源明细并排成一条横向带，堆栈定位行置底；
 * 3. 影响范围（impact）的卡片平铺成一排，不逐行一字排开。
 *
 * 冗余的关键信息区块（key_info）已被头部徽标与「异常信息」行覆盖，由 useDetailSections 按 span 类型配置过滤。
 */
function buildErrorSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return sections.map(section => {
    if (section.key === SectionKeyEnum.KEY_INFO_LIST && section.keyInfoRows?.length) {
      return {
        ...section,
        title: t('异常信息'),
        keyInfoStacked: true,
        keyInfoRows: orderErrorRows(section.keyInfoRows),
      };
    }
    if (section.key === SectionKeyEnum.IMPACT) {
      return { ...section, cardRows: section.cardRows?.length ? [section.cardRows.flat()] : section.cardRows };
    }
    return section;
  });
}

/**
 * 按设计稿重排异常信息行：错误来源置顶、来源明细并排成带、堆栈定位置底。
 * 明细行按设计稿统一为等宽次级色（弱于来源等深色文本），与错误来源行区分。
 */
function orderErrorRows(rows: IRumKeyInfoRowVM[]): IRumKeyInfoRowVM[] {
  const sourceRows = rows.filter(row => row.key === ERROR_SOURCE_ROW_KEY);
  const stackRows = rows.filter(row => row.key === ERROR_STACK_ROW_KEY);
  const detailRows = rows
    .filter(row => row.key !== ERROR_SOURCE_ROW_KEY && row.key !== ERROR_STACK_ROW_KEY)
    .map(row => ({ ...row, band: ERROR_DETAIL_BAND, mono: true, muted: true }));
  return [...sourceRows, ...detailRows, ...stackRows];
}

/* -------------------------------- Long Task ------------------------------- */

/** 长任务信息横向键值行按每列排布的行数（设计稿为两列：左列两行、右列一行） */
const LONG_TASK_KEY_INFO_ROWS_PER_COLUMN = 2;

/**
 * 「长任务信息」的字段顺序：设计稿左列为「帧耗时」「关联操作」，右列为「主线程阻塞耗时」，
 * 与接口下发顺序不同；未登记的字段保持接口顺序追加在末尾。
 */
const LONG_TASK_KEY_INFO_FIELD_ORDER = [
  'elapsed_time',
  'attributes.action.ids',
  'attributes.long_task.blocking_duration',
];

/** 帧耗时 / 主线程阻塞耗时展示为「数值 + 单位」两段，标签做完整体改写 */
const LONG_TASK_KEY_INFO_LABELS: Record<string, string> = {
  elapsed_time: t('帧耗时'),
  'attributes.action.ids': t('关联操作'),
  'attributes.long_task.blocking_duration': t('主线程阻塞耗时'),
};

/** 「长任务类型」字段：设计稿的「长任务信息」不含该行，仅作为时间轴徽章展示 */
const LONG_TASK_ENTRY_TYPE_FIELD = 'attributes.long_task.entry_type';

/**
 * Long Task 详情区块编排：
 * 1. 关键信息横向键值行按设计稿展示为「长任务信息」，字段顺序与标签对齐设计稿，两行一列分列；
 * 2. 「长任务类型」按设计稿不在「长任务信息」内展示（该类型已由详情头部与时间轴徽章承载）；
 * 3. 「关联操作」取值展示为蓝色链接（点击查看详情）；
 * 4. 归因脚本区块由 useDetailSections 追加，保留其原始标题。
 *
 * 冗余的关键信息区块（key_info）已由 useDetailSections 按 span 类型配置过滤，这里不再处理。
 */
function buildLongTaskSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return sections.map(section => {
    if (section.key === SectionKeyEnum.KEY_INFO_LIST && section.keyInfoRows?.length) {
      return {
        ...section,
        title: t('长任务信息'),
        keyInfoRowsPerColumn: LONG_TASK_KEY_INFO_ROWS_PER_COLUMN,
        keyInfoRows: orderLongTaskRows(
          section.keyInfoRows.filter(row => row.key !== LONG_TASK_ENTRY_TYPE_FIELD)
        ).map(row => ({
          ...row,
          label: `${LONG_TASK_KEY_INFO_LABELS[row.key] ?? row.label.replace(/：$/, '')}：`,
          /** 「关联操作」展示为固定的跳转入口文案，与设计稿一致 */
          value: row.key === 'attributes.action.ids' && row.value ? t('点击查看详情') : row.value,
          link: row.key === 'attributes.action.ids' && !!row.value,
          /** 设计稿中耗时类取值加粗展示 */
          strong: row.key === 'elapsed_time' || row.key === 'attributes.long_task.blocking_duration',
        })),
      };
    }
    return section;
  });
}

/** 按设计稿字段顺序重排长任务信息行：稳定排序，未登记字段的相对顺序不变 */
function orderLongTaskRows(rows: IRumKeyInfoRowVM[]): IRumKeyInfoRowVM[] {
  const orderIndex = new Map(LONG_TASK_KEY_INFO_FIELD_ORDER.map((name, index) => [name, index]));
  return [...rows].sort(
    (a, b) => (orderIndex.get(a.key) ?? Number.MAX_SAFE_INTEGER) - (orderIndex.get(b.key) ?? Number.MAX_SAFE_INTEGER)
  );
}

/* --------------------------------- Session -------------------------------- */

/**
 * Session 详情区块编排：
 * 「会话概况」的卡片（停留时长 + 各项计数，接口以 key_info 一次性下发）按设计稿平铺成一排，
 * 卡片间距 8px（group-layout 口径，区别于逐行平铺的 12px），故按单组卡片组建模、组标题留空，
 * 六张卡片全部落在同一行，不受 CARDS_PER_ROW 的换行约束。
 */
function buildSessionSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return sections.map(section => {
    if (section.key === SectionKeyEnum.KEY_INFO && section.cardRows?.length) {
      return {
        ...section,
        cardGroups: [{ key: section.key, title: '', rows: [section.cardRows.flat()] }],
      };
    }
    return section;
  });
}

/* --------------------------------- WebSocket ------------------------------ */

/** 「连接信息」区块固定展示的字段与顺序（设计稿：完整 URL 在左、连接 ID 在右） */
const WEBSOCKET_CONNECTION_FIELD_ORDER = [WEBSOCKET_URL_FIELD, WEBSOCKET_CONNECTION_ID_FIELD];

/**
 * WebSocket 键值行标签：接口未下发 field_alias，视图配置里也没有对应字段元信息，
 * 此处按设计稿给出中文别名，未登记的字段沿用接口别名兜底。
 */
const WEBSOCKET_KEY_INFO_LABELS: Record<string, string> = {
  [WEBSOCKET_URL_FIELD]: t('完整 URL'),
  [WEBSOCKET_CONNECTION_ID_FIELD]: t('连接 ID'),
  'attributes.websocket.close.code': t('关闭码'),
  'attributes.websocket.close.was_clean': t('正常关闭握手'),
  'attributes.websocket.close.reason': t('关闭原因'),
  'attributes.websocket.error.phase': t('错误阶段'),
};

/** 以等宽字体（Menlo）展示的键值字段（设计稿：地址与关闭信息等代码化取值） */
const WEBSOCKET_MONO_FIELDS = new Set([
  WEBSOCKET_URL_FIELD,
  'attributes.websocket.close.code',
  'attributes.websocket.close.was_clean',
  'attributes.websocket.close.reason',
]);

/** 是否正常关闭握手字段：接口为布尔值，设计稿展示为「是 / 否」 */
const WEBSOCKET_WAS_CLEAN_FIELD = 'attributes.websocket.close.was_clean';

/**
 * 相位区块标题：按行内字段命中的前缀归类。连接地址与连接 ID 之外的字段随
 * attributes.websocket.phase 变化，connect / open 无额外字段时不渲染相位区块。
 */
const WEBSOCKET_PHASE_TITLE_MAP = [
  { prefix: WEBSOCKET_CLOSE_FIELD_PREFIX, title: '关闭信息' },
  { prefix: WEBSOCKET_ERROR_FIELD_PREFIX, title: '错误信息' },
] as const;

/**
 * WebSocket 详情区块编排：
 * 1. 接口以单个 key_info_list 下发全部字段，这里按设计稿拆成「连接信息」与相位信息两个区块，
 *    连接信息固定展示「完整 URL」「连接 ID」（ID 行带复制与「查看连接记录」入口）；
 * 2. 其余字段随连接相位变化（close / error），按前缀归类到对应标题的区块，无匹配时不渲染。
 */
function buildWebsocketSections(sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  const result: IRumDetailSectionVM[] = [];
  for (const section of sections) {
    if (section.key === SectionKeyEnum.KEY_INFO_LIST && section.keyInfoRows?.length) {
      const connectionRows = WEBSOCKET_CONNECTION_FIELD_ORDER.map(field =>
        section.keyInfoRows.find(row => row.key === field)
      ).filter((row): row is IRumKeyInfoRowVM => !!row);
      const phaseRows = section.keyInfoRows.filter(row => !WEBSOCKET_CONNECTION_FIELD_ORDER.includes(row.key));
      if (connectionRows.length) {
        result.push({
          ...section,
          key: `${section.key}_connection`,
          title: t('连接信息'),
          keyInfoRows: connectionRows.map(decorateWebsocketRow),
        });
      }
      if (phaseRows.length) {
        result.push({
          ...section,
          key: `${section.key}_phase`,
          title: resolvePhaseTitle(phaseRows),
          keyInfoRows: phaseRows.map(decorateWebsocketRow),
        });
      }
      continue;
    }
    result.push(section);
  }
  return result;
}

/** 按行内字段命中的相位前缀取区块标题，未命中（如 connect / open 的残留字段）兜底为「其他信息」 */
function resolvePhaseTitle(rows: IRumKeyInfoRowVM[]): string {
  const hit = WEBSOCKET_PHASE_TITLE_MAP.find(item => rows.some(row => row.key.startsWith(item.prefix)));
  return hit ? t(hit.title) : t('其他信息');
}

/** 按设计稿调整 WebSocket 键值行的标签、取值与字体：取值统一次级色，地址与关闭信息等宽展示 */
function decorateWebsocketRow(row: IRumKeyInfoRowVM): IRumKeyInfoRowVM {
  const label = WEBSOCKET_KEY_INFO_LABELS[row.key];
  return {
    ...row,
    label: label ? `${label}：` : row.label,
    value: normalizeWebsocketValue(row),
    mono: WEBSOCKET_MONO_FIELDS.has(row.key),
    muted: true,
  };
}

/** 关闭握手为布尔值，按设计稿展示为「是 / 否」，其余取值原样保留 */
function normalizeWebsocketValue(row: IRumKeyInfoRowVM): string {
  if (row.key !== WEBSOCKET_WAS_CLEAN_FIELD) return row.value;
  if (row.value === 'true') return t('是');
  if (row.value === 'false') return t('否');
  return row.value;
}

const SECTION_TRANSFORMS: Record<string, IRumSectionTransform> = {
  view: buildViewSections,
  action: buildActionSections,
  resource: buildResourceSections,
  error: buildErrorSections,
  long_task: buildLongTaskSections,
  websocket: buildWebsocketSections,
  session: buildSessionSections,
};

/**
 * @description 按 span 类型对归一化后的区块视图模型做区块级编排。
 * 未登记的类型（含 vital / custom 等沿用通用循环渲染的类型）原样返回。
 */
export function transformSections(spanType: string, sections: IRumDetailSectionVM[]): IRumDetailSectionVM[] {
  return SECTION_TRANSFORMS[spanType]?.(sections) ?? sections;
}
