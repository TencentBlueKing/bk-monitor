/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import type { ConsitionItem } from './store.type';
import type { QueryResultState, FieldConfigurationState, IndexSetOption } from './retrieval-state.type';
import { createMemoryHistory, createRouter, RouteLocationNormalizedLoadedGeneric } from 'vue-router';

import { handleTransformToTimestamp } from '@/shared/ui/time-range/utils';
import { storeCacheService } from '@/platform/persistence/index';

import { type RouteParams, BK_LOG_STORAGE, FieldInfoItemArgs } from './store.type.ts';
import RouteUrlResolver from './url-resolver';

import type { TimeRangeType } from '@/shared/ui/time-range/time-range';

const DEFAULT_FIELDS_WIDTH = 200;

export const logSourceField = () => {
  return {
    description: null,
    es_doc_values: false,
    field_alias: '',
    field_name: window.mainComponent.$t('日志来源'),
    field_operator: [],
    field_type: 'union',
    filterExpand: false,
    filterVisible: false,
    is_analyzed: false,
    is_display: false,
    is_editable: false,
    minWidth: 0,
    tag: 'union-source',
    width: 230,
  };
};

export const indexSetClusteringData = {
  // 日志聚类参数
  name: '',
  is_active: true,
  extra: {
    collector_config_id: null,
    signature_switch: false,
    clustering_field: '',
  },
};

export const routeQueryKeys = [
  'addition',
  'bizId',
  'end_time',
  'keyword',
  'spaceUid',
  'start_time',
  'timezone',
  'unionList',
];

const BkLogGlobalStorageKey = 'STORAGE_KEY_BKLOG_GLOBAL';

export { BkLogGlobalStorageKey };

const mirrorStorageToIndexedDB = (key: string, value: any) => {
  storeCacheService.setLocalStorageMirror(key, value).catch(error => {
    console.warn('[store-cache] mirror localStorage failed', key, error);
  });
};

const updateLocalstorage = (val: any) => {
  try {
    const storageValue = window.localStorage.getItem(BkLogGlobalStorageKey) ?? '{}';
    const jsonVal = JSON.parse(storageValue);
    Object.assign(jsonVal, val);
    localStorage.setItem(BkLogGlobalStorageKey, JSON.stringify(jsonVal));
    mirrorStorageToIndexedDB(BkLogGlobalStorageKey, jsonVal);
  } catch (e) {
    console.error(e);
  }
};

const getUrlArgs = (_route?: Pick<RouteLocationNormalizedLoadedGeneric, 'query' | 'params'>) => {
  let urlResolver: RouteUrlResolver | null = null;

  if (_route) {
    urlResolver = new RouteUrlResolver({ route: _route });
    urlResolver.setResolver('from', () => {
      return _route.query.from;
    });

    urlResolver.setResolver('index_id', () => {
      // #if MONITOR_APP !== 'apm' && MONITOR_APP !== 'trace'
      return _route.params.indexId ? `${_route.params.indexId}` : '';
      // #else
      // #code return _route.query.indexId ? `${_route.query.indexId}` : '';
      // #endif
    });
  } else {
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        {
          path: '/',
          redirect: 'retrieve',
          meta: {
            title: '检索',
            navId: 'retrieve',
          },
        },
        {
          name: 'retrieve',
          path: '/retrieve/:indexId?',
          component: () => null,
          children: [],
        },
        {
          path: '/:pathMatch(.*)*',
          component: () => null,
        },
      ],
    });

    const hash = window.location.hash.replace(/^#/, '');
    const route = router.resolve(hash);
    urlResolver = new RouteUrlResolver({ route: route });
    urlResolver.setResolver('index_id', () => {
      // #if MONITOR_APP !== 'apm' && MONITOR_APP !== 'trace'
      return route.params.indexId ? `${route.params.indexId}` : '';
      // #else
      // #code return route.query.indexId ? `${route.query.indexId}` : '';
      // #endif
    });

    urlResolver.setResolver('from', () => {
      return route.query.from;
    });
  }

  const result = urlResolver.convertQueryToStore<RouteParams>();

  const storageKeys: [keyof RouteParams, string, (value: RouteParams[keyof RouteParams]) => unknown][] = [
    ['search_mode', BK_LOG_STORAGE.SEARCH_TYPE, () => (result.search_mode === 'sql' ? 1 : 0)],
    ['bizId', BK_LOG_STORAGE.BK_BIZ_ID, () => result.bizId],
    ['spaceUid', BK_LOG_STORAGE.BK_SPACE_UID, () => result.spaceUid],
  ];

  const storageValue = storageKeys.reduce((out, [key, storageKey, fn]) => {
    if (result[key] !== undefined) {
      out[storageKey] = fn?.(result[key]);
    }
    return out;
  }, {} as Record<string, unknown>);

  updateLocalstorage(storageValue);
  return result;
};

// eslint-disable-next-line import/no-mutable-exports
let urlArgs = getUrlArgs();

const updateURLArgs = (route: RouteLocationNormalizedLoadedGeneric) => {
  urlArgs = getUrlArgs(route);
  return urlArgs;
};

export { urlArgs, updateURLArgs };

export const getDefaultRetrieveParams = (defaultValue?: { spaceUid: any; bkBizId: any; search_mode: string; }|undefined) => {
  return Object.assign(
    {
      keyword: '',
      host_scopes: { modules: [], ips: '', target_nodes: [], target_node_type: '' },
      ip_chooser: {},
      addition: [] as ConsitionItem[],
      sort_list: [] as [string, string][],
      begin: 0,
      size: 50,
      interval: 'auto',
      timezone: 'Asia/Shanghai',
      search_mode: 'ui',
      retrieve_type: 'normal',
      scene_active: '',
      scene_filter_values: {},
      isSceneFilterChanged: false,
    },
    defaultValue,
    urlArgs,
  );
};

export const getDefaultDatePickerValue = () => {
  const datePickerValue = ['now-15m', 'now'];
  const format = localStorage.getItem('SEARCH_DEFAULT_TIME_FORMAT') ?? 'YYYY-MM-DD HH:mm:ss';
  mirrorStorageToIndexedDB('SEARCH_DEFAULT_TIME_FORMAT', format);
  const [startTime, endTime] = handleTransformToTimestamp(datePickerValue as TimeRangeType, format);

  return { datePickerValue, start_time: startTime, end_time: endTime, format };
};

export const DEFAULT_RETRIEVE_PARAMS = getDefaultRetrieveParams();
export const DEFAULT_DATETIME_PARAMS = getDefaultDatePickerValue();

export const IndexSetQueryResult: QueryResultState = {
  is_loading: false,
  is_pagination_loading: false,
  exception_msg: '',
  indexedDBFailure: undefined,
  is_error: false,
  search_count: 0,
  aggregations: {},
  _shards: {},
  total: 0,
  took: 0,
  // list is intentionally kept for standalone related-log pages and non-cache flows.
  // Main retrieve results are stored in IndexedDB and referenced by row_keys.
  list: [],
  origin_log_list: [],
  row_keys: [],
  row_query_key: '',
  cached_count: 0,
  aggs: {},
  fields: [],
};

export const IndexFieldInfo: FieldConfigurationState = {
  is_loading: false,
  field_scope: '',
  field_meta_version: 0,
  display_fields: [],
  sort_list: [],
  default_sort_list: [],
  time_field: '',
  time_field_type: '',
  time_field_unit: '',
  config: [],
  config_id: 0,
  last_eggs_request_token: null,
  custom_config: {
    grade_options: {
      disabled: false,
      type: 'normal',
      field: null,
      settings: [],
    },
  },
  user_custom_config: {
    filterSetting: [],
    displayFields: [],
    fieldsWidth: {},
    filterAddition: [],
  },
};

export const IndexsetItemParams = { ...DEFAULT_RETRIEVE_PARAMS };
export const IndexItem = {
  ids: (urlArgs.unionList?.length ? [...urlArgs.unionList] : [urlArgs.index_id]).filter(
    (t): t is string => t !== '' && t !== undefined && t !== null,
  ),
  isUnionIndex: urlArgs.unionList?.length ?? false,
  items: [] as IndexSetOption[],
  catchUnionBeginList: [] as IndexSetOption[],
  selectIsUnionSearch: urlArgs.unionList?.length ?? false,
  pid: Array.isArray((urlArgs as any).pid) ? (urlArgs as any).pid : (urlArgs as any).pid ? [(urlArgs as any).pid] : [],
  chart_params: {
    activeGraphCategory: 'table',
    chartActiveType: 'table',
    dimensions: [],
    sql: '',
    xFields: [],
    yFields: [],
    // 这里的fromCollectionActiveTab用于标识当前来自收藏的点击操作是否已经激活图表分析Tab
    // 这里每次的收藏选择应该只会激活一次
    fromCollectionActiveTab: undefined,
  },
  ...IndexsetItemParams,
  ...DEFAULT_DATETIME_PARAMS,
};

/**
 * 创建字段项
 */
export const createFieldItem = (fieldName: string, fieldType = 'object', args: FieldInfoItemArgs = {}) => {
  return {
    field_type: fieldType,
    field_name: fieldName,
    field_alias: '',
    is_display: false,
    is_editable: true,
    tag: '',
    origin_field: '',
    es_doc_values: true,
    is_analyzed: true,
    is_virtual_obj_node: true,
    field_operator: [],
    is_built_in: true,
    is_case_sensitive: false,
    tokenize_on_chars: '',
    description: '',
    filterVisible: true,
    is_virtual_alias_field: false,
    ...args,
  };
};

/**
 * 获取缓存配置
 * @param values 默认填充值
 * @returns
 */
export const getStorageOptions = (values?: any) => {
  const storageValue = window.localStorage.getItem(BkLogGlobalStorageKey) ?? '{}';
  let storage: Record<string, unknown> = {};
  if (storageValue) {
    try {
      storage = JSON.parse(storageValue);
      let update = false;

      // 如果传入了默认值，判定是否为SpaceUid或BizId
      // 如果是，则将其赋值到storage中，并删除传入的值
      // bizId 和 spaceUid通过iframe传入
      if (values?.[BK_LOG_STORAGE.BK_SPACE_UID] || values?.[BK_LOG_STORAGE.BK_BIZ_ID]) {
        Object.assign(storage, values);
        delete values[BK_LOG_STORAGE.BK_SPACE_UID];
        delete values[BK_LOG_STORAGE.BK_BIZ_ID];
      }

      for (const key of Object.keys(values ?? {})) {
        if (values[key] !== undefined && values[key] !== null) {
          update = true;
          Object.assign(storage, { [key]: values[key] });
        }
      }

      // 对旧版缓存进行还原操作
      // 映射旧版配置到新版key，同时移除旧版key
      const OLD_TO_NEW = [
        ['fieldSetting', BK_LOG_STORAGE.FIELD_SETTING],
        ['indexSetActiveTab', BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB],
        ['isLimitExpandView', BK_LOG_STORAGE.IS_LIMIT_EXPAND_VIEW],
        ['searchType', BK_LOG_STORAGE.SEARCH_TYPE],
        ['showFieldAlias', BK_LOG_STORAGE.SHOW_FIELD_ALIAS],
        ['tableAllowEmptyField', BK_LOG_STORAGE.TABLE_ALLOW_EMPTY_FIELD],
        ['tableJsonFormat', BK_LOG_STORAGE.TABLE_JSON_FORMAT],
        ['tableJsonFormatDepth', BK_LOG_STORAGE.TABLE_JSON_FORMAT_DEPTH],
        ['tableLineIsWrap', BK_LOG_STORAGE.TABLE_LINE_IS_WRAP],
        ['tableShowRowIndex', BK_LOG_STORAGE.TABLE_SHOW_ROW_INDEX],
        ['textEllipsisDir', BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR],
      ];
      for (const [k1, k2] of OLD_TO_NEW) {
        if (storage[k1] !== undefined) {
          storage[k2] = storage[k1];
          delete storage[k1];
          update = true;
        }
      }

      const BIZ_SPACE_ID = [
        ['space_uid', BK_LOG_STORAGE.BK_SPACE_UID],
        ['bk_biz_id', BK_LOG_STORAGE.BK_BIZ_ID],
      ];
      for (const [k1, k2] of BIZ_SPACE_ID) {
        const oldVal = localStorage.getItem(k1);
        if (oldVal !== undefined && oldVal !== null) {
          storage[k2] = oldVal;
          localStorage.removeItem(k1);
          update = true;
        }
      }

      if (update === true) {
        window.localStorage.setItem(BkLogGlobalStorageKey, JSON.stringify(storage));
      }
      mirrorStorageToIndexedDB(BkLogGlobalStorageKey, storage);
    } catch (e) {
      console.error(e);
    }
  }

  let activeTab = 'single';

  if (urlArgs[BK_LOG_STORAGE.FAVORITE_ID]) {
    activeTab = 'favorite';
  }

  if (urlArgs[BK_LOG_STORAGE.HISTORY_ID]) {
    activeTab = 'history';
  }

  const result = {
    [BK_LOG_STORAGE.TABLE_LINE_IS_WRAP]: false,
    [BK_LOG_STORAGE.TABLE_JSON_FORMAT]: false,
    [BK_LOG_STORAGE.TABLE_JSON_FORMAT_DEPTH]: 1,
    [BK_LOG_STORAGE.TABLE_SHOW_ROW_INDEX]: false,
    [BK_LOG_STORAGE.TABLE_ALLOW_EMPTY_FIELD]: false,
    [BK_LOG_STORAGE.IS_LIMIT_EXPAND_VIEW]: false,
    [BK_LOG_STORAGE.SHOW_FIELD_ALIAS]: true,
    [BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR]: 'end',
    [BK_LOG_STORAGE.SEARCH_TYPE]: 0,
    [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: activeTab,
    [BK_LOG_STORAGE.FAVORITE_ID]: urlArgs[BK_LOG_STORAGE.FAVORITE_ID],
    [BK_LOG_STORAGE.HISTORY_ID]: urlArgs[BK_LOG_STORAGE.HISTORY_ID],
    [BK_LOG_STORAGE.FIELD_SETTING]: {
      show: true,
      width: DEFAULT_FIELDS_WIDTH,
    },
    [BK_LOG_STORAGE.LAST_INDEX_SET_ID]: {} as Record<string, string[]>,
    [BK_LOG_STORAGE.COMMON_SPACE_ID_LIST]: [] as number[],
    [BK_LOG_STORAGE.TABLE_SHOW_SOURCE_FIELD]: false,
    [BK_LOG_STORAGE.TABLE_SHOW_COLLECTOR_FIELD]: false,
    [BK_LOG_STORAGE.RESULT_DISPLAY_LINES]: 3,
    [BK_LOG_STORAGE.SCENE_DISPLAY_FIELDS]: {} as Record<string, Record<string, [string, string][] | null>>,
    ...storage,
  };
  return result as typeof result & {
    [BK_LOG_STORAGE.BK_BIZ_ID]?: string;
    [BK_LOG_STORAGE.BK_SPACE_UID]?: string;
    [BK_LOG_STORAGE.TREND_CHART_IS_FOLD]?: boolean;
    [BK_LOG_STORAGE.CACHED_BATCH_LIST]?: { startValue: number; endValue: number; start: number; end: number }[];
  };
};
