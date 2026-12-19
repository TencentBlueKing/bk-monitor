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

const assert = require('node:assert/strict');
const fs = require('node:fs');
const Module = require('node:module');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const loadTsModule = (filePath, mocks = {}) => {
  const absolutePath = path.resolve(__dirname, filePath);
  const source = fs.readFileSync(absolutePath, 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      allowJs: true,
      esModuleInterop: true,
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
    },
    fileName: absolutePath,
  });

  const compiled = new Module(absolutePath);
  compiled.filename = absolutePath;
  compiled.paths = Module._nodeModulePaths(path.dirname(absolutePath));

  const originalLoad = Module._load;
  Module._load = function mockedLoad(request, parent, isMain) {
    if (Object.prototype.hasOwnProperty.call(mocks, request)) {
      return mocks[request];
    }
    return originalLoad.call(this, request, parent, isMain);
  };

  try {
    compiled._compile(outputText, absolutePath);
  } finally {
    Module._load = originalLoad;
  }

  return compiled.exports;
};

const {
  INDEXEDDB_UNUSABLE_ERROR_MESSAGE,
  classifyIndexedDBError,
  formatIndexedDBDiagnosticReport,
  getIndexedDBCategoryMetadata,
  isIndexedDBUnavailableMessage,
} = loadTsModule('./indexeddb-diagnostic.ts');

const { categorizeIngestError } = loadTsModule('./retrieve-search-ingest.logger.ts');

test('classifyIndexedDBError maps DOM and Dexie error shapes to troubleshooting categories', () => {
  assert.equal(classifyIndexedDBError(new Error('anything'), { supported: false }).category, 'unsupported');

  const securityErr = Object.assign(new Error('The operation is insecure.'), { name: 'SecurityError' });
  assert.deepEqual(classifyIndexedDBError(securityErr), {
    category: 'security-restricted',
    errorName: 'SecurityError',
    errorMessage: 'The operation is insecure.',
  });

  const quotaErr = Object.assign(new Error('The quota has been exceeded.'), { name: 'QuotaExceededError' });
  assert.equal(classifyIndexedDBError(quotaErr).category, 'quota-exceeded');

  const versionErr = Object.assign(new Error('The requested version is less than existing version.'), {
    name: 'VersionError',
  });
  assert.equal(classifyIndexedDBError(versionErr).category, 'blocked-or-version');

  const wrappedDexieErr = {
    name: 'OpenFailedError',
    message: 'OpenFailedError',
    inner: {
      name: 'UnknownError',
      message: 'Internal error opening backing store for indexedDB.open.',
    },
  };
  assert.equal(classifyIndexedDBError(wrappedDexieErr).category, 'corrupted-or-open-failed');

  assert.equal(classifyIndexedDBError(new Error('unexpected failure')).category, 'unknown');
});

test('isIndexedDBUnavailableMessage detects IndexedDB errors without false positives on backend errors', () => {
  assert.equal(isIndexedDBUnavailableMessage(INDEXEDDB_UNUSABLE_ERROR_MESSAGE), true);
  assert.equal(
    isIndexedDBUnavailableMessage('IndexedDB is not usable in WebWorker search (write: QuotaExceededError: full)'),
    true,
  );
  assert.equal(isIndexedDBUnavailableMessage('[write] OpenFailedError: backing store failed'), true);
  assert.equal(isIndexedDBUnavailableMessage('IndexedDB open failed'), true);

  assert.equal(isIndexedDBUnavailableMessage('[fetch] Search request failed with status 500'), false);
  assert.equal(isIndexedDBUnavailableMessage('ES query quota exceeded'), false);
  assert.equal(isIndexedDBUnavailableMessage('检索结果为空'), false);
  assert.equal(isIndexedDBUnavailableMessage('index-set-not-found:(100)'), false);
  assert.equal(isIndexedDBUnavailableMessage(''), false);
  assert.equal(isIndexedDBUnavailableMessage(null), false);
});

test('getIndexedDBCategoryMetadata and formatIndexedDBDiagnosticReport provide complete troubleshooting info', () => {
  const categories = [
    'unsupported',
    'security-restricted',
    'quota-exceeded',
    'blocked-or-version',
    'corrupted-or-open-failed',
    'unknown',
  ];

  categories.forEach(category => {
    const meta = getIndexedDBCategoryMetadata(category);
    assert.ok([0, 1, 2].includes(meta.priorityStepIndex));
    assert.ok(meta.labelKey.length > 0);
    assert.ok(meta.summaryKey.length > 0);
  });

  const report = formatIndexedDBDiagnosticReport(
    {
      usable: false,
      supported: true,
      category: 'security-restricted',
      errorName: 'SecurityError',
      errorMessage: 'Access denied in private mode',
      stage: 'open',
      isSecureContext: true,
      isInIframe: true,
      origin: 'https://example.com',
      userAgent: 'TestBrowser/1.0',
      timestamp: 1700000000000,
    },
    INDEXEDDB_UNUSABLE_ERROR_MESSAGE,
  );

  assert.match(report, /Category: security-restricted/);
  assert.match(report, /Stage: open/);
  assert.match(report, /IndexedDB API Supported: yes/);
  assert.match(report, /Embedded In Iframe: yes/);
  assert.match(report, /Error Name: SecurityError/);
  assert.match(report, /Access denied in private mode/);
});

test('categorizeIngestError recognizes Dexie and IndexedDB storage errors', () => {
  assert.equal(categorizeIngestError(new Error('OpenFailedError: backing store unavailable')), 'indexeddb');
  assert.equal(categorizeIngestError(new Error('DatabaseClosedError: database closed')), 'indexeddb');
  assert.equal(categorizeIngestError(new Error('QuotaExceededError: disk full')), 'indexeddb');
  assert.equal(categorizeIngestError(new Error('Request timeout after 120000ms')), 'timeout');
  assert.equal(categorizeIngestError(new Error('Invalid search response: list required')), 'invalid-response');
});

test('storageHealthService tracks diagnostic state, recovers on recheck, and removes fallback copy', async () => {
  const prevWindow = globalThis.window;
  const warnings = [];
  let shouldFailOpen = true;
  let openError = Object.assign(new Error('Access denied'), { name: 'SecurityError' });
  let dbIsOpen = false;

  globalThis.window = {
    addEventListener: () => undefined,
    isSecureContext: true,
    location: { origin: 'https://example.com' },
    mainComponent: {
      $bkMessage: payload => warnings.push(payload.message),
    },
    self: null,
    top: null,
  };
  globalThis.window.self = globalThis.window;
  globalThis.window.top = globalThis.window;

  try {
    const mockDb = {
      isOpen: () => dbIsOpen,
      close: () => {
        dbIsOpen = false;
      },
      open: async () => {
        if (shouldFailOpen) {
          throw openError;
        }
        dbIsOpen = true;
      },
      activeRetrieveQueries: {
        where: () => ({
          belowOrEqual: () => ({ delete: async () => 0 }),
          above: () => ({ toArray: async () => [] }),
        }),
        limit: () => ({
          toArray: async () => [],
        }),
        delete: async () => undefined,
        put: async () => undefined,
      },
    };

    const { storageHealthService } = loadTsModule('../services/storage-health.service.ts', {
      '../core/db': { __esModule: true, default: mockDb },
      '../utils/indexeddb-diagnostic': loadTsModule('./indexeddb-diagnostic.ts'),
      '../utils/page-instance': { PAGE_INSTANCE_ID: 'test-page-id' },
    });

    assert.equal(await storageHealthService.ensureIndexedDBUsable(), false);
    let diag = storageHealthService.getIndexedDBDiagnostic();
    assert.equal(diag.usable, false);
    assert.equal(diag.supported, false);
    assert.equal(diag.category, 'unsupported');
    assert.equal(diag.stage, 'support-check');

    globalThis.window.indexedDB = {};
    shouldFailOpen = true;
    openError = Object.assign(new Error('The operation is insecure.'), { name: 'SecurityError' });

    assert.equal(await storageHealthService.recheckIndexedDBUsable(), false);
    diag = storageHealthService.getIndexedDBDiagnostic();
    assert.equal(diag.usable, false);
    assert.equal(diag.supported, true);
    assert.equal(diag.category, 'security-restricted');
    assert.equal(diag.errorName, 'SecurityError');
    assert.equal(diag.stage, 'open');

    shouldFailOpen = false;
    assert.equal(await storageHealthService.recheckIndexedDBUsable(), true);
    diag = storageHealthService.getIndexedDBDiagnostic();
    assert.equal(diag.usable, true);
    assert.equal(diag.category, 'none');
    assert.equal(diag.errorName, '');

    storageHealthService.notifyCompatibilityIssue();
    assert.equal(warnings.length, 1);
    assert.equal(warnings[0].includes('内存降级模式'), false);
    assert.match(warnings[0], /IndexedDB/);
  } finally {
    globalThis.window = prevWindow;
  }
});

test('retrieveSearchWorkerService rejects without fallback and propagates worker-write IndexedDB diagnostics', async () => {
  const prevWindow = globalThis.window;
  const prevWorker = globalThis.Worker;
  const prevURL = globalThis.URL;
  globalThis.window = { location: { origin: 'https://example.com' } };
  globalThis.Worker = function MockWorkerCtor() {};
  globalThis.URL = URL;

  try {
    const notifications = [];
    const recordedFailures = [];
    let idbUsable = false;

    const mockStorageHealthService = {
      ensureIndexedDBUsable: async () => idbUsable,
      notifyCompatibilityIssue: reason => notifications.push(reason || 'notified'),
      recordIndexedDBFailure: (error, stage, explicit) => {
        recordedFailures.push({ error, stage, explicit });
      },
    };
    const mockWorkerManager = {
      register: () => undefined,
      incrementMetric: () => undefined,
      update: () => undefined,
    };

    const fakeWorker = {
      onmessage: null,
      onerror: null,
      onmessageerror: null,
      terminate: () => undefined,
      postMessage(payload) {
        queueMicrotask(() => {
          fakeWorker.onmessage?.({
            data: {
              id: payload.id,
              ok: false,
              error: 'IndexedDB is not usable in WebWorker search (write: QuotaExceededError: disk full)',
              errorCategory: 'indexeddb',
              errorName: 'QuotaExceededError',
              rawErrorMessage: 'disk full',
              stage: 'write',
              queryKey: payload.queryKey,
            },
          });
        });
      },
    };

    const { retrieveSearchWorkerService } = loadTsModule('../services/retrieve-search-worker.service.ts', {
      './storage-health.service': { storageHealthService: mockStorageHealthService },
      './worker-manager.service': { workerManagerService: mockWorkerManager },
      '../utils/indexeddb-diagnostic': loadTsModule('./indexeddb-diagnostic.ts'),
      '../workers/create-retrieve-search-worker': {
        createRetrieveSearchWorker: () => fakeWorker,
        getRetrieveSearchWorkerUrl: () => 'mock-worker-url',
      },
      '../utils/page-instance': { createRequestId: () => 'req-1', PAGE_INSTANCE_ID: 'page-1' },
      '../utils/retrieve-search-ingest.logger': loadTsModule('./retrieve-search-ingest.logger.ts'),
    });

    await assert.rejects(
      () =>
        retrieveSearchWorkerService.searchStream({
          baseURL: '/api',
          body: {},
          queryKey: 'q-1',
          searchPath: '/search',
          writeMode: 'replace',
        }),
      new RegExp(INDEXEDDB_UNUSABLE_ERROR_MESSAGE),
    );
    assert.equal(notifications.length, 0);

    await assert.rejects(
      () =>
        retrieveSearchWorkerService.searchStream({
          baseURL: '/api',
          body: {},
          queryKey: 'q-2',
          searchPath: '/search',
          writeMode: 'append',
        }),
      new RegExp(INDEXEDDB_UNUSABLE_ERROR_MESSAGE),
    );
    assert.equal(notifications.length, 1);

    idbUsable = true;
    await assert.rejects(
      () =>
        retrieveSearchWorkerService.searchStream({
          baseURL: '/api',
          body: {},
          queryKey: 'q-3',
          searchPath: '/search',
          writeMode: 'replace',
        }),
      /QuotaExceededError/,
    );
    assert.equal(recordedFailures.length, 1);
    assert.equal(recordedFailures[0].stage, 'worker-write');
    assert.equal(recordedFailures[0].explicit.errorName, 'QuotaExceededError');
    assert.equal(recordedFailures[0].explicit.errorMessage, 'disk full');
  } finally {
    globalThis.window = prevWindow;
    globalThis.Worker = prevWorker;
    globalThis.URL = prevURL;
  }
});
