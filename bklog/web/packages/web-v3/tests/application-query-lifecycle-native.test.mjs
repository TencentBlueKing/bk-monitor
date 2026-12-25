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

import test from 'node:test';
import assert from 'node:assert/strict';
import { isDeepStrictEqual } from 'node:util';
import { defineStore, createPinia } from 'pinia';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
let fieldsRequest,
  seq = 0;
const jobs = [],
  canceled = [],
  effects = [];
const api = Object.assign((...args) => fieldsRequest(...args), { id: 'retrieve/getLogTableHead' });
const unionMapping = Object.assign((...args) => fieldsRequest(...args), { id: 'unionSearch/unionMapping' });
const fieldCache = {
  getFieldList: () => [{ field_name: 'log' }],
  getFieldNameIndex: () => ({ log: { field_name: 'log' } }),
};
const rowCache = {
  createQueryKey: () => 'query-' + ++seq,
  getRows: async (keys) => keys.map((log) => ({ log })),
  releaseQuery() {},
  clearQuery: async () => {},
  gc: async () => {},
  clearMemory() {},
};
const health = { clearActiveQuery() {}, markActiveQuery() {}, getActiveQueryKeys: async () => [] };
const worker = {
  cancelSearch: (id) => canceled.push(id),
  searchStream: (options) =>
    new Promise((resolve, reject) => {
      const id = 'request-' + jobs.length;
      options.onRequestId(id);
      jobs.push({ options, id, resolve, reject });
    }),
};
const mod = loadTypeScript(new URL('../src/app/state/actions/retrieve-search-actions.js', import.meta.url), {
  '@/platform/i18n/i18n': { t: key => key },
  '@/platform/services': {
    ServicesInstance: { retrieve: { getLogTableHead: api, getSceneFields: api }, unionSearch: { unionMapping } },
  },
  axios: { isCancel: (e) => e?.code === 'ERR_CANCELED' },
  '@/shared/lib/util': { parseBigNumberList: (x) => x },
  '@/shared/ui/time-range/utils': { handleTransformToTimestamp: () => [1, 2] },
  '@/platform/persistence/index': {
    retrieveFieldCacheService: fieldCache,
    retrieveRowCacheService: rowCache,
    retrieveSearchWorkerService: worker,
    storageHealthService: health,
    storeCacheService: { setApiCache: async (...args) => effects.push(args) },
  },
  '@/platform/persistence/utils/retrieve-field-meta': { normalizeRetrieveFields: (data) => data.fields ?? [] },
  '@/platform/persistence/utils/normalize-search-total': { normalizeSearchTotal: (x) => Number(x) || 0 },
  '@/features/retrieval/core/grade-options': { getDefaultGradeOption: () => ({ disabled: true }) },
  '../helper.ts': {
    isSceneRetrieve: (state) => state.indexItem.retrieve_type === 'scene',
    formatAdditionalFields: (_state, list) => list,
    getCommonFilterAdditionWithValues: () => [],
  },
  '../modules/report-helper.ts': { reportRouteLog() {} },
});
class Pool {
  tokens = new Map();
  execCanceToken(key) {
    this.tokens.get(key)?.();
    this.tokens.delete(key);
  }
  getCancelToken(key) {
    const value = {};
    this.tokens.set(key, () => {});
    return value;
  }
  setCancelToken(key, fn) {
    this.tokens.set(key, fn);
  }
}
const useQuery = defineStore('fixture.query', {
  state: () => ({
    indexId: '900101',
    bkBizId: '900001',
    spaceUid: 'space',
    userMeta: {},
    mySpaceList: [],
    searchTotal: 2,
    tookTime: 0,
    unionIndexList: [],
    visibleFields: [{ field_name: 'log' }],
    indexItem: {
      ids: ['900101'],
      begin: 0,
      datePickerValue: ['2026-01-01', '2026-01-02'],
      start_time: 's',
      end_time: 'e',
      timezone: 'UTC',
      catchUnionBeginList: [],
    },
    indexFieldInfo: { field_scope: '900101', is_loading: false, time_field: 'time' },
    indexSetQueryResult: {
      row_keys: [],
      row_query_key: '',
      cached_count: 0,
      total: 0,
      took: 0,
      search_count: 0,
      is_error: false,
      is_loading: false,
      is_pagination_loading: false,
    },
    apiErrorInfo: {},
    retrieve: {
      configId: 0,
      updateFiledSettingConfigID(id) {
        this.configId = id;
      },
      updateCatchFieldCustomConfig() {},
    },
    requestPool: new Pool(),
  }),
  getters: {
    retrieveParams: (state) => ({
      size: state.indexItem.size ?? 10,
      format: 'date',
      addition: [],
      sort_list: [],
      table_id_conditions: [],
    }),
    requestAddition: () => [],
  },
  actions: {
    resetIndexFieldInfo(payload) {
      Object.assign(this.indexFieldInfo, { is_loading: false }, payload);
    },
    updateIndexFieldInfo(payload) {
      Object.assign(this.indexFieldInfo, payload);
    },
    updataOperatorDictionary() {},
    updateNotTextTypeFields() {},
    updateIndexSetFieldConfig() {},
    updateVisibleFields() {},
    deleteApiError(name) {
      delete this.apiErrorInfo[name];
    },
    updateApiError({ apiName, errorMessage }) {
      this.apiErrorInfo[apiName] = errorMessage;
    },
    resetVisibleFields() {},
    resetIndexSetOperatorConfig() {},
    updateIsSetDefaultTableColumn() {},
    updateIndexSetQueryResult(payload) {
      Object.assign(this.indexSetQueryResult, payload);
    },
    resetIndexSetQueryResult(payload) {
      Object.assign(this.indexSetQueryResult, { row_keys: [], row_query_key: '', cached_count: 0 }, payload);
    },
    updateIndexItem(payload) {
      Object.assign(this.indexItem, payload);
    },
    updateSqlQueryFieldList() {},
    updateState(payload) {
      Object.assign(this, payload);
    },
  },
});
const app = () => useQuery(createPinia());
const response = (rows, total = rows.length) => ({
  result: true,
  data: { total, took: 1, union_configs: [] },
  rowKeys: rows,
  size: rows.length,
  source: 'fixture',
});
test('field requests deduplicate within an owner and remain independent across Pinia instances', async () => {
  const a = app(),
    b = app(),
    pending = [];
  fieldsRequest = (options, config) => new Promise((resolve) => pending.push({ options, config, resolve }));
  const first = mod.requestIndexSetFieldInfoAction(new Proxy(a, {})),
    duplicate = mod.requestIndexSetFieldInfoAction(new Proxy(a, {})),
    other = mod.requestIndexSetFieldInfoAction(b);
  assert.equal(first, duplicate);
  assert.equal(pending.length, 2);
  assert.notEqual(pending[0].config.cancelToken, pending[1].config.cancelToken);
  assert.equal(a.indexFieldInfo.is_loading, true);
  pending[0].resolve({ data: { fields: [{ field_name: 'log' }], config_id: 11, user_custom_config: {} } });
  pending[1].resolve({ data: { fields: [{ field_name: 'path' }], config_id: 22, user_custom_config: {} } });
  await Promise.all([first, other]);
  assert.equal(a.retrieve.configId, 11);
  assert.equal(b.retrieve.configId, 22);
  assert.equal(a.indexFieldInfo.fields[0].filterVisible, true);
  assert.equal(a.indexFieldInfo.is_loading, false);
  assert.equal(b.indexFieldInfo.is_loading, false);
});
test('field failures preserve error notification state; canceled requests only release loading', async () => {
  const a = app();
  fieldsRequest = async () => {
    throw new Error('offline');
  };
  await mod.requestIndexSetFieldInfoAction(a);
  assert.match(a.apiErrorInfo[api.id].message, /offline/);
  assert.equal(a.indexFieldInfo.is_loading, false);
  delete a.apiErrorInfo[api.id];
  fieldsRequest = async () => {
    throw Object.assign(new Error('cancel'), { code: 'ERR_CANCELED' });
  };
  await mod.requestIndexSetFieldInfoAction(a);
  assert.equal(a.apiErrorInfo[api.id], undefined);
  assert.equal(a.indexFieldInfo.is_loading, false);
});
test('union field failure is scoped to its endpoint and an empty retry clears it', async () => {
  const a = app();
  a.indexItem.isUnionIndex = true;
  fieldsRequest = async () => {
    throw new Error('Synthetic union field failure');
  };

  await mod.requestIndexSetFieldInfoAction(a);
  assert.match(a.apiErrorInfo[unionMapping.id].message, /Synthetic union field failure/);
  assert.equal(a.apiErrorInfo[api.id], undefined);
  assert.equal(a.indexFieldInfo.is_loading, false);

  fieldsRequest = async () => ({ data: { fields: [] } });
  const retry = mod.requestIndexSetFieldInfoAction(a);
  assert.equal(a.apiErrorInfo[unionMapping.id], undefined);
  assert.equal(a.indexFieldInfo.is_loading, true);
  await retry;
  assert.deepEqual(a.indexFieldInfo.fields, []);
  assert.equal(a.indexFieldInfo.is_loading, false);
});

test('query cancellation, stale responses and request IDs remain scoped to the owning Pinia', async () => {
  const previousWindow = globalThis.window,
    previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api/v1' };
  globalThis.document = { cookie: '' };
  try {
    jobs.length = 0;
    canceled.length = 0;
    const a = app(),
      b = app();
    const old = mod.requestIndexSetQueryAction(new Proxy(a, {}), {}),
      other = mod.requestIndexSetQueryAction(b, {}),
      latest = mod.requestIndexSetQueryAction(new Proxy(a, {}), {});
    assert.deepEqual(canceled, [jobs[0].id]);
    assert.equal(jobs[2].options.headers['X-Bk-Space-Uid'], 'space');
    assert.equal(jobs[2].options.writeMode, 'replace');
    jobs[0].resolve(response(['stale'], 999));
    assert.equal((await old).ignored, true);
    jobs[1].resolve(response(['other']));
    jobs[2].resolve(response(['latest']));
    await Promise.all([other, latest]);
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['latest']);
    assert.deepEqual(b.indexSetQueryResult.row_keys, ['other']);
    assert.equal(a.indexSetQueryResult.is_loading, false);
    assert.equal(b.indexSetQueryResult.is_loading, false);
  } finally {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('a superseded first page cannot publish rows after waiting for layout samples', async (t) => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  try {
    jobs.length = 0;
    const a = app();
    const layout = Promise.withResolvers();
    const read = t.mock.method(rowCache, 'getRows', () => layout.promise, { times: 1 });
    const first = mod.requestIndexSetQueryAction(a);
    jobs[0].resolve(response(['old']));
    await Promise.resolve();
    assert.equal(read.mock.callCount(), 1);
    const next = mod.requestIndexSetQueryAction(a);
    layout.resolve([]);
    assert.equal((await first).ignored, true);
    assert.deepEqual(a.indexSetQueryResult.row_keys, []);
    assert.equal(a.indexSetQueryResult.is_loading, true);
    jobs[1].resolve(response(['current']));
    await next;
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['current']);
    assert.equal(a.indexSetQueryResult.is_loading, false);
  } finally {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('IndexedDB failure preserves trends, clears on retry and never replaces loaded pages with a guide', async () => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  let warnings = 0;
  health.notifyCompatibilityIssue = () => warnings++;
  try {
    jobs.length = 0;
    const a = app();
    const failure = { category: 'quota', stage: 'worker-write' };
    const error = Object.assign(new Error('IndexedDB is not usable in WebWorker search'), { indexedDBFailure: failure });
    const first = mod.requestIndexSetQueryAction(a);
    jobs[0].reject(error);
    await first;
    assert.equal(a.indexSetQueryResult.is_error, true);
    assert.deepEqual(a.indexSetQueryResult.indexedDBFailure, failure);
    assert.equal(a.searchTotal, 2);
    assert.equal(warnings, 0);
    const retry = mod.requestIndexSetQueryAction(a);
    jobs[1].options.onProgress({ stage: 'meta', meta: { total: 2 } });
    jobs[1].resolve(response(['first'], 2));
    await retry;
    assert.equal(a.indexSetQueryResult.indexedDBFailure, undefined);
    const more = mod.requestIndexSetQueryAction(a, { isPagination: true });
    jobs[2].reject(error);
    assert.equal((await more).result, false);
    assert.equal(warnings, 1);
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['first']);
    assert.deepEqual(a.indexSetQueryResult.indexedDBFailure, failure);
    assert.equal(a.indexSetQueryResult.is_error, false);
    assert.equal(a.indexSetQueryResult.total, 2);
    assert.equal(a.indexSetQueryResult.is_pagination_loading, false);
    const retryPage = mod.requestIndexSetQueryAction(a, { isPagination: true });
    assert.equal(a.indexSetQueryResult.indexedDBFailure, undefined);
    assert.equal(jobs[3].options.startSeq, 1);
    jobs[3].resolve(response(['second'], 2));
    await retryPage;
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['first', 'second']);
  } finally {
    delete health.notifyCompatibilityIssue;
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('successful appends release loading on every page, including a short final page', async () => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  try {
    jobs.length = 0;
    const a = app();
    a.indexItem.size = 50;
    const keys = Array.from({ length: 317 }, (_, i) => `row-${i}`);
    for (let begin = 0; begin < keys.length; begin += a.indexItem.size) {
      const pending = mod.requestIndexSetQueryAction(a, { isPagination: begin > 0 });
      const job = jobs.at(-1);
      assert.equal(job.options.body.begin, begin);
      assert.equal(job.options.startSeq, begin);
      assert.equal(a.indexSetQueryResult.is_pagination_loading, begin > 0);
      job.options.onProgress({ stage: 'meta', meta: { total: keys.length } });
      const batch = keys.slice(begin, begin + a.indexItem.size);
      job.resolve(response(batch, keys.length));
      assert.equal((await pending).length, batch.length);
      assert.deepEqual(a.indexSetQueryResult.row_keys, keys.slice(0, begin + batch.length));
      assert.equal(a.indexSetQueryResult.is_loading, false, `offset ${begin}`);
      assert.equal(a.indexSetQueryResult.is_pagination_loading, false);
    }
  } finally {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('pending cache maintenance does not hold pagination or let an old append finish a new search', async (t) => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  const maintenance = Promise.withResolvers();
  try {
    jobs.length = 0;
    const a = app();
    const first = mod.requestIndexSetQueryAction(a);
    jobs[0].resolve(response(['first']));
    await first;
    t.mock.method(health, 'getActiveQueryKeys', () => maintenance.promise);
    const more = mod.requestIndexSetQueryAction(a, { isPagination: true });
    jobs[1].resolve(response(['second']));
    const result = await Promise.race([more, new Promise((resolve) => setImmediate(() => resolve(null)))]);
    assert.equal(result?.result, true);
    const old = mod.requestIndexSetQueryAction(a, { isPagination: true });
    const next = mod.requestIndexSetQueryAction(a);
    jobs[2].resolve(response(['stale']));
    assert.equal((await old).ignored, true);
    assert.equal(a.indexSetQueryResult.is_loading, true);
    assert.deepEqual(a.indexSetQueryResult.row_keys, []);
    jobs[3].resolve(response(['new']));
    await next;
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['new']);
  } finally {
    maintenance.resolve([]);
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('canceled load-more restores cached rows and totals without presenting an empty error', async () => {
  const previousWindow = globalThis.window,
    previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api/v1' };
  globalThis.document = { cookie: '' };
  try {
    jobs.length = 0;
    const a = app();
    const first = mod.requestIndexSetQueryAction(a, {});
    jobs[0].resolve(response(['first'], 2));
    await first;
    const more = mod.requestIndexSetQueryAction(a, { isPagination: true });
    assert.equal(jobs[1].options.writeMode, 'append');
    assert.equal(jobs[1].options.startSeq, 1);
    jobs[1].reject(Object.assign(new Error('cancel'), { code: 'ERR_CANCELED' }));
    assert.equal((await more).ignored, true);
    assert.deepEqual(a.indexSetQueryResult.row_keys, ['first']);
    assert.equal(a.indexSetQueryResult.total, 2);
    assert.equal(a.indexSetQueryResult.is_loading, false);
    assert.equal(a.indexSetQueryResult.is_pagination_loading, false);
    assert.equal(a.indexSetQueryResult.is_error, false);
  } finally {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  }
});

test('permission meta is terminal, presented once per request, and never replaces loaded pages', async t => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  t.after(() => {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  });
  jobs.length = 0;
  const a = app();
  const update = t.mock.method(a, 'updateState');
  const denied = { code: 9900403, result: false, message: 'denied', permission: { actions: [{ name: 'read' }] } };
  const first = mod.requestIndexSetQueryAction(a);
  jobs[0].resolve(response(['first'], 2));
  await first;
  const more = mod.requestIndexSetQueryAction(a, { isPagination: true });
  const progress = { stage: 'meta', meta: denied };
  jobs[1].options.onProgress(progress);
  jobs[1].options.onProgress(progress);
  assert.equal(update.mock.callCount(), 1);
  assert.deepEqual(a.authDialogData.apply_data, denied.permission);
  jobs[1].resolve({ ...denied, code: String(denied.code) });
  assert.equal((await more).result, false);
  assert.equal(update.mock.callCount(), 1);
  assert.deepEqual(a.indexSetQueryResult.row_keys, ['first']);
  assert.equal(a.indexSetQueryResult.total, 2);
  assert.equal(a.indexSetQueryResult.exception_msg, '');
  assert.equal(a.indexSetQueryResult.is_error, false);
  assert.equal(a.indexSetQueryResult.is_pagination_loading, false);
  assert.equal(a.indexItem.begin, 0);

  const retry = mod.requestIndexSetQueryAction(a);
  jobs[2].options.onProgress(progress);
  jobs[2].resolve(response(['ignored']));
  assert.equal((await retry).result, false);
  assert.equal(a.indexSetQueryResult.exception_msg, 'permission_action_required');
  assert.deepEqual(a.indexSetQueryResult.row_keys, []);
  assert.equal(a.searchTotal, 0);
  assert.equal(a.indexSetQueryResult.is_loading, false);
  assert.equal(update.mock.callCount(), 2);
  const background = mod.requestIndexSetQueryAction(a, { from: 'auto_refresh' });
  jobs[3].resolve(denied);
  await background;
  assert.equal(update.mock.callCount(), 2);
});

test('late, canceled and message-only errors cannot present permission; a current HTTP 403 can', async t => {
  const previousWindow = globalThis.window, previousDocument = globalThis.document;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  globalThis.document = { cookie: '' };
  t.after(() => {
    globalThis.window = previousWindow;
    globalThis.document = previousDocument;
  });
  jobs.length = 0;
  const a = app();
  const update = t.mock.method(a, 'updateState');
  const denied = { result: false, status: 403 };
  const first = mod.requestIndexSetQueryAction(a);
  jobs[0].resolve(response(['first'], 2));
  await first;
  const append = () => mod.requestIndexSetQueryAction(a, { isPagination: true });
  const old = append();
  const latest = append();
  jobs[2].reject(new Error('9900403'));
  await latest;
  jobs[1].options.onProgress({ stage: 'meta', meta: denied });
  jobs[1].resolve(denied);
  assert.equal((await old).ignored, true);
  const canceled = append();
  a.requestPool.execCanceToken('requestIndexSetQueryCancelToken');
  jobs[3].options.onProgress({ stage: 'meta', meta: denied });
  jobs[3].reject(denied);
  assert.equal((await canceled).ignored, true);
  assert.equal(update.mock.callCount(), 0);
  const current = append();
  jobs[4].reject(denied);
  await current;
  assert.equal(update.mock.callCount(), 1);
  assert.equal(a.authDialogData.status, 403);
  assert.deepEqual(a.indexSetQueryResult.row_keys, ['first']);
  assert.equal(a.indexSetQueryResult.total, 2);
  assert.equal(a.indexSetQueryResult.is_loading, false);
});

test('A → B → A gets fresh fields; stale success, error and finally cannot replace the current index', async () => {
  const a=app(),pending=[];
  fieldsRequest=(options)=>new Promise((resolve,reject)=>pending.push({options,resolve,reject}));
  const first=mod.requestIndexSetFieldInfoAction(a);
  a.indexId='900102';a.indexItem.ids=['900102'];
  const second=mod.requestIndexSetFieldInfoAction(a);
  a.indexId='900101';a.indexItem.ids=['900101'];
  const third=mod.requestIndexSetFieldInfoAction(a);
  assert.notEqual(first,third);assert.equal(pending.length,3);
  pending[0].resolve({data:{fields:[{field_name:'stale'}],config_id:31,user_custom_config:{}}});
  assert.equal((await first).ignored,true);assert.equal(a.indexFieldInfo.is_loading,true);
  pending[1].reject(new Error('Synthetic previous-index failure'));
  assert.equal((await second).ignored,true);assert.deepEqual(a.apiErrorInfo,{});
  pending[2].resolve({data:{fields:[{field_name:'current'}],config_id:33,user_custom_config:{}}});
  await third;assert.equal(a.retrieve.configId,33);assert.equal(a.indexFieldInfo.is_loading,false);
});

test('index selection ignores superseded and canceled fields but still reports real field failures', async t => {
  const previousWindow = globalThis.window;
  globalThis.window = {};
  t.after(() => {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  });
  const store = app();
  const events = [];
  const queries = [];
  const pending = [];
  fieldsRequest = () => {
    const job = Promise.withResolvers();
    pending.push(job);
    return job.promise;
  };
  let request;
  store.storage = {};
  store.updateUnionIndexList = list => { store.unionIndexList = list; };
  store.requestIndexSetFieldInfo = () => (request = mod.requestIndexSetFieldInfoAction(store));
  store.requestIndexSetQuery = () => queries.push(store.indexId);
  const bar = loadScriptSetup(new URL('../src/features/retrieval/workbench/sub-bar/index.vue', import.meta.url), {
    useApplicationStore: () => store,
    useRoute: () => ({ params: {}, query: {} }),
    useRouter: () => ({ replace() {} }),
    isEqual: isDeepStrictEqual,
    RetrieveHelper: { setIndexsetId() {}, routeQueryTabValueFix: () => ({}), fire: event => events.push(event) },
    RetrieveEvent: { TREND_GRAPH_PENDING: 'pending', TREND_GRAPH_SEARCH: 'search' },
  }).setup({}, { expose() {}, emit() {} });
  const select = id => {
    bar.handleIndexSetSelected({ ids: [id], items: [], isUnionIndex: false, pid: [] });
    return request;
  };
  const first = select('A');
  const latest = select('B');
  pending[0].resolve({ data: { fields: [{ field_name: 'old' }] } });
  await first;
  assert.equal(store.indexSetQueryResult.is_error, false);
  assert.equal(store.indexFieldInfo.is_loading, true);
  assert.deepEqual(events, ['pending', 'pending']);
  pending[1].resolve({ data: { fields: [{ field_name: 'current' }] } });
  await latest;
  assert.equal(store.indexFieldInfo.fields[0].field_name, 'current');
  assert.deepEqual(queries, ['B']);

  const canceled = select('C');
  pending[2].reject({ code: 'ERR_CANCELED' });
  await canceled;
  assert.equal(store.indexSetQueryResult.exception_msg, '');
  assert.equal(store.indexSetQueryResult.is_error, false);
  assert.deepEqual(events, ['pending', 'pending', 'search', 'pending']);

  const failed = select('D');
  pending[3].reject(new Error('offline'));
  await failed;
  assert.equal(store.indexSetQueryResult.exception_msg, 'index-set-field-not-found');
  assert.equal(store.indexSetQueryResult.is_error, true);
  assert.deepEqual(queries, ['B']);
});

test('time changes stop after canceled or stale fields but still query when fields are ready', async () => {
  const calls = [];
  let response;
  const store = {
    indexItem: { isSceneFilterChanged: true },
    retrieveParams: {},
    updateIsSetDefaultTableColumn() {},
    updateIndexItemParams() {},
    requestIndexSetFieldInfo: async () => response,
    requestIndexSetQuery: () => calls.push('query'),
  };
  const bar = loadScriptSetup(new URL('../src/features/retrieval/workbench/sub-bar/time-setting.vue', import.meta.url), {
    useApplicationStore: () => store,
    useRoute: () => ({ query: {} }),
    useRouter: () => ({ replace() {} }),
    RetrieveUrlResolver: class { resolveParamsToUrl() { return {}; } },
    handleTransformToTimestamp: () => [1, 2],
    updateTimezone() {},
    RetrieveHelper: { fire: event => calls.push(event) },
    RetrieveEvent: { SEARCH_TIME_CHANGE: 'time', SEARCH_TIME_ZONE_CHANGE: 'zone' },
  }).setup({}, { expose() {} });
  response = { ignored: true, reason: 'request-canceled' };
  await bar.handleTimeRangeChange([1, 2]);
  response = { ignored: true, reason: 'stale-fields' };
  await bar.handleTimezoneChange('UTC');
  assert.deepEqual(calls, []);
  response = { data: { fields: [{}] } };
  await bar.handleTimeRangeChange([1, 2]);
  await bar.handleTimezoneChange('UTC');
  assert.deepEqual(calls, ['query', 'time', 'query', 'zone']);
});

test('field preflight failure always clears query loading and pagination flags', async () => {
  const original=fieldCache.getFieldList;fieldCache.getFieldList=()=>[];
  try {
    const a=app();a.requestIndexSetFieldInfo=()=>mod.requestIndexSetFieldInfoAction(a);
    Object.assign(a.indexSetQueryResult,{is_loading:true,is_pagination_loading:true});
    fieldsRequest=async()=>{throw new Error('Synthetic fields failure');};
    const result=await mod.requestIndexSetQueryAction(a,{});
    assert.equal(result.reason,'index-set-field-not-found');
    assert.equal(a.indexSetQueryResult.is_loading,false);
    assert.equal(a.indexSetQueryResult.is_pagination_loading,false);
    assert.equal(a.indexSetQueryResult.exception_msg,'index-set-field-not-found');
  }finally{fieldCache.getFieldList=original;}
});

test('a search waiting for old fields cannot start a worker for the new index', async () => {
  const original=fieldCache.getFieldList;fieldCache.getFieldList=()=>[];
  const previousWindow=globalThis.window,previousDocument=globalThis.document;
  globalThis.window={AJAX_URL_PREFIX:'/api'};globalThis.document={cookie:''};
  try {
    jobs.length=0;const pending=[],a=app();
    a.requestIndexSetFieldInfo=()=>mod.requestIndexSetFieldInfoAction(a);
    fieldsRequest=()=>new Promise(resolve=>pending.push(resolve));
    const first=mod.requestIndexSetQueryAction(a,{});
    a.indexId='900102';a.indexItem.ids=['900102'];
    const second=mod.requestIndexSetQueryAction(a,{});
    pending[1]({data:{fields:[{field_name:'log'}],config_id:42,user_custom_config:{}}});
    for(let i=0;i<20;i++)await Promise.resolve();
    assert.equal(jobs.length,1);
    assert.equal(a.indexSetQueryResult.is_loading,true);
    pending[0]({data:{fields:[{field_name:'stale'}],config_id:41,user_custom_config:{}}});
    assert.equal((await first).reason,'stale-search-intent');
    assert.equal(jobs.length,1);assert.equal(a.indexSetQueryResult.is_loading,true);
    jobs[0].resolve(response(['current']));await second;
    assert.deepEqual(a.indexSetQueryResult.row_keys,['current']);assert.equal(a.indexSetQueryResult.is_loading,false);
  }finally{fieldCache.getFieldList=original;globalThis.window=previousWindow;globalThis.document=previousDocument;}
});
