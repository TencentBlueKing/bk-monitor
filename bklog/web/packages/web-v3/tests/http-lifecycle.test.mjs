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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { setImmediate } from 'node:timers/promises';
import axios from 'axios';
import { createMemoryHistory, createRouter } from 'vue-router';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { default: CachedPromise } = loadTypeScript(new URL('../src/platform/http/cached-promise.ts', import.meta.url));
const { default: RequestQueue } = loadTypeScript(new URL('../src/platform/http/request-queue.ts', import.meta.url));

test('request cache retains promise identity and the source selective/all deletion results', async () => {
  const cache = new CachedPromise();
  const first = Promise.resolve({ value: 1 });
  const second = Promise.resolve({ value: 2 });
  cache.set('a', first);
  cache.set('b', second);
  assert.equal(cache.get('a'), first);
  assert.deepEqual(cache.get(), [first, second]);
  assert.equal(cache.get('missing'), undefined);
  const selection = ['a', 'missing'];
  assert.equal(await cache.delete(selection), selection);
  assert.equal(cache.get('a'), undefined);
  assert.deepEqual(cache.get(), [second]);
  assert.deepEqual(await cache.delete(), ['b']);
  assert.deepEqual(cache.get(), []);
});

test('queue preserves duplicate entries, filter removal and selective route cancellation', async () => {
  const queue = new RequestQueue();
  const first = { requestId: 'a', cancelWhenRouteChange: true };
  const duplicate = { requestId: 'a', cancelWhenRouteChange: false };
  const other = { requestId: 'b', cancelWhenRouteChange: true };
  queue.set(first);
  queue.set(duplicate);
  queue.set(other);
  assert.deepEqual(queue.get('a'), [first, duplicate]);
  assert.deepEqual(queue.get('missing'), []);
  assert.equal(await queue.cancel('a'), 'a');
  assert.deepEqual(queue.get(), [other]);
  assert.deepEqual(await queue.cancel(), ['b']);
  assert.deepEqual(queue.get(), []);
  queue.set(first);
  queue.set(duplicate);
  queue.delete('a');
  assert.deepEqual(queue.get(), []);
});

// Exercise the actual service resolver and Axios interceptors without a network request.
function createClient(t, getLocale = () => 'en') {
  const previous = globalThis.window;
  globalThis.window = { location: { hash: '' } };
  const store = {};
  const errors = [];
  const { bus } = loadTypeScript(new URL('../src/shared/lib/bus.ts', import.meta.url));
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
    assert.deepEqual(errors, []);
  });
  const { default: http, axiosInstance } = loadTypeScript(new URL('../src/platform/http/index.js', import.meta.url), {
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/shared/lib/message': { messageWarn: message => errors.push(message) },
    '@/shared/lib/bus': { bus },
    '@/shared/lib/collector-api-error': { showCaughtApiError: message => errors.push(message) },
    '@/shared/lib/util': { readBlobRespToJson: async blob => JSON.parse(await blob.text()) },
    '@/platform/i18n/i18n': { getLocale, t: key => key },
    '@/platform/http/service-registry.ts': {
      a: { read: { url: '/a', method: 'GET' }, write: { url: '/b', method: 'post' } },
    },
    '@/platform/services/runtime/service-client': { installServiceTransport() {} },
    '@/features/authorization/denied/tenant-mismatch': {},
    '@blueking/login-modal': {},
    '../../shared/lib/util': { random: () => 'a' },
    './_httpRequest': loadTypeScript(new URL('../src/platform/http/_httpRequest.js', import.meta.url)),
    './cached-promise': CachedPromise,
    './request-queue': RequestQueue,
  });
  const calls = [];
  axiosInstance.defaults.adapter = config =>
    new Promise((resolve, reject) => {
      config.signal.addEventListener('abort', () => reject(new axios.CanceledError()), { once: true });
      config.cancelToken?.subscribe(reject);
      calls.push({
        config,
        finish: (data = { code: 0 }) => resolve({ config, status: 200, data }),
        fail: (status, data) => reject({ config, response: { status, data } }),
      });
    });
  return { http, calls, store, axiosInstance, bus, errors };
}

test('IAM lookup failures stop at one error, and existing permission event listeners own the interaction', async t => {
  const { axiosInstance, calls, store, bus, errors } = createClient(t);
  store.updateState = t.mock.fn();
  for (const name of ['get_apply_data', 'check_allowed']) {
    const request = axiosInstance.post(`/iam/meta/${name}/`, {}, { signal: new AbortController().signal });
    await setImmediate();
    calls.at(-1).finish({ code: '9900403', result: false });
    await assert.rejects(request, /permission_lookup_failed/);
    assert.deepEqual(errors.splice(0), ['permission_lookup_failed']);
  }
  const handler = t.mock.fn();
  bus.$once('show-apply-perm', handler);
  const request = axiosInstance.get('/read', { signal: new AbortController().signal });
  await setImmediate();
  calls.at(-1).finish({ code: 4003, data: { action: 'read' } });
  await assert.rejects(request, error => error.code === 4003);
  assert.deepEqual(handler.mock.calls[0].arguments, [{ action: 'read' }]);
  assert.equal(store.updateState.mock.callCount(), 0);
  assert.equal(calls.length, 3);
});

test('legacy permission events bypass the ordinary toast switch, but respect ownership and opt-out', async t => {
  const { http, calls, store, bus } = createClient(t);
  store.updateState = t.mock.fn();
  for (const [code, event] of [[4003, 'show-apply-perm'], [4005, 'show-apply-perm-modal']]) {
    const listener = t.mock.fn();
    bus.$on(event, listener);
    const body = { code, result: false, data: { action: 'read' } };
    for (const options of [{ catchIsShowMessage: false }, { permissionMode: 'silent' }, { permissionMode: 'local' }, { globalError: false }]) {
      const request = http.request('a/read', {}, options);
      await setImmediate();
      calls.at(-1).finish(body);
      if (options.globalError === false) assert.deepEqual(await request, body);
      else await assert.rejects(request, err => err.code === code);
    }
    assert.deepEqual(listener.mock.calls.map(call => call.arguments), [[body.data]]);
  }
  assert.equal(store.updateState.mock.callCount(), 0);
});

test('legacy IAM rejection still presents structured applications independently of ordinary error handling', async t => {
  const { http, calls, store } = createClient(t);
  const dialogs = [];
  store.updateState = state => dialogs.push(state.authDialogData);
  const permission = { actions: [{ name: 'read' }] };
  const body = { code: '9900403', result: false, data: { apply_url: '/apply' }, permission };
  for (const options of [{ globalError: false }, { catchIsShowMessage: false }, { permissionMode: 'local' }, { permissionMode: 'silent' }]) {
    const request = http.request('a/read', {}, options);
    await setImmediate();
    calls.at(-1).finish(body);
    await assert.rejects(request, err => err.code === body.code && err.data.apply_url === '/apply');
  }
  assert.deepEqual(dialogs.map(item => [item.apply_url, item.apply_data]), [['/apply', permission], ['/apply', permission]]);
});

test('business, HTTP and file permission errors have one owner and do not reissue the request', async t => {
  const { http, calls, store, axiosInstance, errors } = createClient(t);
  const dialogs = [];
  store.updateState = payload => dialogs.push(payload.authDialogData);
  const body = { code: 9900403, result: false, permission: { actions: [{ name: 'read' }] }, data: { apply_url: '/apply' } };
  for (const [config, count] of [[{}, 1], [{ permissionMode: 'local' }, 1], [{ catchIsShowMessage: false }, 1], [{ permissionMode: 'silent' }, 1]]) {
    const request = http.request('a/read', {}, config);
    await setImmediate();
    calls.at(-1).finish(body);
    await assert.rejects(request, err => err.permissionFailure.subject === 'current' && err.code === body.code);
    assert.equal(dialogs.length, count);
  }
  assert.equal(dialogs[0].apply_url, '/apply');
  const file = axiosInstance.get('/file', { responseType: 'blob', permissionMode: 'global', signal: new AbortController().signal });
  await setImmediate();
  calls.at(-1).finish(new Blob([JSON.stringify(body)], { type: 'application/json' }));
  await assert.rejects(file, err => err.permissionFailure.code === '9900403');
  const download = http.request('a/read');
  await setImmediate();
  calls.at(-1).fail(403, new Blob(['not JSON']));
  await assert.rejects(download, err => err.status === 403 && err.permissionFailure.kind === 'restricted');
  assert.deepEqual(errors.splice(0), ['permission_access_restricted']);
  assert.equal(dialogs.length, 2);
  assert.equal(calls.length, 6);
});

test('an HTTP 403 with a diagnostic keeps its original message and never opens IAM', async t => {
  const { http, calls, store, errors } = createClient(t);
  store.updateState = t.mock.fn();
  const body = { message: 'invalid request', code: 'OTHER' };
  for (const config of [{}, { permissionMode: 'silent' }, { catchIsShowMessage: false }, { globalError: false }]) {
    const request = http.request('a/read', {}, config);
    await setImmediate();
    calls.at(-1).fail(403, config.permissionMode ? new Blob([JSON.stringify(body)]) : body);
    await assert.rejects(request, err =>
      err.message === body.message && err.status === 403 && !err.permissionFailure && err.response.data.code === body.code);
    assert.deepEqual(errors.splice(0), Object.keys(config).length ? [] : [body.message]);
  }
  assert.equal(store.updateState.mock.callCount(), 0);
});

test('permission rejection preserves diagnostics separately from display and ignores stale resources', async t => {
  const { http, calls, store } = createClient(t);
  const dialogs = [];
  store.updateState = ({ authDialogData }) => dialogs.push(authDialogData);
  const body = { code: '9900403', message: 'server detail', data: { reason: 'test' } };
  window.location.hash = '#/retrieve/A?start_time=1&end_time=2';
  const request = http.request('a/read');
  await setImmediate();
  window.location.hash = '#/retrieve/A?start_time=3&end_time=4&addition=x&keyword=y';
  calls[0].finish(body);
  await assert.rejects(request, err => {
    assert.equal(err.message, 'permission_unknown_subject');
    assert.equal(err.cause?.message, body.message);
    assert.equal(err.code, body.code);
    assert.deepEqual(err.data, body.data);
    assert.equal(JSON.stringify(err).includes(body.message), false);
    return true;
  });
  assert.equal(dialogs.length, 1);
  assert.equal(JSON.stringify(dialogs).includes(body.message), false);
  const stale = http.request('a/read');
  await setImmediate();
  window.location.hash = '#/retrieve/B';
  calls[1].fail(403, body);
  await assert.rejects(stale, err => err.permissionFailure.code === body.code && err.response.data.message === body.message);
  assert.equal(dialogs.length, 1);
});

test('business error fallback cannot reclassify a response after dropping its result flag', async t => {
  const { http, calls, store, errors } = createClient(t);
  store.updateState = t.mock.fn();
  const request = http.request('a/read');
  await setImmediate();
  calls[0].finish({ code: 4003, result: true, message: 'ordinary error' });
  await assert.rejects(request, error => !error.permissionFailure);
  assert.deepEqual(errors.splice(0), ['ordinary error']);
  assert.equal(store.updateState.mock.callCount(), 0);
});

test('a late rejection cannot open a dialog in a different space and opt-out stays resolved', async t => {
  const { http, calls, store } = createClient(t);
  store.updateState = t.mock.fn();
  const request = http.request('a/read');
  await setImmediate();
  store.spaceUid = 'other';
  calls[0].finish({ code: '9900403', result: false, data: null });
  await assert.rejects(request, err => err.permissionFailure.subject === 'unknown');
  const raw = http.request('a/read', {}, { globalError: false });
  await setImmediate();
  calls[1].finish({ code: 9900403, result: false });
  assert.equal((await raw).code, 9900403);
  assert.equal(store.updateState.mock.callCount(), 0);
});

test('internal requests respect explicit language and use the locale captured for cache matching', async t => {
  let locale = 'en';
  const { http, calls } = createClient(t, () => locale);
  const header = 'X-Bk-Language-Code';
  const cached = http.request('a/read', {}, { fromCache: true });
  locale = 'zh-cn';
  const current = http.request('a/read', {}, { fromCache: true });
  const ordinary = http.request('a/read');
  const explicit = http.request('a/read', {}, { headers: { [header]: 'en' } });
  const external = http.request('a/read', { ext: { url: 'https://example.test/read' } });
  await setImmediate();
  assert.deepEqual(calls.map(({ config }) => config.headers.get(header)), ['en', 'zh-cn', 'zh-cn', 'en', undefined]);
  for (const call of calls) call.finish();
  await Promise.all([cached, current, ordinary, explicit, external]);
});

function createTestRouter(http) {
  window.parent = { postMessage() {} };
  const { default: makeRouter } = loadTypeScript(new URL('../src/app/router/index.js', import.meta.url), {
    'vue-router': { createRouter, createWebHashHistory: createMemoryHistory },
    '@/app/state/domains/application-store': {},
    '@/app/state/modules/report-log': { reportRouteLog() {} },
    '@/app/router/helper': {},
    '@/app/shell/not-found': {},
    '@/features/authorization/denied/index': {},
    '@/platform/http/index': http,
    '@/platform/observability/page-timing': {},
    '@/platform/routing/source-router': {},
    '@/shared/lib/worker-message': loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url)),
    './dashboard': () => [],
    './monitor': () => [],
    './manage': () => [],
    './retrieve': () => [
      { path: '/a', name: 'a', component: {} },
      { path: '/retrieve/:indexId?', name: 'retrieve', component: {} },
    ],
  });
  return makeRouter();
}

test('index switches preserve the new read, but leaving retrieval still aborts pending reads', async t => {
  const { http, calls } = createClient(t);
  const router = createTestRouter(http);
  await router.push('/retrieve/A');
  const fields = http.request('a/read', {}, { cancelWhenRouteChange: true });
  await router.replace({ params: { indexId: 'B' } });
  assert.equal(router.currentRoute.value.path, '/retrieve/B');
  assert.equal(calls[0].config.signal.aborted, false);
  calls[0].finish();
  await fields;

  await router.replace('/retrieve');
  const single = http.request('a/read', {}, { cancelWhenRouteChange: true });
  await router.replace({ params: { indexId: 'C' } });
  assert.equal(router.currentRoute.value.path, '/retrieve/C');
  assert.equal(calls[1].config.signal.aborted, false);
  await router.push('/a');
  assert.equal(calls[1].config.signal.aborted, true);
  await assert.rejects(single, axios.isCancel);
  assert.equal(http.queue.get().length, 0);
});

test('committing a navigation cancels departing reads but preserves target prefetch until its own departure', async t => {
  const { http, calls } = createClient(t);
  const router = createTestRouter(http);
  await router.push('/a');
  const read = () => http.request('a/read', {}, { cancelWhenRouteChange: true });
  const departing = read();
  let incoming;
  const remove = router.beforeResolve(() => { incoming = read(); });
  await router.push('/retrieve/B');
  remove();
  await assert.rejects(departing, axios.isCancel);
  assert.equal(calls[1].config.signal.aborted, false);
  await router.push('/a');
  await assert.rejects(incoming, axios.isCancel);
});

test('cache matches operation, parameters and space even when a caller supplies the same ID', async t => {
  const { http, calls, store } = createClient(t);
  const read = (id, config = {}) => http.request('a/read', { params: { id } }, { fromCache: true, ...config });
  for (const config of [{}, { requestId: 'shared' }]) {
    store.spaceUid = 'first';
    const a = read('a', config);
    assert.equal(read('a', config), a);
    const b = read('b', config);
    assert.notEqual(b, a);
    store.spaceUid = 'second';
    const next = read('b', config);
    assert.notEqual(next, b);
    await setImmediate();
    assert.deepEqual(calls.slice(-3).map(call => call.config.headers['X-Bk-Space-Uid']), ['first', 'first', 'second']);
    const source = new AbortController();
    const privateRead = read('b', { ...config, signal: source.signal });
    assert.notEqual(privateRead, next);
    source.abort();
    await assert.rejects(privateRead, axios.isCancel);
    await setImmediate();
    calls.forEach(call => call.finish());
    await Promise.all([a, b, next]);
    assert.equal(read('b', config), next);
    await http.cancelCache(config.requestId ?? 'request_a/read');
    assert.equal(http.cache.get().length, 0);
  }
});

test('same operation runs concurrently; finishing one leaves the other abortable on route change', async t => {
  const { http, calls } = createClient(t);
  const router = createTestRouter(http);
  const first = http.request('a/read', {}, { cancelWhenRouteChange: true });
  const second = http.request('a/read', {}, { cancelWhenRouteChange: true });
  await router.push('/a');
  await router.replace('/a?q=1');
  const removeGuard = router.beforeResolve(() => false);
  await router.push('/un-authorized');
  removeGuard();
  assert.equal(calls[1].config.signal.aborted, false);
  assert.equal(calls.length, 2);
  assert.equal(http.queue.get().length, 2);
  calls[0].finish();
  await first;
  assert.equal(http.queue.get().length, 1);
  await router.push('/un-authorized');
  assert.equal(calls[1].config.signal.aborted, true);
  await assert.rejects(second, axios.isCancel);
  assert.deepEqual(http.queue.get(), []);
});

test('route change selects individual reads, preserving same-ID writes, shared cache and opt-outs', async t => {
  const { http, calls } = createClient(t);
  const config = { requestId: 'a', cancelWhenRouteChange: true };
  const read = http.request('a/read', {}, config);
  const kept = http.request('a/read', {}, { ...config, cancelWhenRouteChange: false });
  const write = http.request('a/write', {}, config);
  const override = http.request('a/read', { ext: { method: 'put' } }, config);
  const shared = http.request('a/read', {}, { ...config, fromCache: true });
  const appRead = http.request('a/read', {}, { requestId: 'a' });
  assert.equal(http.request('a/read', {}, { ...config, fromCache: true }), shared);
  await setImmediate();
  assert.equal(http.queue.cancelOnRouteChange(), 1);
  await assert.rejects(read, axios.isCancel);
  assert.deepEqual(calls.map(call => call.config.signal.aborted), [true, false, false, false, false, false]);
  calls.slice(1).forEach(call => call.finish());
  await Promise.all([kept, write, override, shared, appRead]);
  assert.equal(http.cache.get('a'), shared);
  assert.deepEqual(http.queue.get(), []);
});

test('disposing one context hook only cancels its own request', async t => {
  const { http, calls } = createClient(t);
  const { useContextRelatedLog } = loadTypeScript(
    new URL('../src/features/retrieval/workspace/search-result/original-log/standalone-tab/hooks/use-context-related-log.ts', import.meta.url),
    {
      vue: { ref: value => ({ value }), onBeforeUnmount() {} },
      '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
      '@/platform/services': { ServicesInstance: { retrieve: {} } },
      '@/platform/http/index': http,
      './resolve-related-log-target-row': {},
      './use-common-related-log': {
        flattenLogParams: row => row,
        useCommonRelatedLog: () => ({
          scrollerRef: {},
          disposeCommon() {},
          request: (_, data, requestId) => http.request('a/read', {}, { requestId }),
        }),
      },
    },
  );
  const options = { indexSetId: { value: 1 }, targetRow: { value: { dtEventTimeStamp: 1 } } };
  const first = useContextRelatedLog(options);
  const second = useContextRelatedLog(options);
  const pending = [first.requestContentLog(), second.requestContentLog()];
  await setImmediate();
  first.dispose();
  assert.deepEqual(calls.map(call => call.config.signal.aborted), [true, false]);
  calls[1].finish();
  await Promise.all(pending);
  second.dispose();
});

test('explicit replacement also supports POST queries; late cancellation leaves the replacement queued', async t => {
  const { http, calls } = createClient(t);
  const config = { requestId: 'a', cancelPrevious: true, cancelWhenRouteChange: false };
  const old = http.request('a/write', {}, config);
  await setImmediate();
  const current = http.request('a/write', {}, config);
  await assert.rejects(old, axios.isCancel);
  assert.equal(http.queue.get('a').length, 1);
  assert.equal(calls[1].config.signal.aborted, false);
  await http.cancel('a');
  await assert.rejects(current, axios.isCancel);
  assert.equal(calls[1].config.signal.aborted, true);
});

test('caller cancellation and route abort are independent, and a failed cache owner cannot evict its successor', async t => {
  const { http, calls } = createClient(t);
  const source = axios.CancelToken.source();
  const config = { requestId: 'a', fromCache: true };
  const old = http.request('a/read', {}, { ...config, cancelToken: source.token });
  const current = http.request('a/read', {}, { ...config, clearCache: true });
  const other = axios.CancelToken.source();
  const read = http.request('a/read', {}, { cancelToken: other.token, cancelWhenRouteChange: true });
  await setImmediate();
  source.cancel();
  await assert.rejects(old, axios.isCancel);
  assert.equal(http.cache.get('a'), current);
  http.queue.cancelOnRouteChange();
  await assert.rejects(read, axios.isCancel);
  assert.equal(other.token.reason, undefined);
  calls[1].finish();
  await current;
  assert.deepEqual(http.queue.get(), []);
});

test('cancelling before dispatch cleans up even if the caller ignores the request promise', async t => {
  const { http, calls } = createClient(t);
  void http.request('a/read', {}, { cancelWhenRouteChange: true });
  http.queue.cancelOnRouteChange();
  await setImmediate();
  assert.deepEqual(calls, []);
  assert.deepEqual(http.queue.get(), []);
});

test('a synchronous abort listener can start a fresh cached request with the same ID', async t => {
  const { http, calls } = createClient(t);
  const config = { requestId: 'a', fromCache: true };
  const old = http.request('a/read', {}, config);
  await setImmediate();
  let current;
  calls[0].config.signal.addEventListener('abort', () => {
    current = http.request('a/read', {}, config);
  });
  await http.cancel('a');
  await assert.rejects(old, axios.isCancel);
  assert.equal(http.cache.get('a'), current);
  assert.equal(http.queue.get('a').length, 1);
  calls[1].finish();
  await current;
});
