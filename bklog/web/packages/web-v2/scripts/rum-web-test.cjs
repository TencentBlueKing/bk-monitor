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

/* global require, __dirname */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { compileFunction } = require('node:vm');
const ts = require('typescript');
const Vue = require('vue');
const VueRouter = require('vue-router');
const { BkRumWeb, resolveConfig } = require('@blueking/rum-web');

Vue.use(VueRouter);

const telemetryFile = path.resolve(__dirname, '../src/open-telemetry.ts');
const compiledTelemetry = ts.transpileModule(fs.readFileSync(telemetryFile, 'utf8'), {
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    esModuleInterop: true,
  },
}).outputText;
const loadTelemetry = compileFunction(compiledTelemetry, ['require', 'module', 'exports', 'window', 'URL', 'process'], {
  filename: telemetryFile,
});

function createHarness(t, options = {}) {
  const calls = {
    reportError: [],
    setUser: [],
    consoleError: [],
    consoleWarn: [],
    shutdownCount: 0,
  };
  const previousGlobalErrorHandler = Vue.config.errorHandler;
  Vue.config.errorHandler = options.errorHandler;

  const owner = {
    VERSION: '1.0.0-test',
    location: {
      origin: 'https://log.example.com',
      href: 'https://log.example.com/#/retrieve?spaceUid=space-1',
    },
    console: {
      error: (...args) => calls.consoleError.push(args),
      warn: (...args) => calls.consoleWarn.push(args),
    },
    BKLOG_RUM: {
      enabled: true,
      sdk: 'otlp',
      endpoint: 'https://rum.example.com',
      token: 'test-rum-token',
    },
    ...options.window,
  };

  const viewActive = options.viewActive !== undefined ? options.viewActive : true;
  const sampled = options.sampled !== undefined ? options.sampled : true;

  class RumSpy {
    constructor(config) {
      if (options.throwOnConstruct) {
        throw new Error('simulated init error');
      }
      this.config = resolveConfig(config);
    }

    isViewActive() {
      return viewActive;
    }

    reportError(error, context) {
      calls.reportError.push({ error, context });
    }

    setUser(user) {
      if (options.throwOnSetUser) {
        throw new Error('simulated setUser error');
      }
      calls.setUser.push(user);
    }

    async shutdown() {
      calls.shutdownCount += 1;
      for (const plugin of this.config.extensions.plugins || []) {
        if (plugin.shutdown) await plugin.shutdown();
      }
    }
  }

  const mod = { exports: {} };
  const RumClass = options.useRealSdk ? BkRumWeb : RumSpy;
  loadTelemetry(
    name => {
      if (name === '@blueking/rum-web') {
        return { BkRumWeb: RumClass };
      }
      if (name === 'vue') {
        return { __esModule: true, default: Vue };
      }
      throw new Error(`Unexpected dependency: ${name}`);
    },
    mod,
    mod.exports,
    owner,
    URL,
    { env: { NODE_ENV: 'test' } },
  );

  const startPlugins = () => {
    const instance = mod.exports.bkOTInstance;
    if (!instance) {
      return;
    }
    for (const plugin of instance.config.extensions.plugins || []) {
      if (!plugin.init) continue;
      plugin.init({
        isSampled: () => sampled,
        isViewActive: () => viewActive,
      });
    }
  };

  t.after(async () => {
    await mod.exports.shutdownOpenTelemetry();
    Vue.config.errorHandler = previousGlobalErrorHandler;
  });

  return {
    calls,
    owner,
    exports: mod.exports,
    startPlugins,
  };
}

test('gating, monitor host exclusion, singleton, and error isolation work safely', async t => {
  // 1. Disabled via BKLOG_RUM.enabled = false
  {
    const h = createHarness(t, {
      window: {
        BKLOG_RUM: { enabled: false, endpoint: 'https://rum.example.com', token: 't' },
      },
    });
    assert.equal(h.exports.canStartRum(), false);
    assert.equal(h.exports.initOpenTelemetry(), undefined);
  }

  // 2. Excluded when embedded as monitor component
  {
    const h = createHarness(t, {
      window: {
        __IS_MONITOR_COMPONENT__: true,
        BKLOG_RUM: { enabled: true, endpoint: 'https://rum.example.com', token: 't' },
      },
    });
    assert.equal(h.exports.canStartRum(), false);
    assert.equal(h.exports.initOpenTelemetry(), undefined);
  }

  // 3. Hydrates window.BKLOG_RUM from BKLOG_RUM_* env globals and ignores whitespace endpoint
  {
    const h = createHarness(t, {
      window: {
        BKLOG_RUM: undefined,
        BKLOG_RUM_ENABLED: 'true',
        BKLOG_RUM_ENDPOINT: '   ',
        BKLOG_RUM_TOKEN: 't1',
      },
    });
    assert.equal(h.exports.canStartRum(), false);
    assert.deepEqual(h.owner.BKLOG_RUM, {
      enabled: true,
      sdk: 'otlp',
      endpoint: '   ',
      token: 't1',
    });
  }

  // 4. Construction failure never throws and returns undefined
  {
    const h = createHarness(t, { throwOnConstruct: true });
    assert.equal(h.exports.initOpenTelemetry(), undefined);
    assert.equal(h.calls.consoleWarn.length, 1);
  }

  // 5. setRumUser failure never throws, and singleton returns the same instance
  {
    const h = createHarness(t, { throwOnSetUser: true });
    const first = h.exports.initOpenTelemetry();
    const second = h.exports.initOpenTelemetry();
    assert.ok(first);
    assert.equal(second, first);
    assert.doesNotThrow(() => h.exports.setRumUser({ id: 'test-user' }));
  }
});

test('string flags and invalid endpoints follow the same startup rules as V3', t => {
  for (const [enabled, endpoint, expected] of [
    ['false', 'https://rum.example.com', false],
    [' TRUE ', 'https://rum.example.com', true],
    [true, null, false],
    [true, ' /v1/rum/ ', false],
  ]) {
    const h = createHarness(t, { window: { BKLOG_RUM: { enabled, endpoint } } });
    assert.equal(Boolean(h.exports.initOpenTelemetry()), expected);
  }
});

test('SDK configuration matches @blueking/rum-web 0.1.11 defaults and privacy rules', t => {
  const h = createHarness(t, {
    window: {
      BKLOG_RUM: {
        enabled: true,
        endpoint: 'https://rum.example.com/v1/rum/',
        token: 'test-rum-token',
      },
    },
  });
  const instance = h.exports.initOpenTelemetry();
  assert.ok(instance);

  const { application, transport, tracking, view, resourceAttributes } = instance.config;
  assert.equal(application.name, 'bk-log');
  assert.equal(resourceAttributes['service.version'], '1.0.0-test');
  // Stripped trailing /v1/rum/ before SDK appends /v1/rum
  assert.equal(transport.endpoint, 'https://rum.example.com/v1/rum');
  assert.equal(transport.headers.Authorization, 'Bearer test-rum-token');

  assert.equal(view.tracking, 'auto');
  assert.equal(view.loadingTime, true);
  assert.deepEqual(view.excludedActivityUrls, ['log_extract/tasks/polling/', '/notice/announcements']);
  assert.deepEqual(tracking.request.excludedUrls, ['log_extract/tasks/polling/']);
  assert.equal(tracking.longTask, true);
  assert.equal(tracking.blankScreen.rootSelector, '.log-search-container');
  assert.deepEqual(tracking.blankScreen.ignoreSelectors, ['.bklog-bootstrap-loading', '.skeleton-table']);

  const [allows] = tracking.request.allowedTracingUrls;
  assert.equal(allows('/api/v1/search/index_set/'), true);
  assert.equal(allows('https://log.example.com/api/v1/meta/'), true);
  assert.equal(allows('https://other.example.com/api/'), false);
  assert.equal(allows('https://log.example.com.invalid/'), false);
  assert.equal(allows('https://other.example/?next=https://log.example.com'), false);
  assert.equal(allows('https://[invalid'), false);
  assert.equal(allows(''), false);
});

test('getUrlTemplate normalizes hash/history routes and resolves attached VueRouter 3 routes', t => {
  const h = createHarness(t);
  const instance = h.exports.initOpenTelemetry();
  const { getViewUrlTemplate, getRequestUrlTemplate } = instance.config.hooks;

  // Before VueRouter is attached: hash and history share identical low-cardinality templates
  assert.equal(getViewUrlTemplate('/#/retrieve/12345?keyword=secret'), '/retrieve/:id');
  assert.equal(getViewUrlTemplate('/retrieve/12345?keyword=secret'), '/retrieve/:id');
  assert.equal(getViewUrlTemplate('/#!/share/secret-share-token?tab=1'), '/share/:linkId');
  assert.equal(getViewUrlTemplate('/share/secret-share-token'), '/share/:linkId');
  assert.equal(getViewUrlTemplate('/manage/edit/550e8400-e29b-41d4-a716-446655440000'), '/manage/edit/:id');
  assert.equal(getViewUrlTemplate('/items/abcdef0123456789abcdef/detail'), '/items/:id/detail');
  assert.equal(h.exports.getUrlTemplate(''), '');

  // Attach VueRouter 3 matching bklog route patterns
  const router = new VueRouter({
    mode: 'abstract',
    routes: [
      { path: '', redirect: () => ({ name: 'retrieve' }) },
      { path: '/retrieve/:indexId?', name: 'retrieve' },
      { path: '/share/:linkId?', name: 'share' },
      {
        path: '/manage',
        children: [
          {
            path: 'log-extract-task',
            children: [{ path: '', name: 'log-extract-task' }],
          },
          {
            path: 'log-collection/collection-item/edit/:collectorId',
            name: 'collection-edit',
          },
        ],
      },
      { path: '*', name: 'exception' },
    ],
  });

  h.exports.attachRumRouter(router);

  assert.equal(getViewUrlTemplate('https://log.example.com/'), '/retrieve/:indexId?');
  assert.equal(getViewUrlTemplate('/#/retrieve/12345?spaceUid=1'), '/retrieve/:indexId?');
  assert.equal(getViewUrlTemplate('/#!/share/secret-token?from=link'), '/share/:linkId?');
  assert.equal(getViewUrlTemplate('/#/manage/log-extract-task'), '/manage/log-extract-task');
  assert.equal(
    getViewUrlTemplate('/#/manage/log-collection/collection-item/edit/collector_abc'),
    '/manage/log-collection/collection-item/edit/:collectorId',
  );
  // Catch-all '*' falls back to generic normalization instead of literal '*'
  assert.equal(getViewUrlTemplate('/#/unknown/999'), '/unknown/:id');

  // Request URL template masks share tokens and leaves action endpoints & ordinary endpoints intact
  assert.equal(getRequestUrlTemplate('/api/v1/share/secret-token/info?foo=bar'), '/api/v1/share/:linkId/info');
  assert.equal(getRequestUrlTemplate('/api/v1/share/create_or_update_token/'), '/api/v1/share/create_or_update_token/');
  assert.equal(getRequestUrlTemplate('/api/v1/share/get_share_params/?token=x'), '/api/v1/share/get_share_params/');
  assert.equal(getRequestUrlTemplate('/api/v1/index_set/42/fields/'), '/api/v1/index_set/:id/fields/');
});

test('redactRumUrl and redactRumAttributes scrub credentials, queries, hashes, and share segments idempotently', t => {
  const h = createHarness(t);
  const instance = h.exports.initOpenTelemetry();
  const { redactUrl, redactAttributes } = instance.config.hooks;

  assert.equal(
    redactUrl('https://user:pass@log.example.com/app/retrieve?token=secret&bk_ticket=t1#/share/tok?access_token=a1'),
    'https://log.example.com/app/retrieve',
  );
  assert.equal(
    redactUrl('https://log.example.com/share/secret-link-token/123?token=abc#frag'),
    'https://log.example.com/share/***/:id',
  );
  assert.equal(
    redactUrl('https://log.example.com/api/v1/share/get_share_params/?token=abc'),
    'https://log.example.com/api/v1/share/get_share_params/',
  );
  assert.equal(redactUrl(''), '');
  assert.equal(redactUrl('https://[invalid'), '');
  assert.equal(redactUrl('data:text/plain,synthetic'), '');

  const rawAttrs = {
    'error.message': 'Failed GET https://log.example.com/api?token=secret123&bk_ticket=tk456',
    'exception.stacktrace': 'Error at https://log.example.com/cb?access_token=at789#top',
    'error.component_stack': '<Child> <- <Root>',
    'long_task.script.invoker': 'https://log.example.com/app.js?token=abc',
    'biz.count': 3,
  };
  const redactedOnce = redactAttributes(rawAttrs);
  assert.equal(redactedOnce['error.message'], 'Failed GET https://log.example.com/api?token=***&bk_ticket=***');
  assert.equal(redactedOnce['exception.stacktrace'], 'Error at https://log.example.com/cb?access_token=***#top');
  assert.equal(redactedOnce['long_task.script.invoker'], 'https://log.example.com/app.js?token=***');
  assert.equal(redactedOnce['biz.count'], 3);
  assert.deepEqual(redactAttributes(redactedOnce), redactedOnce);
});

test('Vue errorHandler plugin captures component errors with componentStack and restores original handler', async t => {
  const forwarded = [];
  const originalHandler = (...args) => forwarded.push(args);
  const h = createHarness(t, { errorHandler: originalHandler });
  const instance = h.exports.initOpenTelemetry();
  assert.ok(instance);
  h.startPlugins();

  const parent = new Vue({ name: 'RetrievePage' });
  const child = new Vue({ name: 'ResultTable', parent });
  const err = new Error('render boom');

  Vue.config.errorHandler(err, child, 'render');

  assert.equal(h.calls.reportError.length, 1);
  assert.equal(h.calls.reportError[0].error, err);
  assert.deepEqual(h.calls.reportError[0].context, {
    attributes: {
      'error.framework': 'vue',
      'vue.info': 'render',
    },
    componentStack: '<ResultTable> <- <RetrievePage>',
  });
  assert.deepEqual(forwarded, [[err, child, 'render']]);

  await h.exports.shutdownOpenTelemetry();
  assert.equal(Vue.config.errorHandler, originalHandler);
});

test('Vue errorHandler plugin skips reporting when view is inactive and does not overwrite newer handlers on shutdown', async t => {
  const h = createHarness(t, { viewActive: false });
  h.exports.initOpenTelemetry();
  h.startPlugins();

  const err = new Error('early error');
  Vue.config.errorHandler(err, null, 'created');
  assert.equal(h.calls.reportError.length, 0);
  assert.deepEqual(h.calls.consoleError, [[err]]);

  const newerHandler = () => {};
  Vue.config.errorHandler = newerHandler;
  await h.exports.shutdownOpenTelemetry();
  assert.equal(Vue.config.errorHandler, newerHandler);
});

test('real BkRumWeb constructs and shuts down without a DOM when autoStart is disabled', async () => {
  const realInstance = new BkRumWeb({
    application: { name: 'bk-log', environment: 'test', version: '1.0.0-test' },
    autoStart: false,
    enabled: false,
    transport: { endpoint: 'https://rum.example.com', token: 'test-token' },
  });
  assert.equal(realInstance.config.transport.endpoint, 'https://rum.example.com/v1/rum');
  realInstance.setUser({ id: 'test-user' });
  await realInstance.shutdown();
});
