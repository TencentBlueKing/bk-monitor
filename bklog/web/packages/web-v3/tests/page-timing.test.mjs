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
import { test } from 'node:test';
import { createMemoryHistory, createRouter } from 'vue-router';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { createPageTiming } = loadTypeScript(new URL('../src/platform/observability/page-timing.ts', import.meta.url));

function setup(t, storage = new Map()) {
  let now = 10;
  let writes = 0;
  const entries = new Map();
  const host = Object.assign(new EventTarget(), {
    location: { hash: '#/retrieve/synthetic' },
    performance: { now: () => now },
    sessionStorage: {
      getItem: key => storage.get(key),
      setItem(key, value) {
        writes++;
        storage.set(key, value);
      },
      removeItem: key => storage.delete(key),
    },
    setTimeout,
    clearTimeout,
    PerformanceObserver: class {
      static supportedEntryTypes = ['resource', 'paint', 'longtask', 'mark'];
      constructor(callback) {
        this.callback = callback;
        this.queue = [];
      }
      observe({ type, buffered }) {
        assert.equal(buffered, true);
        entries.set(type, this);
      }
      takeRecords() { return this.queue.splice(0); }
      disconnect() { this.queue = []; }
    },
  });
  const timing = createPageTiming(host);
  t.after(() => timing.dispose());
  return {
    host, timing, storage,
    writes: () => writes,
    advance: ms => { now += ms; },
    emit(type, entry, defer = false) {
      const observer = entries.get(type);
      observer.queue.push({ entryType: type, startTime: now, duration: 0, ...entry });
      if (!defer) observer.callback({ getEntries: () => observer.takeRecords() });
    },
  };
}

test('normal samples stay bounded and do not touch storage or schedule background work', t => {
  const f = setup(t);
  f.host.setTimeout = () => assert.fail('unexpected timer');
  let reads = 0;
  f.host.sessionStorage.getItem = () => { reads++; };
  for (let i = 1; i <= 250; i++) f.emit('resource', { initiatorType: 'fetch', startTime: i, duration: 30 });
  f.emit('longtask', { duration: 500 });
  f.host.dispatchEvent(new Event('pagehide'));
  assert.equal(reads, 0);
  const { recent, requests } = f.timing.api.snapshot();
  assert.equal(requests, 250);
  assert.equal(recent.length, 200);
  assert.equal(recent[0].start, 52);
  assert.equal(recent.at(-1).phase, 'longtask');
  assert.equal(f.writes(), 0);
});

test('slow navigation and buffered resource timings coalesce, survive refresh and never retain URLs', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const f = setup(t);
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/manage/:item', component: {} }],
  });
  f.timing.bindRouter(router);
  router.beforeEach(() => { f.advance(2100); });
  await router.push('/manage/synthetic?test=synthetic');
  f.emit('mark', { name: 'bklog:manage-shell', startTime: 3200 });
  f.emit('paint', { name: 'first-contentful-paint', startTime: 3250 });
  f.emit('resource', { initiatorType: 'script', duration: 120, name: 'synthetic' });
  f.emit('resource', { initiatorType: 'xmlhttprequest', duration: 5100, requestStart: 2200, responseStart: 7100, name: 'synthetic' });
  f.emit('mark', { name: 'bklog:manage-content-start', startTime: 100 });
  f.emit('mark', { name: 'bklog:manage-content-end', startTime: 2600, detail: 100 });
  assert.equal(f.writes(), 0);
  t.mock.timers.tick(500);
  assert.equal(f.writes(), 1);
  assert.doesNotMatch([...f.storage.values()].join(), /synthetic/);
  const reloaded = setup(t, f.storage);
  const [event] = reloaded.timing.api.snapshot().incidents;
  assert.equal(event.trigger.phase, 'api');
  assert.equal(event.trigger.responseStart, 7100);
  assert.equal(event.recent.find(item => item.phase === 'route').duration, 2100);
  assert.equal(event.recent.find(item => item.phase === 'route').area, 'manage');
  assert.deepEqual(event.recent.map(item => item.phase), [
    'entry', 'route', 'manage-shell', 'fcp', 'asset', 'api', 'manage-content',
  ]);
  reloaded.timing.api.clear();
  assert.equal(f.storage.size, 0);
});

test('parallel imports finish out of order; a refresh while still loading captures the unfinished span', t => {
  const f = setup(t);
  f.emit('mark', { name: 'bklog:manage-content-start' });
  f.advance(90);
  f.emit('mark', { name: 'bklog:manage-content-start' });
  f.advance(20);
  f.emit('mark', { name: 'bklog:manage-content-end', detail: 100 });
  f.advance(3000);
  f.host.dispatchEvent(new Event('pagehide'));
  const [incident] = setup(t, f.storage).timing.api.snapshot().incidents;
  assert.equal(incident.trigger.unfinished, true);
  assert.equal(incident.trigger.duration, 3110);
  assert.equal(incident.recent.at(-2).duration, 20);
});

test('pagehide drains pending entries, retains only five incidents and expires them after 24 hours', t => {
  t.mock.timers.enable({ apis: ['Date'], now: 100 });
  const f = setup(t);
  for (let i = 1; i <= 7; i++) {
    f.emit('longtask', { duration: 500 + i }, true);
    f.host.dispatchEvent(new Event('pagehide'));
  }
  assert.deepEqual(f.timing.api.snapshot().incidents.map(item => item.trigger.duration), [503, 504, 505, 506, 507]);
  t.mock.timers.tick(86400000);
  assert.deepEqual(setup(t, f.storage).timing.api.snapshot().incidents, []);
});

test('blocked session storage cannot interrupt bootstrap and pending anomalies can be cleared', t => {
  const f = setup(t);
  Object.defineProperty(f.host, 'sessionStorage', { get() { throw Error('unavailable'); } });
  const finish = f.timing.start('preload');
  f.advance(3100);
  finish();
  f.host.dispatchEvent(new Event('pagehide'));
  assert.equal(f.timing.api.snapshot().incidents[0].trigger.phase, 'preload');
  f.emit('longtask', { duration: 1200 });
  f.timing.api.clear();
  f.host.dispatchEvent(new Event('pagehide'));
  assert.deepEqual(f.timing.api.snapshot().incidents, []);
});

test('disabled deep monitor keeps route context but skips tab writes and full snapshots', async () => {
  const { performanceMonitorService: monitor } = loadTypeScript(
    new URL('../src/platform/persistence/services/performance-monitor.service.ts', import.meta.url),
    { '../core/db': {}, '../repositories/performance-record.repository.ts': {}, './worker-manager.service.ts': {} },
  );
  const router = createRouter({ history: createMemoryHistory(), routes: [{ name: 'page', path: '/page', component: {} }] });
  const calls = [];
  for (const method of ['updateActiveTab', 'record', 'collectSample']) monitor[method] = () => calls.push(method);
  monitor.bindRouter(router);
  await router.push('/page');
  assert.equal(monitor.context.routeName, 'page');
  assert.deepEqual(calls, []);
  monitor.enabled = true;
  await router.replace('/page?x=1');
  assert.deepEqual(calls, ['updateActiveTab', 'record', 'collectSample']);
});
