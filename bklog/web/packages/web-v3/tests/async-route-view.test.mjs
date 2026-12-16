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
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import * as Vue from 'vue';
import { createSSRApp, h, ref } from 'vue';
import { createMemoryHistory, createRouter, isNavigationFailure, NavigationFailureType } from 'vue-router';
import { renderToString } from '@vue/server-renderer';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const require = createRequire(import.meta.url);
const source = readFileSync(new URL('../src/app/router/async-view.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
const api = {};
new Function('require', 'exports', outputText)(require, api);

test('management timing surrounds the actual loader, including rejection and missing User Timing', async () => {
  const marks = [];
  const instrumented = {};
  const timing = { mark: name => marks.push(name) };
  new Function('require', 'exports', 'globalThis', outputText)(require, instrumented, { performance: timing });
  const deferred = Promise.withResolvers();
  const load = instrumented.timedManageLoader('layout', () => {
    marks.push('loading');
    return deferred.promise;
  });
  assert.deepEqual(marks, []);
  const pending = load();
  assert.deepEqual(marks, ['bklog:manage-layout-start', 'loading']);
  deferred.resolve('layout');
  assert.equal(await pending, 'layout');
  assert.equal(marks.at(-1), 'bklog:manage-layout-end');
  const failure = new Error('synthetic failure');
  await assert.rejects(instrumented.timedManageLoader('content', async () => { throw failure; })(), failure);
  assert.deepEqual(marks.slice(-2), ['bklog:manage-content-start', 'bklog:manage-content-end']);
  delete timing.mark;
  assert.equal(await load(), 'layout');
});

test('management route fallbacks are immediate; direct routes retain router guards and caching', async () => {
  const skeletons = loadTypeScript(new URL('../src/shared/ui/loading/route-view-skeleton.tsx', import.meta.url),
    { vue: Vue }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' });
  const views = loadTypeScript(new URL('../src/app/router/async-view.ts', import.meta.url), {
    vue: { ...Vue, defineAsyncComponent: options => options },
  });
  let entered = 0;
  const routes = loadTypeScript(new URL('../src/app/router/manage.ts', import.meta.url), {
    './async-view': views,
    './use-manage-version': { useManageVersion: () => ref(true) },
    '@/shared/composables/use-locale': { t: key => key },
    '@/shared/ui/loading/route-view-skeleton': skeletons,
    '@/features/index-sets/components/index-set/list/index.vue': { beforeRouteEnter() { entered++; } },
  }).default();
  const router = createRouter({ history: createMemoryHistory(), routes });
  const byName = name => router.getRoutes().find(route => route.name === name).components.default;
  for (const [name, id] of [
    ['manage', 'manage-layout-skeleton'], ['collection-item-list', 'manage-content-skeleton'],
    ['collectAdd', 'collection-create-route-skeleton'],
  ]) {
    const options = byName(name).setup()().type;
    assert.equal(options.delay, 0);
    const html = await renderToString(createSSRApp(options.loadingComponent));
    assert.ok(html.includes(`data-testid="${id}"`));
    assert.match(html, /role="status"/);
    assert.match(await renderToString(createSSRApp(options.errorComponent)), /role="alert"/);
  }
  assert.equal(typeof byName('log-index-set-list'), 'function');
  await router.push({ name: 'log-index-set-list' });
  assert.equal(entered, 1);
  assert.equal(typeof byName('log-index-set-list'), 'object');
});

test('management keeps the latest native navigation pending and clears it on failure, cancellation or success', async () => {
  const source = readFileSync(new URL('../src/features/management/manage/index.vue', import.meta.url), 'utf8');
  const setup = source.match(/\n  setup\(\) \{([\s\S]*?)\n  \},\n  data\(\)/)[1];
  const slow = Promise.withResolvers(), failed = Promise.withResolvers(), next = Promise.withResolvers();
  const started = Promise.withResolvers(), switched = Promise.withResolvers(), retried = Promise.withResolvers();
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/manage', component: {}, children: [
      { path: 'home', component: {} },
      { path: 'slow', component: () => { started.resolve(); return slow.promise; } },
      { path: 'fail', component: () => { switched.resolve(); return failed.promise; } },
      { path: 'next', component: () => { retried.resolve(); return next.promise; } },
    ] },
  ] });
  await router.push('/manage/home');
  const parent = router.currentRoute.value.matched[0];
  const scope = Vue.effectScope();
  const { pendingView } = scope.run(() => new Function(
    'useRouter', 'shallowRef', 'onBeforeRouteUpdate', 'onScopeDispose', 'isNavigationFailure', 'NavigationFailureType', setup,
  )(() => router, Vue.shallowRef, guard => parent.updateGuards.add(guard), Vue.onScopeDispose,
    isNavigationFailure, NavigationFailureType));
  const first = router.push('/manage/slow');
  await started.promise;
  assert.ok(pendingView.value);
  const second = router.push('/manage/fail');
  await switched.promise;
  slow.resolve({});
  await first;
  assert.ok(pendingView.value);
  failed.reject(new Error('synthetic'));
  await assert.rejects(second, /synthetic/);
  assert.equal(pendingView.value, null);
  const third = router.push('/manage/next');
  await retried.promise;
  assert.ok(pendingView.value);
  await router.push('/manage/home');
  assert.equal(pendingView.value, null);
  next.resolve({});
  await third;
  await router.push('/manage/slow');
  assert.equal(pendingView.value, null);
  scope.stop();
});

for (const enabled of [false, true]) {
  test(`version hook resolves only selected async loader: ${enabled}`, async () => {
    const called = [];
    const view = api.createVersionedAsyncView(() => ref(enabled),
      async () => { called.push('current'); return { render: () => h('main', 'current') }; },
      async () => { called.push('previous'); return { render: () => h('main', 'previous') }; });
    const expected = enabled ? 'current' : 'previous';
    assert.equal(await renderToString(createSSRApp(view)), `<main>${expected}</main>`);
    assert.deepEqual(called, [expected]);
  });
  test(`management hook preserves showSubNav flag: ${enabled}`, async () => {
    const view = api.createManageAsyncView(() => ref(enabled), async () => ({
      props: ['showSubNav'], render() { return h('aside', String(this.showSubNav)); },
    }));
    assert.equal(await renderToString(createSSRApp(view)), `<aside>${!enabled}</aside>`);
  });
  test(`version hook accepts loadingComponent option without invoking unselected loader: ${enabled}`, async () => {
    const called = [];
    const Loading = { render: () => h('div', { 'data-testid': 'route-loading' }, 'loading') };
    const view = api.createVersionedAsyncView(
      () => ref(enabled),
      async () => { called.push('current'); return { render: () => h('main', 'current') }; },
      async () => { called.push('previous'); return { render: () => h('main', 'previous') }; },
      { loadingComponent: Loading, delay: 0 },
    );
    const expected = enabled ? 'current' : 'previous';
    assert.equal(await renderToString(createSSRApp(view)), `<main>${expected}</main>`);
    assert.deepEqual(called, [expected]);
  });
}
