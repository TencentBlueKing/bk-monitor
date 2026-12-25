

import { useApplicationStore } from '@/app/state/domains/application-store';
import { Button as TButton } from 'tdesign-vue-next';
import { computed, ref } from 'vue';
import { parsePermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';

import useLocale from '@/shared/composables/use-locale';
import useRoute from '@/shared/composables/use-route';
import useRouter from '@/shared/composables/use-router';

import { retrieveRowCacheService, storageHealthService } from '@/platform/persistence/index';
import IndexeddbTroubleshooting from '@/features/retrieval/workbench/search-result-panel/log-result/indexeddb-troubleshooting.vue';
import { IndexedDBSearchError, type IndexedDBFailure } from '@/platform/persistence/utils/indexeddb-diagnostic';
import { createRetrieveRowRenderMeta } from '@/platform/persistence/utils/retrieve-render-meta';

import { runStandaloneRelatedSearch, type StandaloneSearchResult } from '../search-runner';

const toNumber = (value: any, fallback = 0) => {
  const numberValue = Number(value);
  return Number.isFinite(numberValue) ? numberValue : fallback;
};

const parseArray = (value: any, fallback: any[] = []) => {
  if (Array.isArray(value)) return value;
  try {
    const parsed = JSON.parse(String(value || '[]'));
    return Array.isArray(parsed) ? parsed : fallback;
  } catch {
    return fallback;
  }
};

const normalizeSearchList = (data: Record<string, any>) => {
  const originList = Array.isArray(data?.origin_log_list) ? data.origin_log_list : [];
  const renderList = Array.isArray(data?.list) ? data.list : originList;
  return {
    originList,
    renderList,
  };
};

export const useStandaloneRelatedPage = () => {
  const route = useRoute();
  const router = useRouter();
  const store = useApplicationStore();
  const { t } = useLocale();

  const loading = ref(true);
  const loadingText = ref('Init');
  const error = ref('');
  const permissionFailure = ref<PermissionFailure>();
  const indexedDBFailure = ref<IndexedDBFailure>();
  const result = ref<StandaloneSearchResult | null>(null);
  const targetFields = ref<string[]>([]);
  const targetRow = ref<Record<string, any>>({});
  const pageReady = ref(false);

  const indexSetId = computed(() => result.value?.payload.indexSetId || 0);
  const rowIndex = computed(() => result.value?.rowIndex || 0);
  const retrieveParams = computed(() => result.value?.retrieveParams || {});

  const initStoreState = async (searchResult: StandaloneSearchResult) => {
    loadingText.value = 'Load Fields';
    const { payload, data } = searchResult;
    const { originList, renderList } = normalizeSearchList(data);
    const total = data?.total?.toNumber?.() ?? data?.total ?? originList.length;

    store.updateState({
      indexId: payload.indexSetId,
      bkBizId: toNumber(payload.query.bk_biz_id, store.bkBizId),
      spaceUid: payload.routeQuery.spaceUid || payload.routeQuery.space_uid || store.spaceUid,
    });

    store.updateIndexItem({
      ids: [payload.indexSetId],
      start_time: payload.query.start_time,
      end_time: payload.query.end_time,
      begin: payload.query.begin || 0,
      size: payload.query.size || 50,
    });

    await store.requestIndexSetFieldInfo();

    const rowQueryKey = retrieveRowCacheService.createQueryKey({
      standalone: 'related-log',
      indexSetId: payload.indexSetId,
      query: payload.query,
    });
    const fieldNames = store.filteredFieldList?.map?.((field: { field_name: any; }) => field.field_name) ?? [];
    const renderMetas = originList.map((row, index) => createRetrieveRowRenderMeta(row, renderList[index]));
    const rowKeys = originList.length
      ? await retrieveRowCacheService.replaceRows(rowQueryKey, originList, {
          fieldNames,
          renderRows: renderList,
          renderMetas,
        })
      : [];
    storageHealthService.markActiveQuery(rowQueryKey);

    store.updateIndexSetQueryResult({
      ...data,
      list: [],
      origin_log_list: [],
      indexedDBFailure: undefined,
      row_keys: Object.freeze(rowKeys),
      row_query_key: rowQueryKey,
      cached_count: rowKeys.length,
      total,
      is_loading: false,
      is_error: false,
      exception_msg: '',
    });
  };

  const init = async () => {
    loading.value = true;
    loadingText.value = 'Resolve URL';
    error.value = '';
    permissionFailure.value = undefined;
    pageReady.value = false;
    try {
      indexedDBFailure.value = undefined;
      const failure = await storageHealthService.checkIndexedDB();
      if (failure) throw new IndexedDBSearchError(failure);
      loadingText.value = 'Run search';
      const searchResult = await runStandaloneRelatedSearch(route.query as Record<string, any>);
      result.value = searchResult;
      targetRow.value = searchResult.rowData;
      targetFields.value = parseArray(route.query.targetFields);
      await initStoreState(searchResult);
      loadingText.value = 'Render logs';
      pageReady.value = true;
    } catch (e) {
      if (e instanceof IndexedDBSearchError) {
        indexedDBFailure.value = e.indexedDBFailure;
      } else {
        permissionFailure.value = parsePermissionFailure(e);
      }
      error.value = e?.message || String(e);
    } finally {
      loading.value = false;
    }
  };

  const renderError = () =>
    indexedDBFailure.value ? (
      <IndexeddbTroubleshooting failure={indexedDBFailure.value} message={error.value} onRetry={init} />
    ) : permissionFailure.value ? (
      <EmptyStatus permissionFailure={permissionFailure.value} onOperation={() => window.location.reload()} />
  ) : (
    <log-illustrated-exception
      scene='part'
      type='500'
    >
      <div>{error.value}</div>
      <TButton
        theme='primary'
        onClick={() => router.replace({ name: 'retrieve' })}
      >
        {t('返回检索')}
      </TButton>
    </log-illustrated-exception>
  );

  return {
    t,
    route,
    router,
    store,
    loading,
    loadingText,
    error,
    result,
    pageReady,
    indexSetId,
    rowIndex,
    targetRow,
    targetFields,
    retrieveParams,
    init,
    renderError,
  };
};
