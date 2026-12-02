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

import type { ShallowRef } from 'vue';

import { type TBytesBaseUnit, formatBytes } from './bytes-scope-input-utils';
import { type TDurationBaseUnit, formatDuration } from './duration-input-utils';
import { type IFilterItem, type INormalWhere, type IWhereItem, ECondition, EFieldType, EMethod } from './typing';

export const fieldTypeMap = {
  all: {
    name: window.i18n.t('数字'),
    icon: 'icon-monitor icon-a-',
    color: '#979BA5',
    bgColor: '#E8EAF0',
  },
  integer: {
    name: window.i18n.t('数字'),
    icon: 'icon-monitor icon-number1',
    color: '#60A087',
    bgColor: '#DDEBE6',
  },
  number_input: {
    name: window.i18n.t('数字'),
    icon: 'icon-monitor icon-number1',
    color: '#60A087',
    bgColor: '#DDEBE6',
  },
  long: {
    name: window.i18n.t('数字'),
    icon: 'icon-monitor icon-number1',
    color: '#60A087',
    bgColor: '#DDEBE6',
  },
  boolean: {
    name: window.i18n.t('布尔'),
    icon: 'icon-monitor icon-buer',
    color: '#CB7979',
    bgColor: '#F0DFDF',
  },
  keyword: {
    name: window.i18n.t('字符串'),
    icon: 'icon-monitor icon-Str',
    color: '#6498B3',
    bgColor: '#D9E5EB',
  },
  keyword_input: {
    name: window.i18n.t('字符串'),
    icon: 'icon-monitor icon-Str',
    color: '#6498B3',
    bgColor: '#D9E5EB',
  },
  text: {
    name: window.i18n.t('文本'),
    icon: 'icon-monitor icon-text1',
    color: '#508CC8',
    bgColor: '#E1E7F2',
  },
  date: {
    name: window.i18n.t('时间'),
    icon: 'icon-monitor icon-Time',
    color: '#CDAE71',
    bgColor: '#EDE7DB',
  },
  other: {
    name: window.i18n.t('其他'),
    icon: 'icon-monitor icon-Others',
    color: '#B59D8D',
    bgColor: '#EBE0D9',
  },
  duration: {
    name: window.i18n.t('数字'),
    icon: 'icon-monitor icon-number1',
    color: '#60A087',
    bgColor: '#DDEBE6',
  },
  input: {
    name: window.i18n.t('字符串'),
    icon: 'icon-monitor icon-Str',
    color: '#6498B3',
    bgColor: '#D9E5EB',
  },
  object: {
    name: window.i18n.t('对象'),
    icon: 'icon-monitor icon-Object',
    color: 'rgb(232, 234, 240)',
    bgColor: 'rgb(151, 155, 165)',
  },
  text_with_methods: {
    name: window.i18n.t('文本'),
    icon: 'icon-monitor icon-text1',
    color: '#508CC8',
    bgColor: '#E1E7F2',
  },
};

export const RETRIEVAL_FILTER_UI_DATA_CACHE_KEY = '__vue3_RETRIEVAL_FILTER_UI_DATA_CACHE_KEY__';
export function defaultWhereItem(params = {}): IWhereItem {
  return {
    condition: ECondition.and,
    key: '',
    method: EMethod.eq,
    value: [],
    ...params,
  };
}
export function getCacheUIData(): IFilterItem[] {
  const uiDataSrt = localStorage.getItem(RETRIEVAL_FILTER_UI_DATA_CACHE_KEY);
  try {
    return (JSON.parse(uiDataSrt) || []).map(item => ({
      ...item,
      value: item.value.map(v => ({
        id: typeof v.id === 'object' ? JSON.stringify(v.id) : v.id,
        name: typeof v.name === 'object' ? JSON.stringify(v.name) : v.name,
      })),
    }));
  } catch (err) {
    console.log(err);
    return [];
  }
}
/**
 * 获取字符长度，汉字两个字节
 * @param str 需要计算长度的字符
 * @returns 字符长度
 */
export function getCharLength(str) {
  const len = str.length;
  let bitLen = 0;

  for (let i = 0; i < len; i++) {
    if ((str.charCodeAt(i) & 0xff00) !== 0) {
      bitLen += 1;
    }
    bitLen += 1;
  }
  return bitLen;
}
export function getTitleAndSubtitle(str) {
  const regex = /^(.*?)（(.*?)）$/;
  const match = str.match(regex);
  return {
    title: match?.[1] || str,
    subtitle: match?.[2],
  };
}
export function isNumeric(str) {
  return /^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$/.test(str);
}

/**
 * @description 合并where条件 （不相同的条件往后添加）
 * @param source
 * @param target
 * @param isMergeSameKey 同类字段（同 key 的 eq/ne）做合并：添加过滤/排除时先从对立项移除，再追加或新增
 * @returns
 */
export function mergeWhereList(source: IWhereItem[], target: IWhereItem[], isMergeSameKey = false) {
  // where 可能是 Vue Proxy（Pinia deepRef 等），structuredClone 无法克隆
  const cloneSource = JSON.parse(JSON.stringify(source)) as IWhereItem[];
  let result: IWhereItem[] = [];
  const localTarget = [];
  if (
    isMergeSameKey &&
    source.length &&
    target.length &&
    [EMethod.eq, EMethod.ne].includes(target[0].operator as EMethod)
  ) {
    const item = target[0];
    const equalSourceItem = cloneSource.find(v => v.key === item.key && v.operator === EMethod.eq);
    const neSourceItem = cloneSource.find(v => v.key === item.key && v.operator === EMethod.ne);
    const selectedValue = item.value[0];

    if (item.operator === EMethod.eq) {
      // 1）添加过滤：字段排除项已存在，将选中值从排除项中移除，然后继续判断过滤项
      if (neSourceItem) {
        removeWhereValue(cloneSource, neSourceItem, selectedValue);
      }
      // 2～3）过滤项不存在则新增；已存在则追加选中值（多选）
      if (equalSourceItem) {
        appendWhereValue(equalSourceItem, item.value);
      } else {
        localTarget.push(item);
      }
    } else {
      // 1）添加排除：字段过滤项已存在，将选中值从过滤项中移除，然后继续判断排除项
      if (equalSourceItem) {
        removeWhereValue(cloneSource, equalSourceItem, selectedValue);
      }
      // 2～3）排除项不存在则新增；已存在则追加选中值（排除多项）
      if (neSourceItem) {
        appendWhereValue(neSourceItem, item.value);
      } else {
        localTarget.push(item);
      }
    }
  } else {
    const sourceMap: Map<string, IWhereItem> = new Map();
    for (const item of cloneSource) {
      sourceMap.set(item.key, item);
    }
    for (const item of target) {
      const sourceItem = sourceMap.get(item.key);
      if (
        !(
          sourceItem?.key === item.key &&
          (sourceItem?.method || null) === (item?.method || null) &&
          JSON.stringify(sourceItem.value) === JSON.stringify(item.value) &&
          (sourceItem?.options?.is_wildcard || null) === (item?.options?.is_wildcard || null) &&
          (sourceItem?.options?.group_relation || null) === (item?.options?.group_relation || null) &&
          (sourceItem?.operator || null) === (item?.operator || null)
        )
      ) {
        localTarget.push(item);
      }
    }
  }
  result = [...cloneSource, ...localTarget];
  return result;
}

export function onClickOutside(element, callback, { once = false } = {}) {
  const handler = (event: MouseEvent) => {
    let isInside = false;
    if (Array.isArray(element)) {
      isInside = element.some(el => !!el?.contains?.(event.target));
    } else {
      isInside = element.contains(event.target);
    }
    if (!isInside) {
      callback(event);
      if (once) window.removeEventListener('click', handler);
    }
  };
  window.addEventListener('click', handler);
  return () => window.removeEventListener('click', handler);
}

/**
 * @description 缓存ui数据
 * @param v
 */
export function setCacheUIData(v: IFilterItem[]) {
  localStorage.setItem(RETRIEVAL_FILTER_UI_DATA_CACHE_KEY, JSON.stringify(v));
}

/**
 * 候选值下拉是否应隐藏：keywordInput 天然无候选；input 字段在 isEnableOptions=false 时也拉不到候选。
 * 只影响下拉显隐与占位文案，不改变 type 语义及常驻筛选的提交行为。
 */
export function shouldHideValueDropdown(fieldInfo?: { isEnableOptions?: boolean; type?: EFieldType }): boolean {
  if (!fieldInfo) return false;
  if (fieldInfo.type === EFieldType.keywordInput) return true;
  return fieldInfo.type === EFieldType.input && !fieldInfo.isEnableOptions;
}
/**
 * 将值追加到已有 where 项（多选 OR）
 */
function appendWhereValue(whereItem: IWhereItem, values: number[] | string[]) {
  const valueStr = (whereItem.value || []).map(String);
  if (valueStr.includes(String(values[0]))) {
    return;
  }

  if (whereItem.options?.group_relation === DEFAULT_GROUP_RELATION) {
    Object.assign(whereItem, {
      value: [...whereItem.value, ...values],
    });
  } else {
    Object.assign(whereItem, {
      value: [...whereItem.value, ...values],
      options: {
        ...whereItem.options,
        group_relation: DEFAULT_GROUP_RELATION,
      },
    });
  }
}

/**
 * 从 where 项中移除指定值；若无剩余值则从列表中删除该项
 */
function removeWhereValue(list: IWhereItem[], whereItem: IWhereItem, value: number | string) {
  const valueStr = (whereItem.value || []).map(String);
  const valueIndex = valueStr.indexOf(String(value));
  if (valueIndex === -1) {
    return;
  }

  if (valueStr.length === 1) {
    const index = list.indexOf(whereItem);
    if (index !== -1) {
      list.splice(index, 1);
    }
  } else {
    whereItem.value.splice(valueIndex, 1);
    if (whereItem.value.length === 1 && whereItem.options) {
      // 只剩一个值时，删除 OR 关系
      delete whereItem.options.group_relation;
    }
  }
}

export const traceWhereFormatter = (where: IWhereItem[]) => {
  if (!Array.isArray(where)) {
    return [];
  }
  return where.filter(Boolean).map(item => ({
    key: item.key,
    method: item?.operator || item?.method || '',
    value: item.value,
    condition: ECondition.and,
    options: item?.options || {},
  })) as INormalWhere[];
};
export const traceWhereChangeFormatter = (where: INormalWhere[]) => {
  const traceWhere = where
    .filter(item => !!item)
    .map(item => ({
      key: item.key,
      operator: item.method,
      value: item.value,
      options: item?.options || undefined,
    }));
  return traceWhere;
};
export const equalWhere = (source: INormalWhere[], target: INormalWhere[]) => {
  let result = true;
  let index = -1;
  if (target.length !== source.length) {
    return false;
  }
  for (const s of source) {
    index += 1;
    const sItem = s;
    const tItem = target[index];
    if (!tItem) {
      result = false;
      break;
    }
    if (
      !(
        sItem?.key === tItem?.key &&
        sItem?.method === tItem?.method &&
        sItem?.operator === tItem?.operator &&
        sItem?.options?.is_wildcard === tItem?.options?.is_wildcard &&
        sItem?.options?.group_relation === tItem?.options?.group_relation &&
        JSON.stringify(sItem?.value || []) === JSON.stringify(tItem?.value || [])
      )
    ) {
      result = false;
      break;
    }
  }
  return result;
};

/**
 * 字节量字段的 tag 展示文案：把 [起始, 结束] 按字节单位格式化后用 ~ 连接
 * @param value - 范围值，数值以 baseUnit 为单位
 * @param baseUnit - 字段的基础单位（如 B / KiB），决定原始值的含义
 */
export function getBytesDisplay(value: Array<number | string>, baseUnit: TBytesBaseUnit = 'B') {
  const str = value.map(v => (v ? `${formatBytes(Number(v), baseUnit)}` : `0${baseUnit}`)).join('~');
  return str;
}

/**
 * 耗时字段的 tag 展示文案：把 [起始, 结束] 按时间单位格式化后用 ~ 连接
 * @param value - 范围值，数值以 baseUnit 为单位
 * @param baseUnit - 字段的基础单位（如 μs / ms / ns），决定原始值的含义
 */
export function getDurationDisplay(value: Array<number | string>, baseUnit: TDurationBaseUnit = 'μs') {
  const str = value.map(v => (v ? `${formatDuration(Number(v), baseUnit)}` : `0${baseUnit}`)).join('~');
  return str;
}

export function getTopDocument(node = document) {
  let currentRoot = node.getRootNode();
  let nodeTemp: any = node;
  // 递归穿透 Shadow Host
  while (currentRoot !== document) {
    // 如果当前根是 Shadow Root，则向上找到宿主元素（Shadow Host）
    if (currentRoot instanceof ShadowRoot) {
      nodeTemp = currentRoot.host;
      currentRoot = nodeTemp.getRootNode();
    } else {
      break;
    }
  }
  // 返回最终的顶层 document
  return currentRoot === document ? document : currentRoot;
}
/**
 * 判断元素是否在视口中可见且无遮挡
 * @param {HTMLElement} element - 要检查的元素
 * @returns {boolean} - 元素是否可见
 */
export function isElementVisibleAndUnobstructed(element) {
  if (!element) return false;
  // 获取元素的位置信息
  const rect = element.getBoundingClientRect();
  // 检查元素是否在视口中
  const isInViewport =
    rect.top >= 0 &&
    rect.left >= 0 &&
    rect.bottom <= (window.innerHeight || getTopDocument().documentElement.clientHeight) &&
    rect.right <= (window.innerWidth || getTopDocument().documentElement.clientWidth);

  if (!isInViewport) return false;
  // 检查元素是否被其他元素遮挡
  const centerX = rect.left + rect.width / 2;
  const centerY = rect.top + rect.height / 2;
  const elementAtCenter = (element?.getRootNode?.() || document).elementFromPoint(centerX, centerY);
  // 检查中心点是否属于当前元素或其子元素
  return element.contains(elementAtCenter);
}

export function triggerShallowRef<T>(shallowRef: ShallowRef<T>) {
  if (typeof shallowRef.value === 'object') {
    shallowRef.value = JSON.parse(JSON.stringify(shallowRef.value));
  }
}

/* 通配符字段key */
export const WILDCARD_KEY = 'is_wildcard';
/* 组件关系字段key */
export const GROUP_RELATION_KEY = 'group_relation';
/* 存在/不存在的key */
export const EXISTS_KEYS = ['exists', 'not exists'];
/* 不需要显示值选择的操作符 */
export const NOT_VALUE_METHODS = ['exists', 'not exists'];
/* 默认组件关系 */
export const DEFAULT_GROUP_RELATION = 'OR';
/* 空值的id和name */
export const NULL_VALUE_NAME = `- ${window.i18n.t('空')} -`;
export const NULL_VALUE_ID = '';

/** 将级联选择器的二维数组值序列化为 JSON 字符串（用于存储到 filter item 的 id） */
export const setCascadeValueSplit = (value: string[]): string => {
  try {
    return JSON.stringify(value);
  } catch (_error) {
    return '';
  }
};
/** 将级联选择器存储的 JSON 字符串反序列化为二维数组 */
export const getCascadeValueSplit = (value: string): string[] => {
  try {
    return JSON.parse(value);
  } catch (_error) {
    return [];
  }
};
