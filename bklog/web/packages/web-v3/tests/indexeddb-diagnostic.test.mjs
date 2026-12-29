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
import test from 'node:test';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const load = (path, deps) => loadTypeScript(new URL(`../src/platform/persistence/${path}.ts`, import.meta.url), deps);
const diagnostic = load('utils/indexeddb-diagnostic');
const logger = load('utils/retrieve-search-ingest.logger');
const { diagnoseIndexedDB, isIndexedDBUnavailableMessage, INDEXEDDB_UNUSABLE } = diagnostic;

test('classifies Dexie and browser exceptions without copying raw messages into state', () => {
  for (const [error, category] of [
    [{ name: 'MissingAPIError' }, 'unsupported'],
    [{ name: 'OpenFailedError', inner: { name: 'SecurityError' } }, 'restricted'],
    [{ name: 'BulkError', failures: [{ name: 'QuotaExceededError' }] }, 'quota'],
    [{ name: 'VersionError' }, 'blocked'],
    [{ name: 'DatabaseClosedError' }, 'open-failed'],
    [new Error('other'), 'unknown'],
  ]) {
    const info = diagnoseIndexedDB({ ...error, message: 'synthetic-private-value' }, 'worker-write');
    assert.equal(info.category, category);
    assert.equal(info.stage, 'worker-write');
    assert.doesNotMatch(JSON.stringify(info), /synthetic-private-value/);
  }
  for (const message of [INDEXEDDB_UNUSABLE, 'IndexedDB open failed', '[write] QuotaExceededError', '[indexeddb] SecurityError']) {
    assert.ok(isIndexedDBUnavailableMessage(message));
  }
  for (const message of [null, '', '[fetch] SecurityError', 'quota exceeded', 'Search request canceled', '[parse] IndexedDB', '[write] TypeError']) {
    assert.equal(isIndexedDBUnavailableMessage(message), false);
  }
  for (const name of ['OpenFailedError', 'DatabaseClosedError', 'QuotaExceededError']) {
    assert.equal(logger.categorizeIngestError(new DOMException('test', name)), 'indexeddb');
  }
  assert.equal(logger.categorizeIngestError('ES query quota exceeded'), 'unknown');
  assert.equal(logger.categorizeIngestError('Request timeout'), 'timeout');
  assert.equal(logger.categorizeIngestError('Invalid search response'), 'invalid-response');
});

function healthFixture(t, browser) {
  const previous = globalThis.window;
  globalThis.window = { addEventListener() {}, ...browser };
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  const listeners = new Set();
  const db = {
    on(name, handler) {
      assert.equal(name, 'blocked');
      if (handler) listeners.add(handler);
      return { unsubscribe: listener => listeners.delete(listener) };
    },
    open: async () => {},
    transaction: async (mode, table, run) => {
      assert.equal(mode, 'rw');
      assert.equal(table, db.keyValues);
      return run();
    },
    keyValues: { add: async () => {}, get: async () => ({ value: true }), delete: async () => {} },
  };
  const warnings = [];
  const { storageHealthService: health } = load('services/storage-health.service', {
    'tdesign-vue-next': { MessagePlugin: { warning: message => warnings.push(message) } },
    '@/platform/i18n/i18n': { t: key => key },
    '../core/db': db,
    '../utils/indexeddb-diagnostic': diagnostic,
    '../utils/page-instance': { PAGE_INSTANCE_ID: 'test', createRequestId: prefix => prefix },
  });
  return { db, health, listeners, warnings };
}

test('automatic checks distinguish browser support, blocked API and skipped operations', async t => {
  const { db, health } = healthFixture(t, { self: {}, top: {}, isSecureContext: false });
  let opens = 0;
  db.open = async () => { opens++; };
  assert.equal(diagnostic.inspectStorageEnvironment().supported, false);
  Object.defineProperty(window, 'indexedDB', { get() { throw new DOMException('', 'SecurityError'); } });
  const env = diagnostic.inspectStorageEnvironment();
  const report = await health.diagnoseSearchStorage();
  assert.deepEqual(diagnostic.getStorageChecks(env, report), {
    browser: 'supported', api: 'denied', secure: 'insecure', page: 'embedded',
    open: 'skipped', transaction: 'skipped', usage: 'unknown',
  });
  assert.equal(opens, 0);
  assert.deepEqual(diagnostic.getStorageSteps(env, report.failure.category), ['frame', 'https', 'permissions', 'policy']);
});

test('automatic probes are isolated from cached health and optional estimates do not gate retry', async t => {
  const { db, health, listeners } = healthFixture(t, {
    indexedDB: { open() {} }, isSecureContext: true,
    navigator: { storage: { estimate: async () => ({ usage: 97, quota: 100 }) } },
  });
  const env = diagnostic.inspectStorageEnvironment();
  assert.equal(diagnostic.getStorageChecks(env).transaction, 'checking');
  assert.equal(await health.ensureIndexedDBUsable(), true);
  const open = db.open;
  db.open = async () => { throw new DOMException('', 'VersionError'); };
  const blocked = await health.diagnoseSearchStorage();
  assert.equal(diagnostic.getStorageChecks(env, blocked).open, 'failed');
  assert.equal(diagnostic.getStorageChecks(env, blocked).transaction, 'skipped');
  assert.equal(diagnostic.getStorageSteps(env, blocked.failure.category)[0], 'tabs');
  db.open = async () => { throw new DOMException('', 'MissingAPIError'); };
  const restored = await health.diagnoseSearchStorage();
  assert.equal(diagnostic.getStorageChecks(env, restored).api, 'available');
  assert.equal(diagnostic.getStorageSteps(env, restored.failure.category)[0], 'reload');
  db.open = open;
  const add = db.keyValues.add;
  db.keyValues.add = async () => { throw new DOMException('', 'QuotaExceededError'); };
  const quota = await health.diagnoseSearchStorage();
  const checks = diagnostic.getStorageChecks(env, quota);
  assert.equal(checks.open, 'passed');
  assert.equal(checks.transaction, 'failed');
  assert.equal(checks.usage, '97%');
  assert.deepEqual(diagnostic.getStorageSteps(env, quota.failure.category, quota.usage), ['space', 'policy']);
  assert.equal(await health.ensureIndexedDBUsable(), true);
  db.keyValues.add = add;
  window.navigator.storage.estimate = async () => { throw new Error('not accessible'); };
  const retry = await health.diagnoseSearchStorage(true);
  assert.equal(retry.failure, undefined);
  assert.equal(diagnostic.getStorageChecks(env, retry).transaction, 'passed');
  assert.equal(diagnostic.getStorageChecks(env, retry).usage, 'unknown');
  assert.equal(listeners.size, 0);
});

test('missing API, denied getter, blocked upgrades, failed read and recovery are distinct', async t => {
  const { db, health, listeners, warnings } = healthFixture(t);
  assert.equal((await health.checkIndexedDB()).category, 'unsupported');
  Object.defineProperty(window, 'indexedDB', { configurable: true, get() { throw new DOMException('', 'SecurityError'); } });
  assert.equal(health.isIndexedDBSupported(), false);
  assert.equal((await health.recheckIndexedDB()).category, 'restricted');
  Object.defineProperty(window, 'indexedDB', { value: { open() {} } });
  db.open = () => {
    for (const callback of listeners) callback();
    return new Promise(() => {});
  };
  assert.equal((await health.recheckIndexedDB()).category, 'blocked');
  assert.equal(listeners.size, 0);
  let opens = 0;
  db.open = async () => { opens++; };
  const table = db.keyValues;
  const { get } = table;
  table.get = async () => { throw new DOMException('', 'InvalidStateError'); };
  assert.equal((await health.recheckIndexedDB()).category, 'open-failed');
  assert.equal(await health.ensureIndexedDBUsable(), false);
  table.get = get;
  table.add = async () => { throw new DOMException('', 'QuotaExceededError'); };
  assert.equal((await health.recheckIndexedDB()).category, 'quota');
  const calls = [];
  table.add = async row => calls.push(['add', row.key]);
  table.delete = async key => calls.push(['delete', key]);
  assert.equal(await health.recheckIndexedDB(), undefined);
  assert.deepEqual(calls, [['add', 'indexeddb-check'], ['delete', 'indexeddb-check']]);
  assert.equal(await health.ensureIndexedDBUsable(), true);
  assert.equal(opens, 3);
  assert.equal(listeners.size, 0);
  assert.equal(warnings.length, 0);
  health.notifyCompatibilityIssue();
  health.notifyCompatibilityIssue();
  assert.deepEqual(warnings, [{ content: 'indexeddb_access_failed' }]);
});

test('only persisted keys enter the LRU; failed reads cannot serve stale or partial rows', async t => {
  const { health, warnings } = healthFixture(t, { indexedDB: { open() {} } });
  const { RetrieveRowCacheService } = load('services/retrieve-row-cache.service', {
    '../repositories/retrieve-row.repository.ts': { sanitizeCopyRow: value => value },
    '../utils/page-instance': {},
    '../utils/indexeddb-diagnostic': diagnostic,
    './retrieve-row-projection.service.ts': { estimateValueBytes: () => 10 },
    './storage-health.service.ts': { storageHealthService: health },
  });
  const fail = async () => { throw new DOMException('', 'QuotaExceededError'); };
  const repository = {
    replaceRows: async () => ['q:0'], appendRows: fail, gc: async () => {},
    getEntitiesByKeys: fail, getRowsByKeys: fail, getCopyRowsByKeys: fail, getEntitiesByQuery: fail,
  };
  const cache = new RetrieveRowCacheService(repository);
  const rows = [{ n: 1 }];
  assert.deepEqual(await cache.replaceRows('q', rows), ['q:0']);
  repository.replaceRows = fail;
  await assert.rejects(cache.replaceRows('new', rows), { message: INDEXEDDB_UNUSABLE });
  await assert.rejects(cache.appendRows('q', rows, 1), { message: INDEXEDDB_UNUSABLE });
  assert.deepEqual(cache.getMemoryRows(['q:0']), rows);
  assert.deepEqual(cache.getMemoryRows(['new:0', 'q:1']), []);
  await assert.rejects(cache.getRenderEntries(['q:0']), { message: INDEXEDDB_UNUSABLE });
  assert.deepEqual(await cache.getRowsByQuery('q'), []);
  assert.deepEqual(await cache.getRows(['q:0', 'q:1']), []);
  assert.deepEqual(await cache.getCopyRows(['q:0', 'q:1']), []);
  assert.equal(warnings.length, 1);
  repository.getEntitiesByKeys = async () => [undefined];
  assert.deepEqual(await cache.getRenderEntries(['q:0'], { allowPending: true }), [undefined]);
  await assert.rejects(cache.getRenderEntries(['q:0']), { message: INDEXEDDB_UNUSABLE });
});

test('JSON and NDJSON write failures cross the worker boundary without exposing row data or disabling reads', async t => {
  const { health } = healthFixture(t, { indexedDB: { open() {} } });
  const previous = { self: globalThis.self, Worker: globalThis.Worker };
  t.after(() => {
    for (const [key, value] of Object.entries(previous)) {
      if (value === undefined) delete globalThis[key];
      else globalThis[key] = value;
    }
  });
  globalThis.Worker = class {};
  let worker;
  let resets = 0;
  let stage;
  const fail = async name => {
    if (stage === name) throw new DOMException('synthetic-private-value', 'QuotaExceededError');
  };
  const repository = {
    appendRows: () => fail('append'),
    replaceRows: () => fail('replace'),
    createStreamWriter: () => ({
      init: () => fail('init'),
      appendRow: () => fail('row'),
      getPartialRowKeys: () => [],
      finish: () => fail('finish'),
    }),
  };
  globalThis.self = { postMessage: data => worker.onmessage({ data: structuredClone(data) }) };
  t.mock.method(globalThis, 'fetch', async () => new Response('{}'));
  load('workers/retrieve-search.worker', {
    'json-bignumber': { parse: () => ({ result: true, data: { list: [], origin_log_list: [] } }) },
    '../repositories/retrieve-row.repository.ts': { getRetrieveRowRepository: () => repository },
    '../utils/clone-search-value': { cloneSearchMeta: x => x },
    '../utils/ndjson-stream': {
      isSearchJsonEnvelope: () => false,
      shouldUseNDJSONStream: () => !['replace', 'append'].includes(stage),
      async *parseNDJSONByteStream() {
        yield { event: 'meta' };
        yield { event: 'row', index: 0, data: {} };
      },
    },
    '../utils/indexeddb-diagnostic': diagnostic,
    '../utils/retrieve-search-ingest.logger.ts': logger,
    '../utils/sanitize-bidi': { sanitizeBidi: x => x },
  });
  const { retrieveSearchWorkerService: service } = load('services/retrieve-search-worker.service', {
    '@/shared/lib/worker-message': { toWorkerMessage: x => x },
    './storage-health.service.ts': { storageHealthService: health },
    './worker-manager.service.ts': { workerManagerService: { register() {}, incrementMetric() {}, update() {} } },
    '../workers/create-retrieve-search-worker': {
      getRetrieveSearchWorkerUrl: () => '',
      createRetrieveSearchWorker() {
        worker = { postMessage: data => self.onmessage({ data }), terminate() { resets++; } };
        return worker;
      },
    },
    '../utils/page-instance': { createRequestId: () => stage, PAGE_INSTANCE_ID: 'test' },
    '../utils/indexeddb-diagnostic': diagnostic,
    '../utils/retrieve-search-ingest.logger.ts': logger,
  });
  const request = { baseURL: 'https://example.com', searchPath: '/search', queryKey: 'test', body: {}, timeout: 1000 };
  for (stage of ['replace', 'append', 'init', 'row', 'finish']) {
    await assert.rejects(service.searchStream({ ...request, writeMode: stage === 'append' ? 'append' : 'replace' }), error => {
      assert.equal(error.message, INDEXEDDB_UNUSABLE);
      assert.equal(error.indexedDBFailure.stage, 'worker-write');
      assert.equal(error.indexedDBFailure.category, 'quota');
      return true;
    });
    assert.equal(await health.ensureIndexedDBUsable(), true);
  }
  assert.equal(resets, 5);
  stage = 'network';
  globalThis.fetch.mock.mockImplementation(async () => { throw new DOMException('denied', 'SecurityError'); });
  await assert.rejects(service.searchStream(request), { message: '[fetch] denied' });
  assert.equal(resets, 5);
});
