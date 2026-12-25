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

/* global require, __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { compileFunction } = require('node:vm');
const ts = require('typescript');

function harness() {
  const warnings = [];
  const browser = { addEventListener() {}, mainComponent: { $bkMessage: item => warnings.push(item) } };
  const db = {
    on: () => ({ unsubscribe() {} }),
    open: async () => {},
    transaction: async (mode, table, run) => run(),
    keyValues: { add: async () => {}, get: async () => ({ value: true }), delete: async () => {} },
  };
  const dependencies = {
    '../core/db': db,
    '../utils/page-instance': { createRequestId: prefix => prefix },
    '../repositories/retrieve-row.repository': { sanitizeCopyRow: row => row },
    './retrieve-row-projection.service': { estimateValueBytes: () => 8 },
    './worker-manager.service': { workerManagerService: { register() {}, incrementMetric() {}, update() {} } },
    '../workers/create-retrieve-search-worker': { getRetrieveSearchWorkerUrl: () => '' },
  };
  function load(file) {
    const filename = path.resolve(__dirname, '../src/storage', `${file}.ts`);
    const { outputText } = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
    });
    const result = {};
    compileFunction(outputText, ['exports', 'require', 'window', 'Worker'], { filename })(
      result,
      name => dependencies[name],
      browser,
      class {},
    );
    return result;
  }
  const diagnostic = load('utils/indexeddb-diagnostic');
  dependencies['../utils/indexeddb-diagnostic'] = diagnostic;
  dependencies['../utils/retrieve-search-ingest.logger'] = load('utils/retrieve-search-ingest.logger');
  dependencies['./storage-health.service'] = load('services/storage-health.service');
  return { browser, db, diagnostic, health: dependencies['./storage-health.service'].storageHealthService, load, warnings };
}

test('automatic checks report restricted access separately and never alter shared health', async () => {
  const { browser, db, diagnostic, health } = harness();
  assert.equal(diagnostic.inspectStorageEnvironment().supported, false);
  browser.isSecureContext = false;
  browser.top = {};
  Object.defineProperty(browser, 'indexedDB', {
    configurable: true,
    get() {
      throw new DOMException('', 'SecurityError');
    },
  });
  const restricted = await health.diagnoseSearchStorage();
  const env = diagnostic.inspectStorageEnvironment();
  assert.deepEqual(diagnostic.getStorageChecks(env, restricted), {
    browser: 'supported',
    api: 'denied',
    secure: 'insecure',
    page: 'embedded',
    open: 'skipped',
    transaction: 'skipped',
    usage: 'unknown',
  });
  assert.deepEqual(diagnostic.getStorageSteps(env, restricted.failure.category), ['frame', 'https', 'permissions', 'policy']);
  Object.defineProperty(browser, 'indexedDB', { value: { open() {} } });
  browser.navigator = { storage: { estimate: async () => ({ usage: 1, quota: 4 }) } };
  assert.equal(await health.ensureIndexedDBUsable(), true);
  db.keyValues.add = async () => {
    throw new DOMException('', 'QuotaExceededError');
  };
  const report = await health.diagnoseSearchStorage();
  const checks = diagnostic.getStorageChecks(diagnostic.inspectStorageEnvironment(), report);
  assert.equal(checks.usage, '25%');
  assert.equal(checks.open, 'passed');
  assert.equal(checks.transaction, 'failed');
  assert.equal(diagnostic.getStorageSteps(env, report.failure.category)[0], 'space');
  assert.equal(await health.ensureIndexedDBUsable(), true);
});

test('denied IndexedDB stops before dispatch; a failed write probe does not retry the query', async () => {
  const { browser, db, diagnostic, health, load } = harness();
  Object.defineProperty(browser, 'indexedDB', {
    configurable: true,
    get() {
      throw new DOMException('denied', 'SecurityError');
    },
  });
  const { retrieveSearchWorkerService: service } = load('services/retrieve-search-worker.service');
  await assert.rejects(service.searchStream({ queryKey: 'q' }), error => {
    assert.equal(error.message, diagnostic.INDEXEDDB_UNUSABLE);
    assert.equal(error.indexedDBFailure.category, 'restricted');
    return true;
  });
  assert.equal(diagnostic.isIndexedDBUnavailableMessage('[fetch] SecurityError'), false);
  Object.defineProperty(browser, 'indexedDB', { value: { open() {} } });
  db.keyValues.add = async () => {
    throw new DOMException('', 'QuotaExceededError');
  };
  assert.equal((await health.recheckIndexedDB()).category, 'quota');
  assert.equal(await health.ensureIndexedDBUsable(), false);
  db.keyValues.add = async () => {};
  assert.equal(await health.recheckIndexedDB(), undefined);
  assert.equal(await health.ensureIndexedDBUsable(), true);
});

test('storage failures never create volatile keys or substitute memory rows for persisted entries', async () => {
  const { browser, diagnostic, load, warnings } = harness();
  browser.indexedDB = { open() {} };
  const { RetrieveRowCacheService } = load('services/retrieve-row-cache.service');
  const fail = async () => {
    throw new DOMException('', 'QuotaExceededError');
  };
  const repo = {
    replaceRows: async () => ['q:0'],
    appendRows: fail,
    gc: async () => {},
    getEntitiesByKeys: fail,
    getRowsByKeys: fail,
    getCopyRowsByKeys: fail,
    getEntitiesByQuery: fail,
  };
  const cache = new RetrieveRowCacheService(repo);
  const rows = [{ n: 1 }];
  const error = { message: diagnostic.INDEXEDDB_UNUSABLE };
  assert.deepEqual(await cache.replaceRows('q', rows), ['q:0']);
  repo.replaceRows = fail;
  await assert.rejects(cache.replaceRows('new', rows), error);
  await assert.rejects(cache.appendRows('q', rows, 1), error);
  assert.deepEqual(cache.getMemoryRows(['new:0', 'q:1']), []);
  assert.deepEqual(cache.getMemoryRows(['q:0']), rows);
  await assert.rejects(cache.getRenderEntries(['q:0']), error);
  assert.deepEqual(await cache.getRowsByQuery('q'), []);
  assert.deepEqual(await cache.getRows(['q:0', 'q:1']), []);
  assert.deepEqual(await cache.getCopyRows(['q:0', 'q:1']), []);
  assert.equal(warnings.length, 1);
  repo.getEntitiesByKeys = async () => [undefined];
  assert.deepEqual(await cache.getRenderEntries(['q:0'], { allowPending: true }), [undefined]);
  await assert.rejects(cache.getRenderEntries(['q:0']), error);
});
