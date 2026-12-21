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
import { shallowRef } from 'vue';
import type { Ref } from 'vue';

import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';

import { EMethod, EMode } from '../../../components/retrieval-filter/typing';
import { mergeWhereList } from '../../../components/retrieval-filter/utils';
import { intTimestampStr } from '../../../components/time-range/utils';
import { useRumExploreStore } from '../../../store/modules/rum-explore';
import { tryURLDecode, tryURLDecodeParse } from '../../trace-explore/utils';
import { type RumEllipsisModeType, RumModeEnum } from '../constants';
import { generateQueryString } from '../services/rum-search';

import type { IWhereItem } from '../../../components/retrieval-filter/typing';
import type { TimeRangeType } from '../../../components/time-range/utils';
import type { IRumCommonParams, IRumFilter, RumModeType } from '../typings';

interface IUseRumQueryOptions {
  ellipsisMode: Readonly<Ref<RumEllipsisModeType>>;
  /** 由快捷筛选等区域附加的查询条件，与检索条件区的条件合并后一起下发 */
  extraFilters: Ref<IRumFilter[]>;
}

const FULL_TEXT_KEY = '*';

const EMPTY_COMMON_PARAMS: IRumCommonParams = {
  app_name: '',
  mode: RumModeEnum.SPAN,
  query_string: '',
  filters: [],
};

/**
 * @description 管理检索条件、查询触发及 URL 同步。
 *
 * commonParams 只在 handleQuery 时整体替换，编辑检索条件不会立即发起查询。
 * 可复现的查询状态会同步到 URL，方便刷新和分享。
 * @param options 检索依赖的附加筛选条件和当前展示省略方式
 * @returns 检索状态、查询操作和 URL 同步方法
 */
export const useRumQuery = ({ extraFilters, ellipsisMode }: IUseRumQueryOptions) => {
  const { t } = useI18n();
  const route = useRoute();
  const router = useRouter();
  const store = useRumExploreStore();

  const filterMode = shallowRef<EMode>(EMode.ui);
  /** UI 模式条件 */
  const where = shallowRef<IWhereItem[]>([]);
  /** 常驻筛选条件 */
  const commonWhere = shallowRef<IWhereItem[]>([]);
  /** 语句模式条件 */
  const queryString = shallowRef('');
  /** 是否展示常驻筛选入口，默认展开，用户收起后写入 URL 以便复现 */
  const showResidentBtn = shallowRef(true);
  /** 从 URL 带入的收藏 id */
  const urlFavoriteId = shallowRef<null | number>(null);

  const commonParams = shallowRef<IRumCommonParams>({ ...EMPTY_COMMON_PARAMS });
  /** 生成查询字符串中 */
  const generateQueryStringLoading = shallowRef(false);
  /**
   * Session / View / Span 共用的常驻筛选缓存。
   * 只在用户改当前 tab 上已有字段时增删；目标 tab 没有的 key 不参与检索，但留在这里。
   */
  const residentValueCache = shallowRef<Record<string, IWhereItem>>({});
  /**
   * Session / View / Span 共用的检索条件缓存（UI 模式 where）。
   * 切 tab 时按目标 tab 的可检索字段过滤生效；目标 tab 没有的 key 不参与检索，但留在这里。
   */
  const whereValueCache = shallowRef<IWhereItem[]>([]);

  /** UI 的全文标签不是存储字段，按字面短语检索，避免选择器中的冒号和括号被解析成语法。 */
  function buildUiQuery() {
    const merged = mergeWhereList(where.value || [], commonWhere.value || []) as IRumFilter[];
    const filters: IRumFilter[] = [];
    const phrases: string[] = [];
    for (const item of merged) {
      if (item.key !== FULL_TEXT_KEY) {
        filters.push(item);
        continue;
      }
      for (const value of item.value) {
        if (String(value).trim()) phrases.push(`"${String(value).replace(/["\\]/g, '\\$&')}"`);
      }
    }
    return { filters: [...filters, ...extraFilters.value], query_string: phrases.join(' AND ') };
  }

  function handleQuery() {
    commonParams.value = {
      app_name: store.appName,
      mode: store.mode,
      ...(filterMode.value === EMode.queryString
        ? { query_string: queryString.value, filters: extraFilters.value }
        : buildUiQuery()),
    };
    setUrlParams();
  }

  /**
   * 取当前 URL 上的详情抽屉参数：详情打开期间原样带上，避免检索态同步把详情缓存冲掉；
   * 详情关闭后不再携带，让 URL 自然清掉残留的 false / null（关闭当次由页面显式传入覆盖）。
   */
  function pickDetailQuery(): Record<string, string> {
    const { detailShow, detailContext } = route.query;
    if (detailShow !== 'true' || typeof detailContext !== 'string') return {};
    return { detailShow, detailContext };
  }

  /** 当前可复现的查询状态对应的 URL 参数，setUrlParams 与新开页共用，避免两边字段不同步 */
  function buildUrlQuery(params?: Record<string, string>): Record<string, string> {
    const query: Record<string, string> = {
      mode: store.mode,
      app_name: encodeURIComponent(store.appName || ''),
      // 时间范围按分享组件的通用约定拆成 from / to（裸值交给 router 编码），供临时分享等通用组件直接读取
      from: `${store.timeRange[0] ?? ''}`,
      to: `${store.timeRange[1] ?? ''}`,
      refreshInterval: `${store.refreshInterval}`,
      filterMode: filterMode.value,
      spanType: store.spanType,
      timezone: encodeURIComponent(store.timezone),
      where: encodeURIComponent(JSON.stringify(where.value)),
      commonWhere: encodeURIComponent(JSON.stringify(commonWhere.value)),
      queryString: encodeURIComponent(queryString.value),
      showResidentBtn: `${showResidentBtn.value}`,
      ellipsisMode: ellipsisMode.value,
      // 记录用户意图而非当前生效值，避免把回落的 default_sort 固化成显式排序
      sortBy: encodeURIComponent(JSON.stringify(store.userSort)),
      ...pickDetailQuery(),
      ...(params || {}),
    };
    if (urlFavoriteId.value) {
      query.favorite_id = `${urlFavoriteId.value}`;
    }
    return query;
  }

  function setUrlParams(params?: Record<string, string>) {
    router.replace({ query: buildUrlQuery(params) }).catch(() => {
      // 相同路由重复跳转会 reject，这里忽略即可
    });
  }

  /**
   * 从 URL 还原时间范围：优先早期把整个数组存在 timeRange 里的旧参数，没有时再用分享组件通用的 from / to
   * （裸值，数字串按毫秒时间戳还原，其余按相对表达式 / 日期串原样透传）。
   * 旧分享 token 会同时带上页面真实的 timeRange 与弹窗按缺省近 1 小时写入的 from / to，此时 timeRange 才是原页面范围。
   */
  function parseUrlTimeRange(query: Record<string, string>): TimeRangeType | undefined {
    const legacy = tryURLDecodeParse<TimeRangeType>(query.timeRange, undefined);
    if (Array.isArray(legacy) && legacy[0] && legacy[1]) return legacy;
    // from / to 是通用约定，重复参数（?from=a&from=b）会解析成数组，非字符串一律忽略
    const { from, to } = query as Record<string, unknown>;
    if (typeof from === 'string' && typeof to === 'string' && from && to) {
      return [intTimestampStr(from) ?? from, intTimestampStr(to) ?? to];
    }
    return undefined;
  }

  /** 从 URL 恢复查询状态，在应用列表就绪前调用 */
  function initFromUrl() {
    const query = route.query as Record<string, string>;
    const urlSort = tryURLDecodeParse<null | string[]>(query.sortBy, null);
    store.init({
      mode: (query.mode as RumModeType) || RumModeEnum.SPAN,
      appName: tryURLDecode(query.app_name),
      timeRange: parseUrlTimeRange(query),
      timezone: tryURLDecode(query.timezone) || window.timezone,
      refreshInterval: query.refreshInterval ? Number(query.refreshInterval) : -1,
      spanType: query.spanType || '',
      // 三态透传：null 待视图配置就绪后回落 default_sort，[] 表示明确不排序
      sortParams: urlSort,
    });
    filterMode.value = (query.filterMode as EMode) || EMode.ui;
    where.value = tryURLDecodeParse<IWhereItem[]>(query.where, []);
    whereValueCache.value = cloneWhereList(where.value);
    commonWhere.value = tryURLDecodeParse<IWhereItem[]>(query.commonWhere, []);
    residentValueCache.value = buildResidentValueCache(commonWhere.value);
    queryString.value = tryURLDecode(query.queryString);
    if (typeof query.showResidentBtn === 'undefined') {
      showResidentBtn.value = true;
    } else {
      showResidentBtn.value = tryURLDecodeParse<boolean>(query.showResidentBtn, false);
    }
    urlFavoriteId.value = query.favorite_id ? Number(query.favorite_id) : null;
  }

  function clearQuery() {
    where.value = [];
    commonWhere.value = [];
    queryString.value = '';
    residentValueCache.value = {};
    whereValueCache.value = [];
    handleQuery();
  }

  /** 用当前 tab 的常驻字段解释这次编辑：填了的 key 覆盖缓存，从已生效条件里清掉的 key 才删除。 */
  function syncResidentValueCache(next: IWhereItem[], residentKeys: string[]) {
    const previousKeys = new Set((commonWhere.value || []).map(item => item.key));
    const nextKeys = new Set(next.map(item => item.key));
    const residentKeySet = new Set(residentKeys);
    const cache: Record<string, IWhereItem> = { ...residentValueCache.value };
    for (const item of next) {
      if (!item?.key) continue;
      cache[item.key] = cloneResidentWhereItem(item);
    }
    for (const key of previousKeys) {
      if (residentKeySet.has(key) && !nextKeys.has(key)) delete cache[key];
    }
    residentValueCache.value = cache;
  }

  /** 用当前 tab 的可检索字段把生效条件写回共用缓存：这些字段以当前值为准，其它字段保留。 */
  function saveWhereValueCache(fieldKeys: string[]) {
    const keySet = new Set([...fieldKeys, FULL_TEXT_KEY]);
    const nextKeys = new Set((where.value || []).map(item => item?.key));
    const kept = whereValueCache.value.filter(item => !keySet.has(item.key) && !nextKeys.has(item.key));
    whereValueCache.value = [...kept, ...cloneWhereList(where.value)];
  }

  /** 按目标 tab 的可检索字段取出缓存条件；没有的 key 不返回，缓存本身不动。 */
  function projectWhere(fieldKeys: string[]) {
    const keySet = new Set([...fieldKeys, FULL_TEXT_KEY]);
    return whereValueCache.value.filter(item => keySet.has(item.key)).map(item => cloneResidentWhereItem(item));
  }

  function clearWhereValueCache() {
    whereValueCache.value = [];
  }

  /** 按目标 tab 的常驻字段顺序取出缓存；没有的 key 不返回，缓存本身不动。 */
  function projectResidentWhere(residentKeys: string[]) {
    const cache = residentValueCache.value;
    const projected: IWhereItem[] = [];
    const seen = new Set<string>();
    for (const key of residentKeys) {
      const item = cache[key];
      if (!item || seen.has(key)) continue;
      seen.add(key);
      projected.push(cloneResidentWhereItem(item));
    }
    return projected;
  }

  function clearResidentValueCache() {
    residentValueCache.value = {};
  }

  function snapshotResidentValueCache() {
    return { ...residentValueCache.value };
  }

  /** 把快照里指定 key 写回缓存，用于「字段从常驻列表移除」而不是用户清空值。 */
  function restoreResidentValueCache(snapshot: Record<string, IWhereItem>, keys: string[]) {
    if (!keys.length) return;
    const cache: Record<string, IWhereItem> = { ...residentValueCache.value };
    for (const key of keys) {
      const item = snapshot[key];
      if (!item) continue;
      cache[key] = cloneResidentWhereItem(item);
    }
    residentValueCache.value = cache;
  }

  /**
   * 维度面板 / 表格单元格点击后追加检索条件。
   * @param isMergeSameKey 同字段的等于、不等于条件是否合并，表格里的「添加/排除」需要
   */
  function addCondition(condition: IWhereItem, isMergeSameKey = false) {
    if (filterMode.value === EMode.ui) {
      const nextWhere =
        condition.value?.[0] === 'undefined'
          ? mergeWhereList(
              where.value,
              [
                {
                  ...condition,
                  value: [],
                  operator: condition.operator === 'equal' ? 'not exists' : 'exists',
                },
              ],
              isMergeSameKey
            )
          : mergeWhereList(where.value, [condition], isMergeSameKey);
      // 条件已存在（同字段同操作符且值已包含）时 where 无变化，跳过检索避免重复请求
      if (JSON.stringify(nextWhere) === JSON.stringify(where.value)) return;
      where.value = nextWhere;
    } else {
      const isEq = condition.operator === EMethod.eq;
      const preStr = queryString.value ? `${queryString.value} ${isEq ? 'AND' : 'AND NOT'}` : `${isEq ? '' : 'NOT'}`;
      queryString.value = `${preStr} ${condition.key}: "${condition.value?.[0]}"`;
    }
    handleQuery();
  }

  async function generateQueryStringFn() {
    const { filters, query_string: fullText } = buildUiQuery();
    // 无条件时后端会返回空语句，直接短路省掉一次请求与 loading 抖动
    if (filters.length) {
      generateQueryStringLoading.value = true;
      const res = await generateQueryString({
        app_name: store.appName,
        mode: store.mode,
        filters,
      }).catch(() => null);
      generateQueryStringLoading.value = false;
      return res && fullText ? `${fullText} AND ${res}` : res;
    }
    return fullText;
  }

  async function modeChange(mode: EMode) {
    const str = await generateQueryStringFn();
    filterMode.value = mode;
    queryString.value = str || '';
    handleQuery();
  }

  async function copyWhere() {
    const str = await generateQueryStringFn();
    if (str) {
      copyText(str, msg => {
        Message({
          message: msg,
          theme: 'error',
        });
        return;
      });
      Message({
        message: t('复制成功'),
        theme: 'success',
      });
    }
  }

  function whereChange(val: IWhereItem[]) {
    where.value = val;
    handleQuery();
  }

  /** 常驻筛选入口的展开/收起：只影响展示，不触发查询，但需要同步到 URL 保持复现一致 */
  function showResidentChange(val: boolean) {
    showResidentBtn.value = val;
    setUrlParams();
  }

  /** 语句模式下检索内容变更：与 whereChange 对齐，实时触发查询 */
  function queryStringChange(val: string) {
    queryString.value = val;
    handleQuery();
  }

  return {
    commonParams,
    commonWhere,
    filterMode,
    queryString,
    showResidentBtn,
    urlFavoriteId,
    where,
    generateQueryStringLoading,
    addCondition,
    buildUrlQuery,
    clearQuery,
    handleQuery,
    initFromUrl,
    setUrlParams,
    copyWhere,
    modeChange,
    generateQueryStringFn,
    whereChange,
    showResidentChange,
    queryStringChange,
    syncResidentValueCache,
    projectResidentWhere,
    clearResidentValueCache,
    snapshotResidentValueCache,
    restoreResidentValueCache,
    saveWhereValueCache,
    projectWhere,
    clearWhereValueCache,
  };
};

function buildResidentValueCache(items: IWhereItem[]) {
  const cache: Record<string, IWhereItem> = {};
  if (!Array.isArray(items)) return cache;
  for (const item of items) {
    if (!item?.key) continue;
    cache[item.key] = cloneResidentWhereItem(item);
  }
  return cache;
}

function cloneResidentWhereItem(item: IWhereItem): IWhereItem {
  return {
    ...item,
    value: Array.isArray(item.value) ? [...item.value] : [],
    ...(item.options ? { options: { ...item.options } } : {}),
  };
}

function cloneWhereList(items: IWhereItem[]): IWhereItem[] {
  return (Array.isArray(items) ? items : []).map(item => cloneResidentWhereItem(item));
}
