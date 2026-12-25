/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { ServicesInstance } from '@/platform/services';

import axios from 'axios';
import { toRaw } from 'vue';

import { parsePermissionFailure } from '@/platform/http/permission';
import { permissionDescription, presentPermission } from '@/shared/lib/permission-actions';
import i18n from '@/platform/i18n/i18n';
import { parseBigNumberList } from '@/shared/lib/util';
import { handleTransformToTimestamp } from '@/shared/ui/time-range/utils';
import {
  retrieveFieldCacheService,
  retrieveRowCacheService,
  retrieveSearchWorkerService,
  storageHealthService,
  storeCacheService,
} from '@/platform/persistence/index';
// import { logRetrieveSearchIngest } from '@/platform/persistence/utils/retrieve-search-ingest.logger.ts';
import { normalizeRetrieveFields } from '@/platform/persistence/utils/retrieve-field-meta';
import { normalizeSearchTotal } from '@/platform/persistence/utils/normalize-search-total';
import { getDefaultGradeOption } from '@/features/retrieval/core/grade-options';

import { formatAdditionalFields, getCommonFilterAdditionWithValues, isSceneRetrieve } from '../helper.ts';
import { reportRouteLog } from '../modules/report-helper.ts';

const querySessions = new WeakMap();
const querySession = (application) => {
  // Pinia devtools wraps each action receiver in a new Proxy; $state keeps the owner stable.
  const owner = toRaw(application.$state);
  let session = querySessions.get(owner);
  if (!session) {
    session = {
      dateFieldSortList: [],
      currentRetrieveRowQueryKey: '',
      currentMainSearchRequestId: '',
      fieldInfoRequestPromises: new Map(),
      fieldInfoVersion: 0,
      activeFieldInfoKey: null,
      searchIntentVersion: 0,
    };
    querySessions.set(owner, session);
  }
  return session;
};

const getCookie = (name) => {
  const matched = document.cookie.match(new RegExp(`(?:^|; )${name}=([^;]*)`));
  return matched ? decodeURIComponent(matched[1]) : '';
};

const buildSearchRequestHeaders = (state) => {
  const headers = {
    'Content-Type': 'application/json',
    'X-Requested-With': 'XMLHttpRequest',
  };
  const csrfToken = getCookie('bklog_csrftoken');
  if (csrfToken) {
    headers['X-CSRFToken'] = csrfToken;
  }
  if (state.spaceUid) {
    headers['X-Bk-Space-Uid'] = state.spaceUid;
  }
  if (state.indexItem?.timezone) {
    headers['X-BKLOG-TIMEZONE'] = state.indexItem.timezone;
  }
  return headers;
};

const isSearchRequestCanceled = (error) =>
  error?.code === 'ERR_CANCELED' || error?.name === 'AbortError' || error?.message === 'Search request canceled';

// 检索接口 total 只用于结果集自身，不覆盖 requestSearchTotal 写入的总趋势总数
const normalizeResultTotal = (total) => normalizeSearchTotal(total);

// 展示用总数：优先本次有效值，否则回退到已知总数，避免中间态（分页/meta 缺失）把总数显示成 0
const resolveDisplayTotal = (state, total) => {
  const normalizedTotal = normalizeSearchTotal(total);
  if (normalizedTotal > 0) return normalizedTotal;
  return normalizeSearchTotal(state.searchTotal) || normalizeSearchTotal(state.indexSetQueryResult.total);
};

const applySearchStreamProgress = ({
  application,
  isCurrent,
  payload,
  progress,
  requestCurrentRowKeys,
  requestRowQueryKey,
  state,
}) => {
  if (progress.stage === 'meta' && progress.meta) {
    const meta = { ...progress.meta };
    // 流式 meta 阶段的 /search total 只用于结果集自身，不覆盖总趋势 total
    meta.total = resolveDisplayTotal(state, normalizeResultTotal(meta.total));
    storageHealthService.markActiveQuery(requestRowQueryKey);
    application.updateIndexSetQueryResult({
      ...meta,
      row_keys: Object.freeze([...requestCurrentRowKeys]),
      row_query_key: requestRowQueryKey,
      cached_count: requestCurrentRowKeys.length,
      is_error: false,
      exception_msg: '',
      is_loading: true,
      is_pagination_loading: !!payload?.isPagination,
    });
    return;
  }

  if (progress.stage === 'row' && progress.rowKeys?.length) {
    if (!payload?.isPagination && progress.rowCount === 1) {
      retrieveRowCacheService.getRows(progress.rowKeys.slice(0, 1)).then((layoutRows) => {
        if (isCurrent()) application.updateIsSetDefaultTableColumn({ list: layoutRows });
      });
    }
  }
};

const getRenderFieldMetadata = (state) => {
  const fieldScope = state.indexFieldInfo.field_scope || state.indexId || 'default';
  const fieldNameIndex = retrieveFieldCacheService.getFieldNameIndex(fieldScope);

  return Object.keys(fieldNameIndex).reduce((output, fieldName) => {
    const field = fieldNameIndex[fieldName];
    if (!field || typeof field !== 'object') return output;
    output[fieldName] = {
      field_name: field.field_name || fieldName,
      field_type: field.field_type,
      is_analyzed: field.is_analyzed ?? false,
      tokenize_on_chars: field.tokenize_on_chars || '',
      is_virtual_obj_node: !!field.is_virtual_obj_node,
      parent_field_name: field.parent_field_name || field.parentFieldName || null,
      child_field_names: field.child_field_names || [],
      children_count: field.children_count || 0,
      source_field_names: field.source_field_names || [],
      query_alias: field.query_alias || '',
    };
    return output;
  }, {});
};

const getProjectionFieldNames = (state) => {
  const fieldScope = state.indexFieldInfo.field_scope || state.indexId || 'default';
  const cachedFields = retrieveFieldCacheService.getFieldList(fieldScope, false);
  const fields = [
    ...(state.visibleFields || []),
    ...cachedFields.filter((field) => field?.is_time_field || field?.field_name === state.indexFieldInfo?.time_field),
  ];

  return Array.from(
    new Set(
      fields
        .flatMap((field) => {
          if (!field) return [];
          return [field.field_name, field.alias_mapping_field?.field_name, ...(field.source_field_names || [])];
        })
        .filter(Boolean),
    ),
  );
};

// Include the space and scene conditions: equal index IDs can describe different searches.
const indexContextKey = (application) => JSON.stringify({
  spaceUid: application.spaceUid,
  ids: application.indexItem?.ids ?? [],
  isUnionIndex: !!application.indexItem?.isUnionIndex,
  retrieve_type: application.indexItem?.retrieve_type ?? '',
  scene: isSceneRetrieve(application) ? {
    table_id_conditions: application.retrieveParams.table_id_conditions,
    scene_filter_values: application.retrieveParams.scene_filter_values,
  } : undefined,
});
const fieldRequestKey = (application) => JSON.stringify({
  context: indexContextKey(application),
  start_time: application.indexItem?.start_time ?? '',
  end_time: application.indexItem?.end_time ?? '',
});

function requestIndexSetFieldInfoActionImpl(application, isCurrent) {
  const state = application;
  const getters = application;

  const { ids = [], start_time = '', end_time = '', isUnionIndex } = state.indexItem;
  application.resetIndexFieldInfo();
  application.updataOperatorDictionary({});
  application.updateNotTextTypeFields({});
  application.updateIndexSetFieldConfig({});
  application.updateVisibleFields([]);

  const cancelTokenKey = 'requestIndexSetFieldInfoCancelToken';
  application.requestPool.execCanceToken(cancelTokenKey);
  const requestCancelToken = application.requestPool.getCancelToken(cancelTokenKey);

  const isScene = isSceneRetrieve(state);

  if (!isScene && !ids.length) {
    return;
  }

  application.resetIndexFieldInfo({ is_loading: true });
  const urlStr = isScene
    ? ServicesInstance.retrieve.getSceneFields
    : isUnionIndex
    ? ServicesInstance.unionSearch.unionMapping
    : ServicesInstance.retrieve.getLogTableHead;
  application.deleteApiError(urlStr.id);
  const queryData = {
    start_time,
    end_time,
    is_realtime: 'True',
  };
  if (isScene) {
    const retrieveParams = getters.retrieveParams;
    const tableIdConditions = retrieveParams.table_id_conditions;
    if (getters.isSceneFilterEmpty || !tableIdConditions?.length) {
      application.resetIndexFieldInfo();
      return Promise.resolve({ result: false, ignored: true, reason: 'empty-scene-filter' });
    }
    Object.assign(queryData, {
      space_uid: retrieveParams.space_uid,
      table_id_conditions: tableIdConditions,
      scene_filter_values: retrieveParams.scene_filter_values,
    });
  } else if (isUnionIndex) {
    Object.assign(queryData, {
      index_set_ids: ids,
    });
  }
  const fieldScope = JSON.stringify({
    urlStr: urlStr.id,
    ids,
    isScene,
    isUnionIndex: !!isUnionIndex,
    start_time,
    end_time,
    scene: isScene
      ? {
          space_uid: queryData.space_uid,
          table_id_conditions: queryData.table_id_conditions,
          scene_filter_values: queryData.scene_filter_values,
        }
      : undefined,
  });

  querySession(application).dateFieldSortList = undefined;
  return urlStr(
    {
      params: isScene ? {} : { index_set_id: ids[0] },
      query: !isScene && !isUnionIndex ? queryData : undefined,
      data: isScene || isUnionIndex ? queryData : undefined,
    },
    isUnionIndex
      ? { cancelToken: requestCancelToken }
      : { catchIsShowMessage: false, cancelToken: requestCancelToken, cancelWhenRouteChange: !isScene },
  )
    .then((res) => {
      if (!isCurrent()) return { result: false, ignored: true, reason: 'stale-fields' };
      const normalizedFields = normalizeRetrieveFields(res.data ?? {});
      if (res.data) {
        res.data.fields = normalizedFields;
      }
      const { default_sort_list: defaultSortListData = [], sort_list: sortListData = [] } = res.data ?? {};
      const defaultSortList = (((defaultSortListData?.length ?? 0) > 0 ? defaultSortListData : sortListData) ?? []).map(
        ([fieldName]) => [fieldName, undefined],
      );

      normalizedFields.forEach((field) => {
        if (!field || typeof field !== 'object') return;
        Object.assign(field, {
          filterVisible: field.filterVisible ?? true,
          has_repeat_alias_field: false,
          alias_mapping_field: null,
          is_virtual_alias_field: false,
        });
      });

      const fieldInfo = {
        ...(res.data ?? {}),
        fields: normalizedFields,
        field_scope: fieldScope,
        default_sort_list: defaultSortList,
      };
      const indexSet = (application.retrieve?.flatIndexSetList ?? []).find(
        (item) => String(item.index_set_id) === String(ids[0]),
      );
      if (
        !isScene &&
        !isUnionIndex &&
        indexSet?.collector_scenario_id === 'custom' &&
        !fieldInfo.custom_config?.grade_options
      ) {
        fieldInfo.custom_config = {
          ...fieldInfo.custom_config,
          grade_options: getDefaultGradeOption(normalizedFields, true),
        };
      }
      application.updateIndexFieldInfo(fieldInfo);
      // updateIndexFieldInfo 已同步写入内存 meta；IndexedDB 后台落盘，不挡住后续 search。
      application.updataOperatorDictionary(res.data ?? {});
      application.updateNotTextTypeFields(res.data ?? {});
      application.updateIndexSetFieldConfig(res.data ?? {});
      application.retrieve.updateFiledSettingConfigID(res.data?.config_id ?? -1);
      application.retrieve.updateCatchFieldCustomConfig(res.data?.user_custom_config);
      application.resetVisibleFields();
      application.resetIndexSetOperatorConfig();
      application.updateIsSetDefaultTableColumn();
      storeCacheService
        // API 缓存 key 沿用后端字段名 start_time / end_time
        // eslint-disable-next-line camelcase
        .setApiCache(urlStr.id, `${ids.join(',')}:${start_time}:${end_time}`, res.data || {})
        .catch((error) => {
          console.warn('[store-cache] cache field info failed', error);
        });
      return res;
    })
    .catch((err) => {
      if (!isCurrent()) return { result: false, ignored: true, reason: 'stale-fields' };
      if (axios.isCancel(err)) return { result: false, ignored: true, reason: 'request-canceled' };
      application.updateApiError({ apiName: urlStr.id, errorMessage: err });
      application.updateIndexFieldInfo({ is_loading: false });
    })
    .finally(() => {
      if (!isCurrent()) return;
      application.updateIndexFieldInfo({ is_loading: false });
    });
}

export function requestIndexSetFieldInfoAction(application) {
  const session = querySession(application);
  const key = fieldRequestKey(application);
  const existing = session.fieldInfoRequestPromises.get(key);
  if (existing && session.activeFieldInfoKey === key) return existing;

  const version = ++session.fieldInfoVersion;
  session.activeFieldInfoKey = key;
  const isCurrent = () => session.fieldInfoVersion === version && fieldRequestKey(application) === key;
  const request = Promise.resolve(requestIndexSetFieldInfoActionImpl(application, isCurrent)).finally(() => {
    if (session.fieldInfoRequestPromises.get(key) === request) session.fieldInfoRequestPromises.delete(key);
  });
  session.fieldInfoRequestPromises.set(key, request);
  return request;
}

/** @param {import('../domains/application-store').RetrieveQueryPayload} [payload] */
export async function requestIndexSetQueryAction(
  application,
  payload = {
    isPagination: false,
    cancelToken: null,
    searchCount: undefined,
    defaultSortList: undefined,
    from: undefined,
  },
) {
  const state = application;
  const getters = application;

  const session = querySession(application);
  const intent = payload.isPagination ? session.searchIntentVersion : ++session.searchIntentVersion;
  const context = indexContextKey(application);
  const isCurrentIntent = () => intent === session.searchIntentVersion && context === indexContextKey(application);

  let cachedQueryResult = {
    row_keys: [...(state.indexSetQueryResult.row_keys || [])],
    row_query_key: state.indexSetQueryResult.row_query_key || '',
    cached_count: state.indexSetQueryResult.cached_count || 0,
    total: state.indexSetQueryResult.total || 0,
    took: state.indexSetQueryResult.took || 0,
    search_count: state.indexSetQueryResult.search_count || 0,
    is_error: state.indexSetQueryResult.is_error || false,
    exception_msg: state.indexSetQueryResult.exception_msg || '',
    indexedDBFailure: state.indexSetQueryResult.indexedDBFailure,
  };

  if (!payload?.isPagination) {
    // 不在此处将 searchTotal 清零：保留上一次总数直到新结果（meta/最终）返回，避免因请求耗时/竞态导致标题闪成 0
    application.updateIndexSetQueryResult({
      indexedDBFailure: undefined,
      row_keys: [],
      row_query_key: '',
      cached_count: 0,
      total: 0,
    });
  }

  if (
    (!state.indexItem.isUnionIndex && !state.indexId) ||
    (state.indexItem.isUnionIndex && !state.unionIndexList.length)
  ) {
    state.searchTotal = 0;
    application.updateSqlQueryFieldList([]);
    application.updateIndexSetQueryResult({
      is_error: false,
      exception_msg: '',
      is_loading: false,
      is_pagination_loading: false,
      total: 0,
    });
    return;
  }

  // /search 只依赖内存里的 fields 元数据（analyzed / tokenize_on_chars）。
  // IndexedDB 落盘与检索并行，避免千级字段时 persistence 把首屏 search 挡住。
  const fieldScope = state.indexFieldInfo.field_scope || state.indexId || 'default';
  const hasFieldMetadata = retrieveFieldCacheService.getFieldList(fieldScope, false).length > 0;
  if (!hasFieldMetadata) {
    const fieldResponse = await application.requestIndexSetFieldInfo();
    if (!isCurrentIntent()) return { result: false, ignored: true, reason: 'stale-search-intent' };
    if (!fieldResponse?.data?.fields?.length) {
      const ignored = fieldResponse?.ignored;
      application.updateIndexSetQueryResult({
        is_loading: false,
        is_pagination_loading: false,
        is_error: !ignored,
        exception_msg: ignored ? '' : 'index-set-field-not-found',
      });
      return { result: false, ignored: true, reason: 'index-set-field-not-found' };
    }
  }

  if (!isCurrentIntent()) return { result: false, ignored: true, reason: 'stale-search-intent' };
  const retrieveParams = getters.retrieveParams;
  const shouldSkipEmptySceneSearch =
    isSceneRetrieve(state) && (getters.isSceneFilterEmpty || !retrieveParams.table_id_conditions?.length);
  if (shouldSkipEmptySceneSearch) {
    application.updateIndexSetQueryResult({
      is_error: false,
      exception_msg: '',
      is_loading: false,
      is_pagination_loading: false,
    });
    return Promise.resolve({ result: false, ignored: true, reason: 'empty-scene-filter' });
  }

  let begin = state.indexItem.begin;
  const { size, format, ...otherParams } = retrieveParams;
  const requestAddition = getters.requestAddition;

  // 首屏流式检索未完成时，row_keys 只是部分缓存结果；此时分页请求会先取消当前 active search，
  // 导致 replace 流被 append 误杀，最终表现为只解析了部分行但页面无结果。
  if (
    payload?.isPagination &&
    state.indexSetQueryResult.is_loading &&
    !state.indexSetQueryResult.is_pagination_loading
  ) {
    return Promise.resolve({ result: false, ignored: true, reason: 'initial-search-loading' });
  }

  if (!payload?.isPagination) {
    if (payload?.defaultSortList) {
      querySession(application).dateFieldSortList = payload?.defaultSortList?.filter(
        ([fieldName, sort]) => fieldName && sort,
      );
    }

    const { datePickerValue } = state.indexItem;
    const letterRegex = /[a-zA-Z]/;
    const needTransform = datePickerValue.every((d) => letterRegex.test(d));

    const [startTime, endTime] = needTransform
      ? handleTransformToTimestamp(datePickerValue, format)
      : [state.indexItem.start_time, state.indexItem.end_time];

    if (needTransform) {
      application.updateIndexItem({ start_time: startTime, end_time: endTime });
    }
  }

  const searchCount = payload.searchCount ?? state.indexSetQueryResult.search_count + 1;
  (payload.isPagination ? application.updateIndexSetQueryResult : application.resetIndexSetQueryResult)({
    is_loading: true,
    indexedDBFailure: undefined,
    is_pagination_loading: !!payload?.isPagination,
    search_count: searchCount,
  });

  const baseUrl = process.env.NODE_ENV === 'development' ? 'api/v1' : window.AJAX_URL_PREFIX;
  const cancelTokenKey = 'requestIndexSetQueryCancelToken';
  application.requestPool.execCanceToken(cancelTokenKey);
  let canceled = false;
  application.requestPool.setCancelToken(cancelTokenKey, () => {
    canceled = true;
    if (session.currentMainSearchRequestId) {
      retrieveSearchWorkerService.cancelSearch(session.currentMainSearchRequestId);
    }
  });

  const isScene = isSceneRetrieve(state);
  const searchUrl = isScene
    ? '/search/scene/search/'
    : !state.indexItem.isUnionIndex
    ? `/search/index_set/${state.indexId}/search/`
    : '/search/index_set/union_search/';

  if (!payload?.isPagination) {
    const previousRowQueryKey = querySession(application).currentRetrieveRowQueryKey;
    querySession(application).currentRetrieveRowQueryKey = retrieveRowCacheService.createQueryKey({
      searchUrl,
      searchCount,
      indexId: state.indexId,
      ids: state.indexItem.ids,
      start_time: state.indexItem.start_time,
      end_time: state.indexItem.end_time,
      keyword: state.indexItem.keyword,
      addition: state.indexItem.addition,
    });
    if (previousRowQueryKey) {
      storageHealthService.clearActiveQuery(previousRowQueryKey);
      retrieveRowCacheService.releaseQuery(previousRowQueryKey);
      retrieveRowCacheService.clearQuery(previousRowQueryKey).catch((error) => {
        console.warn('[retrieve-search] clear previous query rows failed', error);
      });
    }
  }

  const { start_time, end_time } = state.indexItem;
  const baseData = {
    bk_biz_id: state.bkBizId,
    size,
    ...otherParams,
    start_time,
    end_time,
    addition: formatAdditionalFields(state, [...requestAddition, ...getCommonFilterAdditionWithValues(state)]),
  };

  const unionConfigs = state.unionIndexList.map((item) => ({
    begin: payload?.isPagination
      ? state.indexItem.catchUnionBeginList.find((cItem) => String(cItem?.index_set_id) === item)?.begin ?? 0
      : 0,
    index_set_id: item,
  }));

  if (payload.isPagination) {
    begin += size;
  }
  const queryBegin = payload.isPagination ? begin : 0;
  const queryData = Object.assign(
    baseData,
    !state.indexItem.isUnionIndex
      ? {
          begin: queryBegin,
        }
      : {
          union_configs: unionConfigs,
        },
  );

  const requestRowQueryKey = payload.isPagination
    ? state.indexSetQueryResult.row_query_key || querySession(application).currentRetrieveRowQueryKey
    : querySession(application).currentRetrieveRowQueryKey;
  const requestCurrentRowKeys = payload.isPagination ? cachedQueryResult.row_keys : [];
  const requestStartSeq = payload.isPagination ? requestCurrentRowKeys.length : 0;
  let isStaleSearchResponse = false;
  let thisMainSearchRequestId = '';
  // 追加会改变 row_keys.length。起始行只用于写入前校验，收尾必须按请求归属判断。
  const ownsSearchRequest = () =>
    isCurrentIntent() &&
    session.currentMainSearchRequestId === thisMainSearchRequestId &&
    requestRowQueryKey === (payload.isPagination
      ? state.indexSetQueryResult.row_query_key
      : session.currentRetrieveRowQueryKey);
  const isCurrentSearchRequest = () =>
    ownsSearchRequest() && (!payload.isPagination || requestStartSeq === (state.indexSetQueryResult.row_keys?.length ?? 0));

  // 同一请求可能在 meta 和最终响应中重复携带拒绝信息。拒绝后不能再按成功流写入行。
  let deniedMeta;
  const handlePermission = (response) => {
    if (deniedMeta) return true;
    const failure = parsePermissionFailure(response);
    if (!failure) return false;
    deniedMeta = { ...response, message: i18n.t(permissionDescription(failure)) };
    if (payload.from !== 'auto_refresh') presentPermission(application, failure);
    return true;
  };
  const canApplyProgress = () => !canceled && !deniedMeta && isCurrentSearchRequest();
  const searchHeaders = buildSearchRequestHeaders(state);

  return retrieveSearchWorkerService
    .searchStream({
      baseURL: baseUrl,
      body: queryData,
      fieldMetadata: getRenderFieldMetadata(state),
      fieldNames: getProjectionFieldNames(state),
      headers: searchHeaders,
      onRequestId: (requestId) => {
        thisMainSearchRequestId = requestId;
        session.currentMainSearchRequestId = requestId;
      },
      onProgress: (progress) => {
        if (!canApplyProgress() || (progress.queryKey && progress.queryKey !== requestRowQueryKey)) return;
        if (progress.stage === 'meta' && (handlePermission(progress.meta) || progress.meta?.result === false)) return;
        applySearchStreamProgress({
          application,
          isCurrent: canApplyProgress,
          payload,
          progress,
          requestCurrentRowKeys,
          requestRowQueryKey,
          state,
        });
      },
      queryKey: requestRowQueryKey,
      searchPath: searchUrl,
      startSeq: requestStartSeq,
      writeMode: payload.isPagination ? 'append' : 'replace',
    })
    .then(async (workerResult) => {
      if (!isCurrentSearchRequest()) {
        isStaleSearchResponse = true;
        if (!payload.isPagination || requestRowQueryKey !== state.indexSetQueryResult.row_query_key) {
          retrieveRowCacheService.clearQuery(requestRowQueryKey).catch((error) => {
            console.warn('[retrieve-search] clear stale query rows failed', error);
          });
        }
        return { result: false, ignored: true };
      }

      if (canceled) throw new Error('Search request canceled');
      const denied = handlePermission(workerResult);
      const { code, data, message, rowKeys, size, source } = deniedMeta ?? workerResult;
      const result = !denied && workerResult.result;
      const rsolvedData = data;
      const currentRowKeys = payload.isPagination
        ? state.indexSetQueryResult.row_keys || requestCurrentRowKeys
        : requestCurrentRowKeys;

      if (result) {
        if (payload.isPagination) {
          // 分页请求：不使用 /search total 覆盖总趋势 total，展示总数以 Total 接口为准
          rsolvedData.total = resolveDisplayTotal(state, rsolvedData.total);
        } else {
          // 首屏检索：/search total 只更新结果集自身，避免覆盖 Total 接口返回的准确总数
          rsolvedData.total = normalizeResultTotal(rsolvedData.total);
        }
        rsolvedData.row_keys = Object.freeze(Array.from(new Set(currentRowKeys.concat(rowKeys))));
        rsolvedData.row_query_key = requestRowQueryKey;
        rsolvedData.cached_count = rsolvedData.row_keys.length;
        rsolvedData.ingest_source = source;
        storageHealthService.markActiveQuery(requestRowQueryKey);

        const catchUnionBeginList = parseBigNumberList(rsolvedData?.union_configs || []);
        state.tookTime = payload.isPagination
          ? state.tookTime + Number(rsolvedData?.took || 0)
          : Number(rsolvedData?.took || 0);

        if (!payload?.isPagination) {
          const layoutRows = await retrieveRowCacheService.getRows(rowKeys.slice(0, Math.min(rowKeys.length, 10)));
          if (!ownsSearchRequest()) {
            isStaleSearchResponse = true;
            return { result: false, ignored: true };
          }
          if (canceled) throw new Error('Search request canceled');
          application.updateIsSetDefaultTableColumn({ list: layoutRows });
        }
        application.updateSqlQueryFieldList([]);
        application.updateIndexItem({
          catchUnionBeginList,
          begin: payload.isPagination ? begin : 0,
        });
        application.updateIndexSetQueryResult(rsolvedData);
        storeCacheService
          .setApiCache('retrieve/search-result-meta', requestRowQueryKey, {
            ...rsolvedData,
            row_keys: rsolvedData.row_keys,
            row_query_key: requestRowQueryKey,
            cached_count: rsolvedData.cached_count,
          })
          .catch((error) => {
            console.warn('[store-cache] cache search meta failed', error);
          });
        // 行已可见，不让 IndexedDB 清理占用分页锁，阻塞下一次触底。
        storageHealthService
          .getActiveQueryKeys()
          .then((activeQueryKeys) => retrieveRowCacheService.gc({
            excludeQueryKeys: Array.from(new Set([requestRowQueryKey, ...activeQueryKeys])),
          }))
          .catch(() => undefined);

        // logRetrieveSearchIngest('info', 'search stream result applied on main thread', {
        //   queryKey: requestRowQueryKey,
        //   rowCount: size,
        //   source,
        //   stage: 'complete',
        // });

        return {
          data: rsolvedData,
          message,
          code,
          result,
          length: size,
          size,
        };
      }

      // 首屏失败时权威清零；分页失败应保留已经成功加载的结果与总趋势总数。
      if (!payload.isPagination) {
        state.searchTotal = 0;
      }
      application.updateIndexSetQueryResult({
        exception_msg: denied && payload.isPagination ? '' : message,
        is_error: !(denied && payload.isPagination),
        total: payload.isPagination ? cachedQueryResult.total : 0,
      });

      return {
        data,
        message,
        code,
        status: workerResult.status ?? deniedMeta?.status,
        permission: workerResult.permission ?? deniedMeta?.permission,
        result,
        length: 0,
        size: 0,
      };
    })
    .catch((e) => {
      if (!isCurrentSearchRequest()) {
        isStaleSearchResponse = true;
        return;
      }

      if (canceled || isSearchRequestCanceled(e)) {
        // load-more 被后续检索取消属于控制流，不是“检索无数据”。保留已有行缓存与总数，
        // 否则快速滚动触发的请求竞态会把一个正常结果集清空成 0。
        cachedQueryResult.is_loading = false;
        cachedQueryResult.is_pagination_loading = false;
        application.updateIndexSetQueryResult(cachedQueryResult);
        return { result: false, ignored: true, reason: 'request-canceled' };
      }

      handlePermission(e);
      if (e?.indexedDBFailure && payload.isPagination && cachedQueryResult.row_keys.length) {
        // 已展示的结果仍可读取，分页写入失败不能替换原有行或重置趋势总数。
        application.updateIndexSetQueryResult({ indexedDBFailure: e.indexedDBFailure });
        storageHealthService.notifyCompatibilityIssue();
        return { result: false, ignored: true, reason: 'indexeddb' };
      }
      if (!payload.isPagination) {
        if (!e?.indexedDBFailure) state.searchTotal = 0;
        retrieveRowCacheService.clearMemory();
      }
      application.updateSqlQueryFieldList([]);
      application.updateIndexSetQueryResult({
        is_error: !(deniedMeta && payload.isPagination),
        indexedDBFailure: e?.indexedDBFailure,
        exception_msg: deniedMeta && payload.isPagination ? '' : deniedMeta?.message ?? e?.message ?? e?.toString(),
        total: payload.isPagination ? cachedQueryResult.total : 0,
      });
    })
    .finally(() => {
      const shouldFinish = !isStaleSearchResponse && ownsSearchRequest();
      if (session.currentMainSearchRequestId === thisMainSearchRequestId) {
        session.currentMainSearchRequestId = '';
      }
      if (shouldFinish) {
        application.updateIndexSetQueryResult({
          is_loading: false,
          is_pagination_loading: false,
        });
      }
      cachedQueryResult = null;

      if (isStaleSearchResponse) return;

      if (payload?.from !== 'auto_refresh') {
        const result = {
          is_error: state.indexSetQueryResult.is_error,
          exception_msg: state.indexSetQueryResult.exception_msg,
          first_page: queryData.begin === 0 ? 1 : 0,
          action: 'request',
          trigger_source: 'retrieve_query',
          retrieve_type: isScene ? 'scene' : 'normal',
        };

        reportRouteLog(
          {
            ...result,
          },
          state,
        );
      }
    });
}
