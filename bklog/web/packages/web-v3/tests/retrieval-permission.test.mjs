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
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const persistence = path => new URL(`../src/platform/persistence/${path}.ts`, import.meta.url);

test('standalone search hands a denied Blob to the page; a denied tail pauses until manual retry', async t => {
  const previous = globalThis.window;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  const base = new URL('../src/features/retrieval/workspace/search-result/original-log/standalone-tab/', import.meta.url);
  const { requestStandaloneSearch } = loadTypeScript(new URL('search-runner.ts', base), {
    '@/platform/http/index': { axiosInstance: async config => {
      assert.equal(config.permissionMode, 'local');
      return { data: new Blob(['{"code":9900403,"result":false}']) };
    } },
    '@/platform/i18n/i18n': { t: key => key },
    '@/shared/lib/util': { readBlobRespToJson: async body => JSON.parse(await body.text()) },
  });
  await assert.rejects(requestStandaloneSearch({ indexSetId: 1, routeQuery: {}, query: {} }),
    error => error.permissionFailure.subject === 'unknown' && error.message === 'permission_unknown_subject');
  const requests = t.mock.fn(async () => { throw { status: 403 }; });
  const deps = {
    vue: { ...Vue, onBeforeUnmount() {} },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/app/state/domains/retrieve-store': {},
    '@/platform/services': { ServicesInstance: { retrieve: { getRealTimeLog: requests } } },
    '@/shared/composables/use-locale': () => ({ t: key => key }),
    '@/shared/composables/use-field-name': () => ({}),
    '@/platform/persistence/index': {}, '@/shared/lib/message': {}, '@/shared/lib/util': {},
    '@/platform/persistence/utils/retrieve-render-meta': {},
    '../../components/data-filter/fields-config/default-display-fields': {},
    './resolve-related-log-target-row': {},
    './realtime-cursor': { flattenLogParams: row => row, createRealtimeCursor: row => row, buildRealtimeTailRequest: () => ({}) },
  };
  const { useRealtimeRelatedLog } = loadTypeScript(new URL('hooks/use-realtime-related-log.ts', base), {
    ...deps, './use-common-related-log': loadTypeScript(new URL('hooks/use-common-related-log.ts', base), deps),
  });
  const vm = useRealtimeRelatedLog({ indexSetId: Vue.ref(1), targetRow: Vue.ref({ dtEventTimeStamp: 1 }) });
  t.after(vm.dispose);
  await vm.init();
  assert.equal(vm.permissionIssue.value.failure.kind, 'restricted');
  assert.equal(vm.isPolling.value, false);
  assert.equal(vm.error.value, '');
  assert.equal(requests.mock.callCount(), 1);
  await vm.permissionIssue.value.retry();
  assert.equal(requests.mock.callCount(), 2);
  assert.equal(vm.isPolling.value, false);
});

test('worker transports HTTP and stream failures without writing rows or discarding permission metadata', async t => {
  const { self, Worker } = globalThis;
  t.after(() => {
    if (self === undefined) delete globalThis.self;
    else globalThis.self = self;
    if (Worker === undefined) delete globalThis.Worker;
    else globalThis.Worker = Worker;
  });
  const worker = { postMessage: data => globalThis.self.onmessage({ data }) };
  globalThis.Worker = class {};
  globalThis.self = { postMessage: data => worker.onmessage({ data: structuredClone(data) }) };
  const logger = { computeIngestTimeout: () => 1000, categorizeIngestError: () => 'fetch' };
  const sanitize = loadTypeScript(persistence('utils/sanitize-bidi'));
  const clone = loadTypeScript(persistence('utils/clone-search-value'), {
    './normalize-storage-value': loadTypeScript(persistence('utils/normalize-storage-value')),
  });
  const ndjson = loadTypeScript(persistence('utils/ndjson-stream'), { './sanitize-bidi': sanitize });
  const init = t.mock.fn();
  loadTypeScript(persistence('workers/retrieve-search.worker'), {
    '../repositories/retrieve-row.repository.ts': {
      getRetrieveRowRepository: () => ({ createStreamWriter: () => ({ init }), replaceRows: () => ['row'] }),
    },
    '../utils/clone-search-value': clone,
    '../utils/ndjson-stream': ndjson,
    '../utils/retrieve-search-ingest.logger.ts': logger,
    '../utils/sanitize-bidi': sanitize,
  });
  let seq = 0;
  const { retrieveSearchWorkerService } = loadTypeScript(persistence('services/retrieve-search-worker.service'), {
    '@/shared/lib/worker-message': { toWorkerMessage: structuredClone },
    './storage-health.service.ts': { storageHealthService: { ensureIndexedDBUsable: async () => true } },
    './worker-manager.service.ts': { workerManagerService: { register() {}, update() {}, incrementMetric() {} } },
    '../workers/create-retrieve-search-worker': {
      createRetrieveSearchWorker: () => worker,
      getRetrieveSearchWorkerUrl: () => '',
    },
    '../utils/page-instance': { createRequestId: () => String(++seq), PAGE_INSTANCE_ID: 'unit' },
    '../utils/retrieve-search-ingest.logger.ts': logger,
  });
  let response;
  t.mock.method(globalThis, 'fetch', async () => response);
  const meta = [];
  const run = () => retrieveSearchWorkerService.searchStream({
    baseURL: 'https://example.com', body: {}, searchPath: '/search', queryKey: 'unit',
    onProgress: progress => { if (progress.meta) meta.push(progress.meta); },
  });
  const denied = { code: 9900403, result: false, permission: { actions: [{ name: 'read' }] }, data: { apply_url: '/apply' } };
  response = Response.json(denied, { status: 403 });
  const http = await run();
  assert.equal(http.status, 403);
  assert.equal(http.result, false);
  assert.equal(http.code, denied.code);
  assert.deepEqual(http.data, denied.data);
  assert.deepEqual(http.permission, denied.permission);
  response = new Response('', { status: 403 });
  const empty = await run();
  assert.equal(empty.status, 403);
  assert.equal(empty.result, false);
  const { parsePermissionFailure } = loadTypeScript(new URL('../src/platform/http/permission.ts', import.meta.url));
  assert.equal(parsePermissionFailure(empty)?.kind, 'restricted');
  response = Response.json({ message: 'invalid request' }, { status: 403 });
  const diagnostic = await run();
  assert.equal(diagnostic.message, 'invalid request');
  assert.equal(parsePermissionFailure(diagnostic), undefined);
  response = new Response(`${JSON.stringify({ event: 'meta', ...denied })}\n{"event":"done"}`, {
    status: 403, headers: { 'content-type': 'application/x-ndjson' },
  });
  const failedStream = await run();
  assert.equal(failedStream.status, 403);
  assert.deepEqual(failedStream.permission, denied.permission);
  response = new Response(JSON.stringify({ code: denied.code, permission: denied.permission }));
  const untyped = await run();
  assert.equal(untyped.code, denied.code);
  assert.equal(untyped.result, false);
  response = new Response(JSON.stringify({ event: 'meta', ...denied }), {
    headers: { 'content-type': 'application/x-ndjson' },
  });
  const stream = await run();
  assert.deepEqual(meta, [denied]);
  assert.equal(stream.result, false);
  assert.deepEqual(stream.permission, denied.permission);
  assert.deepEqual(stream.rowKeys, []);
  assert.equal(init.mock.callCount(), 0);
  response = Response.json({ result: true, data: { list: [{}], origin_log_list: [{}], total: 1 } });
  const success = await run();
  assert.equal(success.result, true);
  assert.deepEqual(success.rowKeys, ['row']);
  assert.deepEqual(success.data, { total: 1 });
});

function retrievalComponent(path, store, dependencies) {
  const file = new URL(`../src/features/retrieval/${path}/index.tsx`, import.meta.url);
  const imports = {};
  for (const [, id] of readFileSync(file, 'utf8').matchAll(/from ['"]([^'"]+)['"]/g)) {
    if (!id.endsWith('/permission') && !id.endsWith('/permission-actions')) imports[id] = {};
  }
  return loadTypeScript(file, {
    ...imports,
    vue: { ...Vue, inject: (_, value) => value, onMounted() {}, onBeforeUnmount() {} },
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/shared/composables/use-locale': () => ({ $t: key => key, t: key => key }),
    '@/shared/composables/use-field-alias-request-params': () => ({ alias_settings: Vue.ref({}) }),
    'lodash-es': { debounce: fn => Object.assign(fn, { cancel() {} }), cloneDeep: structuredClone },
    ...dependencies,
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;
}

test('chart SQL parses each Blob once, handles business and empty HTTP failures, and ignores stale errors', async () => {
  const dialogs = [], events = [];
  const store = Vue.reactive({ indexId: 'a', retrieveParams: {}, updateState: value => dialogs.push(value.authDialogData) });
  let response, query, reads = 0;
  const component = retrievalComponent('workbench/search-result-panel/graph-analysis/sql-editor', store, {
    '@/platform/request/index': { requestBlob: async () => response },
    '@/shared/lib/util': {
      readBlobRespToJson: async blob => { reads++; return JSON.parse(await blob.text()); },
      parseBigNumberList: list => list,
    },
    '@/shared/composables/use-retrieve-event': () => ({ addEvent() {} }),
    '@/shared/composables/use-resize-observe': () => {},
    '../../../../retrieve-helper': { __esModule: true, default: { reportLog() {} }, RetrieveEvent: {} },
    './use-editor': () => ({ editorInstance: Vue.shallowRef({ getValue: () => 'SELECT 1' }) }),
    'sql-formatter': { transactsql: { tokenizerOptions: { identTypes: [], identChars: {} } } },
  });
  component.setup({}, { emit: (...args) => events.push(args), expose: api => { query = api.handleQueryBtnClick; } });
  response = Response.json({ code: '9900403', result: false });
  await query();
  assert.equal(dialogs[0].code, '9900403');
  response = new Response('', { status: 403 });
  await query();
  assert.equal(dialogs[1].status, 403);
  response = Response.json({ result: true, data: { list: [] } });
  assert.equal((await query()).result, true);
  assert.equal(reads, 3);
  response = new Response('', { status: 403 });
  const stale = query();
  store.indexId = 'b';
  await stale;
  assert.equal(dialogs.length, 2);
  assert.equal(events.filter(([event, data]) => event === 'error' && !data.result).length, 2);
});

test('chart download handles JSON denials and leaves a successful CSV stream untouched for the file writer', async t => {
  const previousWindow = globalThis.window;
  const writes = [];
  globalThis.window = {
    AJAX_URL_PREFIX: '/api',
    showSaveFilePicker: async () => ({
      createWritable: async () => ({ write: bytes => writes.push(...bytes), close() {} }),
    }),
  };
  t.after(() => {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  });
  let response;
  t.mock.method(globalThis, 'fetch', async () => response);
  const dialogs = [];
  const store = { indexItem: { chart_params: {} }, retrieveParams: {}, updateState: value => dialogs.push(value.authDialogData) };
  const component = retrievalComponent('workbench/search-result-panel/graph-analysis/chart', store, {
    './use-chart-render': () => ({ destroyInstance() {} }),
    '@/shared/lib/util': { getRegExp: () => /./ },
    'tdesign-vue-next': { Table: 't-table', Pagination: 't-pagination' },
    dayjs: () => ({ format: () => 'date' }),
  });
  const props = Vue.reactive({
    chartCounter: 0,
    chartOptions: { type: 'table', category: 'table', data: { list: [{}] } },
  });
  const { renderContext } = component.setup(props, { slots: {} });
  props.chartCounter++;
  await Vue.nextTick();
  const actions = renderContext().children[0][0].children.find(child => child.props.class === 'chart-result-actions');
  const download = actions.children[0].props.onClick;
  response = Response.json({ result: false, code: 9900403 });
  await download();
  response = new Response('', { status: 403 });
  await download();
  assert.equal(dialogs[0].code, '9900403');
  assert.equal(dialogs[1].status, 403);
  assert.deepEqual(writes, []);
  response = new Response('a,b', { headers: { 'content-type': 'text/csv' } });
  await download();
  assert.deepEqual(writes, [...new TextEncoder().encode('a,b')]);
});

test('origin log ignores superseded requests and presents repeated permission meta and completion once', async t => {
  const previousWindow = globalThis.window;
  globalThis.window = { AJAX_URL_PREFIX: '/api' };
  t.after(() => {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  });
  const jobs = [], dialogs = [];
  const store = { indexFieldInfo: { default_sort_list: [] }, updateState: value => dialogs.push(value.authDialogData) };
  const path = 'workspace/search-result/original-log/components/origin-log-result';
  const component = retrievalComponent(path, store, {
    './resolve-origin-log-stream-mode': loadTypeScript(new URL(
      `../src/features/retrieval/${path}/resolve-origin-log-stream-mode.ts`, import.meta.url,
    )),
    './build-origin-log-search-fields': {
      buildOriginLogSearchHeaders: () => ({}), buildOriginLogSearchFieldPayload: () => ({}),
    },
    '@/platform/persistence/index': {
      relatedLogSearchRowCacheService: { createQueryKey: () => `q${jobs.length}`, releaseQuery() {}, async clearQuery() {} },
      retrieveSearchWorkerService: {
        cancelSearch() {},
        searchStream(options) {
          const job = Promise.withResolvers();
          options.onRequestId(options.queryKey);
          jobs.push({ ...job, options });
          return job.promise;
        },
      },
    },
  });
  const render = component.setup({ retrieveParams: {}, indexSetId: 1 }, { expose() {}, emit() {} });
  const bar = render().children.find(child => child.props.class?.includes?.('search-main')).children[0];
  bar.ref.r.value = { getValue: () => '' };
  bar.props.onSearch('sql');
  bar.props.onSearch('sql');
  const denied = { result: false, code: 9900403, permission: { actions: [{ name: 'read' }] }, apply_url: '/apply', message: 'denied' };
  for (const job of jobs) {
    const { queryKey, onProgress } = job.options;
    onProgress({ queryKey, stage: 'meta', meta: denied });
    onProgress({ queryKey, stage: 'meta', meta: denied });
    job.resolve(denied);
  }
  await Promise.all(jobs.map(job => job.promise));
  assert.equal(dialogs.length, 1);
  assert.equal(dialogs[0].apply_url, '/apply');
});
