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
import { parse, compileTemplate } from '@vue/compiler-sfc';
import ts from 'typescript';
import { effectScope, reactive, ref, nextTick } from 'vue';
import { createMemoryHistory, createRouter, RouterView, useRoute } from 'vue-router';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const changes = loadTypeScript(new URL('../src/shared/lib/change-detector.ts', import.meta.url));
let prompt;
const { useSidebarDiff } = loadTypeScript(new URL('../src/shared/composables/use-sidebar-diff.ts', import.meta.url), {
  '@/shared/lib/change-detector': changes,
  '@/shared/composables/use-locale': () => ({t:s=>s}),
  '@/shared/ui/dialog/show-confirmation': { showConfirmation: options => { prompt = options; } },
});

test('sidebar tracks nested edits and replacement, keeps dirty state after cancel, and resets after confirmation', async () => {
  const scope = effectScope();
  const form = ref({formData:{name:'original',nested:{value:1}}, basicFormData:{cluster:3}});
  const sidebar = scope.run(() => useSidebarDiff(form));
  form.value.formData.name='loaded';
  await nextTick();
  assert.equal(sidebar.isChange.value,false);
  sidebar.initSidebarFormData();
  form.value.formData.nested.value=2;
  await nextTick();
  assert.equal(sidebar.isChange.value,true);
  form.value.formData.nested.value=1;
  await nextTick();
  assert.equal(sidebar.isChange.value,false);
  form.value.basicFormData.cluster=4;
  let closing=sidebar.handleCloseSidebar();
  assert.equal(prompt.extCls,'sideslider-close-cls');
  prompt.cancelFn();
  assert.equal(await closing,false);
  assert.equal(sidebar.isChange.value,true);
  closing=sidebar.handleCloseSidebar(); prompt.confirmFn();
  assert.equal(await closing,true);
  assert.equal(sidebar.isChange.value,false);
  assert.equal(sidebar.isDataInit.value,false);
  form.value={formData:{name:'replacement',nested:{value:5}},basicFormData:{cluster:4}};
  sidebar.initSidebarFormData(); await nextTick();
  assert.equal(sidebar.isChange.value,false);
  form.value.basicFormData.cluster=8; await nextTick();
  assert.equal(sidebar.isChange.value,true);
  scope.stop();
});

test('getter-based Options API forms can initialize after setup and dispose their session', async () => {
  const vm=reactive({});
  const scope=effectScope();
  const sidebar=scope.run(()=>useSidebarDiff(()=>({formData:vm.formData})));
  // Options data is created after setup; initialization may follow an API load.
  await Promise.resolve();vm.formData={name:'loaded'};sidebar.initSidebarFormData();
  assert.equal(await sidebar.handleCloseSidebar(),true);
  sidebar.initSidebarFormData();scope.stop();
  vm.formData.name='after-unmount';await nextTick();
  assert.equal(sidebar.isChange.value,false);
});

test('reverting all fields skips confirmation, stale confirmation cannot close a reopened sidebar', async () => {
  const scope = effectScope();
  const form = reactive({ source: 'a', target: [1] });
  const sidebar = scope.run(() => useSidebarDiff(form));
  sidebar.initSidebarFormData();
  form.source = 'b';
  form.target = [];
  form.source = 'a';
  const closing = sidebar.handleCloseSidebar();
  sidebar.initSidebarFormData();
  prompt.confirmFn();
  assert.equal(await closing, false);
  form.target = [2];
  form.target = [];
  prompt = undefined;
  assert.equal(await sidebar.handleCloseSidebar(), true);
  assert.equal(prompt, undefined);
  scope.stop();
});

test('only one close attempt can confirm a sidebar session, including before initialization', async () => {
  const scope = effectScope();
  const form = reactive({ name: '' });
  const sidebar = scope.run(() => useSidebarDiff(form));
  sidebar.initSidebarFormData();
  form.name = 'draft';
  const first = sidebar.handleCloseSidebar();
  const dialog = prompt;
  const repeated = sidebar.handleCloseSidebar();
  assert.equal(prompt, dialog);
  dialog.cancelFn();
  assert.equal(await first, false);
  assert.equal(await repeated, false);
  const retry = sidebar.handleCloseSidebar();
  dialog.confirmFn();
  assert.equal(sidebar.isChange.value, true);
  prompt.confirmFn();
  assert.equal(await retry, true);

  const loading = sidebar.handleCloseSidebar();
  scope.stop();
  prompt.confirmFn();
  assert.equal(await loading, false);
});

test('detector snapshots dates and nested proxies independently and preserves field presence and order', () => {
  const data = reactive({ range: [new Date(0)], items: [1, 2] });
  const first = changes.createChangeDetector(() => data);
  const second = changes.createChangeDetector(() => data);
  assert.equal(first.hasChanges(), true);
  first.captureBaseline();
  data.range[0].setTime(1);
  second.captureBaseline();
  assert.equal(first.hasChanges(), true);
  assert.equal(second.hasChanges(), false);
  data.range = [new Date(0)];
  assert.equal(first.hasChanges(), false);
  assert.equal(second.hasChanges(), true);
  data.items.reverse();
  assert.equal(first.hasChanges(), true);
  data.items.reverse();
  first.reset();
  assert.equal(first.hasChanges(), true);
  assert.equal(changes.hasChangesSince({ a: 1, b: 2 }, { b: 2, a: 1 }), false);
  assert.equal(changes.hasChangesSince({}, { a: undefined }), true);
  assert.equal(changes.hasChangesSince([], Array(1)), true);
});

test('unavailable or invalid data never reuses an earlier clean baseline', () => {
  let ready = true;
  const detector = changes.createChangeDetector(() => {
    if (!ready) throw new Error('not ready');
    return { value: 1 };
  });
  detector.captureBaseline();
  ready = false;
  assert.equal(detector.hasChanges(), true);
  detector.captureBaseline();
  ready = true;
  assert.equal(detector.hasChanges(), true);
  const cyclic = {};
  cyclic.self = cyclic;
  for (const value of [cyclic, new Map(), new Date(NaN)]) {
    assert.equal(changes.hasChangesSince(value, value), true);
  }
});

test('late defaults only rebase their own fields and never override a manual choice', () => {
  const form = reactive({ name: '', link: '', cluster: null });
  const related = reactive({ tags: [] });
  const detector = changes.createChangeDetector(() => form, () => related);
  detector.captureBaseline();
  form.name = 'draft';
  related.tags.push('x');
  detector.applyDefault('link', 'first');
  detector.applyDefault('cluster', 1);
  assert.equal(detector.hasChanges(), true);
  form.name = '';
  assert.equal(detector.hasChanges(), true);
  related.tags.pop();
  assert.equal(detector.hasChanges(), false);
  form.cluster = 2;
  detector.applyDefault('cluster', 3);
  assert.equal(form.cluster, 2);
  assert.equal(detector.hasChanges(), true);
  form.cluster = 1;
  assert.equal(detector.hasChanges(), false);
});

test('checking large drafts stops at the first change and rejects unsupported current values', () => {
  let reads = 0;
  const form = { name: '', get nested() { reads++; return {}; } };
  const detector = changes.createChangeDetector(() => form);
  detector.captureBaseline();
  reads = 0;
  form.name = 'changed';
  assert.equal(detector.hasChanges(), true);
  assert.equal(reads, 0);
  assert.equal(changes.hasChangesSince({}, new Map()), true);
  assert.equal(changes.hasChangesSince({}, { [Symbol()]: true }), true);
  const cyclic = {};
  cyclic.self = cyclic;
  assert.equal(changes.hasChangesSince({ self: {} }, cyclic), true);
});

test('saving a combined form commits the submitted snapshot, not later edits', () => {
  const form = { name: '', link: '' };
  const detector = changes.combineDetectors(
    changes.createChangeDetector(() => ({ name: form.name })),
    changes.createChangeDetector(() => ({ link: form.link })),
  );
  detector.captureBaseline();
  form.name = 'first';
  const saved = detector.prepareBaseline();
  assert.equal(detector.hasChanges(), true);
  form.link = 'later';
  saved();
  assert.equal(detector.hasChanges(), true);
  form.link = '';
  assert.equal(detector.hasChanges(), false);
});

test('wrapped forms guard the resolved destination once and ignore harmless query updates', async () => {
  const vue = await import('vue');
  const { createVersionedAsyncView } = loadTypeScript(new URL('../src/app/router/async-view.ts', import.meta.url));
  const page = loadTypeScript(new URL('../src/shared/composables/use-page-change-detector.ts', import.meta.url), {
    '@/shared/composables/use-route': useRoute,
  });
  const node = () => ({ children: [] });
  const renderer = vue.createRenderer({
    createElement: node, createText: node, createComment: node, patchProp() {}, setElementText() {}, setText() {},
    parentNode: el => el.parent, nextSibling: () => null,
    insert(el, parent) { el.parent = parent; parent.children.push(el); },
    remove(el) { el.parent.children = el.parent.children.filter(item => item !== el); },
  });
  let dirty = false;
  const ready = Promise.withResolvers();
  const form = {
    setup() {
      page.usePageChangeDetector({ hasChanges: () => dirty });
      vue.onMounted(ready.resolve);
      return () => vue.h('form');
    },
  };
  const loading = Promise.withResolvers();
  const entered = Promise.withResolvers();
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/edit/:id', name: 'edit', component: createVersionedAsyncView(() => ref(false), async () => ({}), async () => form) },
    { path: '/group', redirect: '/list' },
    { path: '/list', component: () => { entered.resolve(); return loading.promise; } },
  ] });
  const prompts = [];
  const events = new EventTarget();
  const app = renderer.createApp({
    setup() {
      vue.onScopeDispose(page.bindPageLeaveGuard(router, useRoute(), () => ({ spaceUid: 'a', bkBizId: 1 }), options => {
        prompts.push(options);
        return { close() {} };
      }, events));
      return () => vue.h(RouterView);
    },
  });
  app.use(router);
  await router.push('/edit/1');
  app.mount(node());
  await ready.promise;
  const unload = () => events.dispatchEvent(new Event('beforeunload', { cancelable: true }));
  assert.equal(unload(), true);
  const slow = router.push('/group');
  await entered.promise;
  dirty = true;
  assert.equal(unload(), false);
  loading.resolve({ render: () => null });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(prompts.length, 1);
  prompts[0].cancelFn();
  assert.ok(await slow);
  assert.equal(router.currentRoute.value.path, '/edit/1');
  await router.replace({ query: { tab: 'es', spaceUid: 'a' } });
  assert.equal(prompts.length, 1);
  const other = router.push('/edit/2');
  await new Promise(resolve => setImmediate(resolve));
  prompts[1].cancelFn();
  assert.ok(await other);
  const otherSpace = router.push('/edit/1?bizId=2');
  await new Promise(resolve => setImmediate(resolve));
  prompts[2].cancelFn();
  assert.ok(await otherSpace);
  const final = router.push('/group');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(prompts.length, 4);
  prompts[3].confirmFn();
  assert.equal(await final, undefined);
  assert.equal(router.currentRoute.value.path, '/list');
  assert.equal(unload(), true);
  app.unmount();
});

test('space changes commit only on successful navigation, before the destination renders', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { name: 'edit', path: '/edit', component: {}, meta: { needBack: true, backName: 'parent' } },
      { name: 'parent', path: '/parent', redirect: { name: 'list' } },
      { name: 'list', path: '/list', component: {} },
      { name: 'retrieve', path: '/retrieve/:indexId?', component: {} },
      { name: 'unavailable', path: '/unavailable', component: async () => { throw new Error('load failed'); } },
    ],
  });
  await router.push('/edit?spaceUid=a');
  const route = new Proxy({}, { get: (_, key) => router.currentRoute.value[key] });
  const vue = await import('vue');
  const routeDependency = { '@/shared/composables/use-route': () => route };
  const page = loadTypeScript(new URL('../src/shared/composables/use-page-change-detector.ts', import.meta.url), {
    ...routeDependency,
    vue: { ...vue, onActivated() {}, onDeactivated() {} },
  });
  const calls = [];
  const space = { space_uid: 'b', bk_biz_id: 2, permission: { view: true } };
  const store = {
    mySpaceList: [space, { space_uid: 'a', bk_biz_id: 1, permission: { view: true } }],
    spaceUid: 'a',
    showRouterLeaveTip: false,
    storage: { uid: 'a', biz: 1 },
    updateState: patch => Object.assign(store, patch),
    updateSpace: id => { store.spaceUid = id; calls.push(id); },
    updateStorage: patch => Object.assign(store.storage, patch),
  };
  let dialog;
  let blocked = true;
  const unguard = page.bindPageLeaveGuard(router, route, () => store, options => {
    dialog = options;
    return { close() {} };
  }, new EventTarget());
  const tick = () => new Promise(resolve => setImmediate(resolve));
  router.beforeResolve(to => {
    calls.push([to.name, to.query.spaceUid, store.spaceUid]);
    return !blocked;
  });
  const rendered = [];
  const stop = vue.watch(router.currentRoute, () => rendered.push(store.spaceUid));
  const { useNavMenu, bindSpaceHistory, onRetrieveHistory } = loadTypeScript(new URL('../src/shared/composables/use-nav-menu.ts', import.meta.url), {
    ...routeDependency,
    // 与创建 router 的 ESM 实例共用 NavigationFailure 标识。
    'vue-router': await import('vue-router'),
    '@/shared/composables/use-page-change-detector': page,
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({ updateAuthContainerInfo() {} }) },
    '@/shared/utils/typed-record': { includesValue: (list, value) => list.includes(value) },
    '@/shared/lib/authority-map': { VIEW_BUSINESS: 'view' },
    '@/shared/composables/use-router': () => ({
      get currentRoute() { return router.currentRoute.value; },
      push: target => router.push(target).catch(error => error), replace: router.replace,
      resolve: router.resolve, afterEach: router.afterEach,
    }),
    '@/app/router/helper': loadTypeScript(new URL('../src/app/router/helper.ts', import.meta.url)),
    '@/app/state/modules/report-log': {},
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: { BK_SPACE_UID: 'uid', BK_BIZ_ID: 'biz' } },
    '@/shared/ui/dialog/show-confirmation': { showConfirmation: options => { dialog = options; } },
  });
  const nav = useNavMenu();
  const stopHistory = bindSpaceHistory(router, store);
  const switchSpace = () => nav.checkSpaceChange(space, { name: 'edit', query: { spaceUid: 'b' } }, () => calls.push('cache'));
  const scope = effectScope();
  let dirty = false;
  assert.equal(page.pageHasChanges(route), true);
  scope.run(() => page.usePageChangeDetector({ hasChanges: () => dirty }));
  await switchSpace();
  assert.equal(dialog, undefined);
  assert.deepEqual(calls, [['list', 'b', 'a']]);
  assert.deepEqual(store.storage, { uid: 'a', biz: 1 });
  assert.equal(store.spaceUid, 'a');
  calls.length = 0;
  dirty = true;
  const cancelled = switchSpace();
  await tick();
  const first = dialog;
  switchSpace();
  assert.equal(dialog, first);
  first.cancelFn();
  await cancelled;
  assert.deepEqual(calls, []);
  const denied = switchSpace();
  await tick();
  dialog.confirmFn();
  await denied;
  assert.deepEqual(calls, [['list', 'b', 'a']]);
  assert.deepEqual(store.storage, { uid: 'a', biz: 1 });
  assert.equal(store.spaceUid, 'a');
  assert.equal(store.showRouterLeaveTip, false);
  calls.length = 0;
  blocked = false;
  // The approved navigation stalls after the leave guard. No other target can borrow its confirmation.
  const entered = Promise.withResolvers();
  const hold = Promise.withResolvers();
  const stopSlow = router.beforeResolve(to => {
    if (to.name !== 'list') return false;
    entered.resolve();
    return hold.promise;
  });
  const slow = switchSpace();
  await tick();
  const previous = dialog;
  previous.confirmFn();
  await entered.promise;
  assert.equal(store.showRouterLeaveTip, false);
  const replacement = router.push('/retrieve?spaceUid=b');
  await tick();
  assert.notEqual(dialog, previous);
  previous.confirmFn();
  dialog.cancelFn();
  assert.ok(await replacement);
  hold.resolve(true);
  await slow;
  stopSlow();
  assert.deepEqual(calls, [['list', 'b', 'a']]);
  assert.equal(route.name, 'edit');
  assert.equal(store.spaceUid, 'a');
  calls.length = 0;
  const accepted = switchSpace();
  await tick();
  dialog.confirmFn();
  await accepted;
  assert.deepEqual(calls, [['list', 'b', 'a'], 'b', 'cache']);
  assert.deepEqual(store.storage, { uid: 'b', biz: 2 });
  assert.deepEqual(rendered, ['b']);
  assert.equal(store.showRouterLeaveTip, false);
  assert.equal(route.name, 'list');
  stop();
  dirty = false;
  scope.stop();
  assert.equal(page.pageHasChanges(route), true);
  route.meta.readOnlyDetail = true;
  assert.equal(page.pageHasChanges(route), false);
  const travel = direction => new Promise(resolve => {
    const remove = router.afterEach((to, from, failure) => { remove(); resolve(failure); });
    router[direction]();
  });
  store.isExternal = true;
  assert.ok(await travel('back'));
  assert.equal(store.spaceUid, 'b');
  store.isExternal = false;
  assert.equal(await travel('back'), undefined);
  assert.equal(route.name, 'edit');
  assert.deepEqual(store.storage, { uid: 'a', biz: 1 });
  const forward = travel('forward');
  await tick();
  dialog.confirmFn();
  assert.equal(await forward, undefined);
  assert.deepEqual(store.storage, { uid: 'b', biz: 2 });

  const other = { space_uid: 'c', bk_biz_id: 3, permission: { view: true } };
  router.onError(() => {});
  const select = name => nav.checkSpaceChange(other, { name, query: { spaceUid: 'c', bizId: '3' } }, () => calls.push('cache'));
  await select('unavailable');
  assert.equal(route.name, 'list');
  assert.deepEqual(store.storage, { uid: 'b', biz: 2 });

  const guard = Promise.withResolvers();
  const remove = router.beforeResolve(() => guard.promise);
  const switching = select('retrieve');
  switchSpace();
  guard.resolve(true);
  await switching;
  remove();
  assert.equal(route.name, 'retrieve');
  assert.deepEqual(store.storage, { uid: 'c', biz: 3 });
  assert.equal(calls.filter(v => v === 'cache').length, 2);
  await router.push('/retrieve/x?spaceUid=c&bizId=3');
  await select('retrieve');
  assert.equal(route.params.indexId, 'x');

  store.mySpaceList.push(other);
  const restored = [];
  const unbind = onRetrieveHistory(router, (to, from, changed) => {
    restored.push([to.params.indexId, store.spaceUid, changed]);
  });
  await router.push('/retrieve/y?spaceUid=c&bizId=3');
  await nav.checkSpaceChange(space, { name: 'retrieve', query: { spaceUid: 'b', bizId: '2' } }, () => {});
  assert.equal(store.spaceUid, 'b');
  assert.deepEqual(restored, []);
  const reject = router.beforeResolve(() => false);
  assert.ok(await travel('back'));
  reject();
  assert.deepEqual(store.storage, { uid: 'b', biz: 2 });
  assert.equal(await travel('back'), undefined);
  assert.equal(route.params.indexId, 'x');
  assert.deepEqual(store.storage, { uid: 'c', biz: 3 });
  assert.deepEqual(restored, [['x', 'c', true]]);
  assert.equal(await travel('forward'), undefined);
  assert.equal(store.spaceUid, 'b');
  assert.deepEqual(store.storage, { uid: 'b', biz: 2 });
  other.permission.view = false;
  assert.ok(await travel('back'));
  assert.equal(route.query.spaceUid, 'b');
  assert.equal(store.spaceUid, 'b');
  unbind();

  // Links can omit bizId. Re-selecting the active space must not replace the index or scene.
  const deepLink = '/retrieve/x?spaceUid=b&retrieve_type=scene&scene_active=custom';
  await router.push(deepLink);
  calls.length = 0;
  await nav.checkSpaceChange(space, { name: 'retrieve', query: { spaceUid: 'b', bizId: '2' } }, () => calls.push('cache'));
  assert.equal(route.fullPath, deepLink);
  assert.deepEqual(calls, []);
  await router.push('/edit?spaceUid=b');
  dialog = undefined;
  await switchSpace();
  assert.equal(dialog, undefined);
  assert.equal(route.name, 'edit');
  store.spaceResolveFailed = true;
  await nav.checkSpaceChange(space, { name: 'retrieve', query: { spaceUid: 'b', bizId: '2' } }, () => calls.push('recovered'));
  if (dialog) await dialog.confirmFn();
  assert.equal(route.name, 'retrieve');
  assert.equal(calls.at(-1), 'recovered');
  // 模拟浏览器历史内未经解析的重定向地址。取消后地址与页面必须一起恢复。
  const history = router.options.history;
  history.push('/parent?spaceUid=b');
  await router.push('/edit?spaceUid=b');
  const edits = effectScope();
  edits.run(() => page.usePageChangeDetector({ hasChanges: () => true }));
  const redirected = travel('back');
  await tick();
  dialog.cancelFn();
  assert.ok(await redirected);
  assert.equal(history.location, route.fullPath);
  assert.equal(route.name, 'edit');
  edits.stop();

  // 连续后退：被替代的确认框不能触发旧历史项回滚。
  await router.push('/list?spaceUid=b&tab=1');
  await router.push('/list?spaceUid=b&tab=2');
  await router.push('/edit?spaceUid=b');
  const consecutive = effectScope();
  consecutive.run(() => page.usePageChangeDetector({ hasChanges: () => true }));
  for (const confirm of [false, true]) {
    router.back();
    await tick();
    const stale = dialog;
    router.back();
    await tick();
    assert.notEqual(stale, dialog);
    stale.confirmFn();
    if (confirm) dialog.confirmFn();
    else dialog.cancelFn();
    await tick();
    assert.equal(route.fullPath, confirm ? '/list?spaceUid=b&tab=1' : '/edit?spaceUid=b');
    assert.equal(history.location, route.fullPath);
  }
  consecutive.stop();
  stopHistory();
  unguard();
});

test('retrieve switches clear old filters, preserve time and mode, and keep recovery links intact', () => {
  const resolver = loadTypeScript(new URL('../src/app/state/url-resolver.ts', import.meta.url), {
    '@/shared/utils/typed-record': {}, './domains/retrieve-store': { useRetrieveStore: () => ({}) },
    '@/shared/ui/time-range/utils': {}, '@/app/state/scene-filter-config': { getAllSceneFieldOpKeys: () => ['pod'] },
    './condition-operator': {}, './helper': {}, './store.type.ts': { BK_LOG_STORAGE: { FAVORITE_ID: 'favorite', HISTORY_ID: 'history' } },
  });
  const { buildSpaceSwitchQuery, buildSpaceRecoveryLocation } = loadTypeScript(
    new URL('../src/shared/global/bk-space-choice/space-switch-route.ts', import.meta.url),
    { '@/app/state/url-resolver': resolver },
  );
  const space = { space_uid: 'b', bk_biz_id: '2' };
  const query = {
    spaceUid: 'a', bizId: '1', keyword: 'x', addition: '[1,2]', unionList: '[1]', pid: '[1]',
    pod: 'old', favorite: '1', history: '1', interval: 'auto', start_time: '1', end_time: '2', timezone: 'UTC',
  };
  const options = { space, query, routeName: 'retrieve' };
  const clean = buildSpaceSwitchQuery(options);
  for (const key of ['keyword', 'addition', 'unionList', 'pid', 'pod', 'favorite', 'history']) {
    assert.equal(clean[key], undefined);
  }
  assert.equal(clean.spaceUid, 'b');
  for (const key of ['start_time', 'end_time', 'interval', 'timezone']) assert.equal(clean[key], query[key]);
  assert.equal(buildSpaceSwitchQuery({ ...options, query: { ...query, search_mode: 'sql' } }).search_mode, 'sql');
  assert.equal(buildSpaceSwitchQuery({ ...options, storeRetrieveType: 'scene' }).scene_active, 'k8s');
  assert.equal(buildSpaceSwitchQuery({ ...options, routeName: 'manage' }).keyword, 'x');
  assert.equal(buildSpaceRecoveryLocation(options).query.keyword, 'x');
  assert.equal(query.keyword, 'x');
});

test('classic collection keeps imports on cancellation and distinguishes dismiss, save and discard', async () => {
  const url = new URL('../src/features/collection/access/index.vue', import.meta.url);
  const { descriptor } = parse(readFileSync(url, 'utf8'));
  const script = ts.transpileModule(descriptor.script.content, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const exports = {};
  const resets = [];
  let dialog, detector, result;
  const { createInfoService } = loadTypeScript(new URL('../src/platform/compat/tdesign/info-box-contract.ts', import.meta.url));
  const showConfirmation = createInfoService(options => {
    dialog = options;
    return { hide() {}, update() {}, setConfirmLoading() {} };
  }, s => s);
  new Function('exports', 'require', script.outputText)(exports, () => ({
    mapState: () => ({}),
    usePageChangeDetector: d => { detector = d; },
    useCollectionStore: () => ({ updateExportCollectObj: value => resets.push(value) }),
    showConfirmation,
  }));
  const component = exports.default;
  let dirty = true;
  const vm = {
    ...component.methods, $t: s => s, curStep: 3, initPage() {},
    $refs: { currentRef: { getIsUpdateSubmitValue: () => dirty, stepSubmitFun: done => { result = done; } } },
  };
  vm.hasPageChanges = vm.hasPageChanges.bind(vm);
  component.created.call(vm);
  assert.equal(detector.hasChanges(), true);
  vm.stepChange(2);
  dialog.onClose({ trigger: 'cancel' });
  assert.equal(vm.curStep, 3);
  vm.isFinishCreateStep = true;
  for (const trigger of ['esc', 'overlay', 'close-btn']) {
    vm.handleStepsChange(2);
    dialog.onClose({ trigger });
    assert.equal(vm.curStep, 3);
    assert.equal(vm.stepDialog, null);
  }
  const dismissed = dialog;
  vm.handleStepsChange(2);
  dismissed.onClose({ trigger: 'cancel' });
  const saving = dialog.onConfirm();
  dialog.onClose({ trigger: 'cancel' });
  result(true);
  await saving;
  assert.equal(vm.curStep, 3);
  vm.handleStepsChange(2);
  const failed = dialog.onConfirm();
  result(false);
  await failed;
  assert.equal(vm.curStep, 3);
  vm.handleStepsChange(2);
  dialog.onClose({ trigger: 'cancel' });
  assert.equal(vm.curStep, 2);
  assert.deepEqual(resets, []);
  dirty = false;
  assert.equal(detector.hasChanges(), false);
  component.beforeUnmount?.call(vm);
  assert.deepEqual(resets, [{ collectID: null, syncType: [], collect: {} }]);
});

test('custom report protects unsaved configuration after next, without marking unchanged edits dirty', async () => {
  const vue = await import('vue');
  let detector, dialog;
  const { default: wizard } = loadTypeScript(
    new URL('../src/features/collection/current/components/create-operation/index.tsx', import.meta.url), {
      vue: { ...vue, onMounted() {}, onBeforeUnmount() {}, defineAsyncComponent: () => ({}) },
      'vue-router': { useRoute: () => ({ name: 'collectEdit', params: { collectorId: '1' }, query: { typeKey: 'custom_report' } }), useRouter: () => ({}) },
      'tdesign-vue-next': { Steps: 'steps', StepItem: 'item' },
      '@/shared/composables/use-locale': () => ({ t: s => s }),
      '@/shared/composables/use-page-change-detector': { usePageChangeDetector: d => { detector = d; } },
      '@/shared/lib/change-detector': changes, '@/shared/utils/typed-record': { asDictionary: v => v },
      '@/shared/lib/clone-reactive-data': loadTypeScript(new URL('../src/shared/lib/clone-reactive-data.ts', import.meta.url)),
      '@/shared/ui/dialog/show-confirmation': { showConfirmation: d => { dialog = d; } },
      '@/platform/services': {}, '@/shared/ui/loading/route-view-skeleton': {},
      '../../hook/useCollectList': { useCollectList: () => ({}) }, './step1-classify': {}, './preload': {},
    }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  );
  const scope = effectScope();
  const render = scope.run(() => wizard.setup());
  const active = () => render().children.at(-1);
  const detail = reactive({ target_fields: ['a'], sort_fields: [] });
  active().props.onDetail(detail);
  detail.target_fields.push('draft');
  active().ref.r.value = { hasConfigChanged: () => true };
  const stepBar = render().children.find(node => node?.props?.class === 'create-step');
  stepBar.children[0].children[0].props.onChange(2);
  dialog.cancelFn();
  assert.deepEqual(active().props.configData.target_fields, ['a']);
  active().props.onPrev();
  dialog = undefined;
  const next = dirty => {
    const step = active();
    step.ref.r.value = { hasConfigChanged: () => dirty };
    step.props.onNext({ description: dirty ? 'changed' : 'original' });
    active().ref.r.value = { hasConfigChanged: () => false };
  };
  next(false);
  assert.equal(detector.hasChanges(), false);
  active().props.onPrev();
  assert.equal(dialog, undefined);
  next(true);
  assert.equal(detector.hasChanges(), true);
  assert.equal(active().props.configData.description, 'changed');
  active().props.onPrev();
  assert.equal(detector.hasChanges(), true);
  dialog.confirmFn();
  next(false);
  assert.equal(detector.hasChanges(), false);
  scope.stop();
});

test('cluster settings protect Esc, cancel, repeated close, and edits after saving and reopening', () => {
  const url = new URL('../src/features/retrieval/workbench/setting-modal/index.vue', import.meta.url);
  const { descriptor } = parse(readFileSync(url, 'utf8'));
  const template = compileTemplate({ id: 'settings', filename: url.pathname, source: descriptor.template.content });
  assert.deepEqual(template.errors, []);
  assert.match(template.code, /onClose:\s*_ctx\.closeSetting/);
  const script = ts.transpileModule(descriptor.script.content, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const exports = {};
  const dialogs = [];
  new Function('exports', 'require', script.outputText)(exports, () => ({ showConfirmation: options => dialogs.push(options) }));
  const component = exports.default;
  let dirty = true;
  const vm = {
    ...component.methods, ...component.data.call({ $t: s => s }), $t: s => s,
    $emit() {}, isOpenPage: true, $refs: { clusterRef: { getIsChangeRule: () => dirty } },
  };
  vm.closeSetting();
  vm.closeSetting();
  assert.equal(dialogs.length, 1);
  dialogs[0].cancelFn();
  assert.equal(vm.isOpenPage, true);
  vm.updateLogFields();
  assert.equal(vm.isOpenPage, false);
  vm.isOpenPage = true;
  component.watch.value.call(vm, true);
  vm.closeSetting();
  assert.equal(vm.isOpenPage, true);
  dialogs[1].confirmFn();
  assert.equal(vm.isOpenPage, false);
  vm.isOpenPage = true;
  dirty = false;
  vm.closeSetting();
  assert.equal(vm.isOpenPage, false);
  assert.equal(dialogs.length, 2);
});

test('storage edits made while clean settings load are guarded and saved only with the loaded fields', async () => {
  const vue = await import('vue');
  const stash = Promise.withResolvers();
  const requested = Promise.withResolvers();
  const submissions = [];
  let mounted, exposed, cards;
  const file = new URL('../src/features/collection/current/components/create-operation/step4-storage.tsx', import.meta.url);
  const { default: component } = loadTypeScript(file, {
    vue: { ...vue, onMounted: fn => { mounted = fn; }, onBeforeUnmount() {} },
    'vue-router': { useRoute: () => ({ query: {}, params: {} }) },
    'tdesign-vue-next': { Button: 'button', InputNumber: 'input', Collapse: 'div', CollapsePanel: 'div' },
    '@/shared/composables/use-locale': () => ({ t: s => s }),
    '@/shared/composables/use-router': () => ({ replace() {} }),
    '@/shared/ui/form/validate': { assertValidForm: async () => {} },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/app/state/domains/collection-store': { useCollectionStore: () => ({}) },
    '@/shared/lib/change-detector': changes,
    '@/shared/lib/collector-api-error': {},
    '@/platform/services': { ServicesInstance: {
      collect: {
        getStorage: async () => ({ data: [] }),
        fieldCollection: async ({ data }) => { submissions.push(data); return { data: true }; },
      },
      clean: { getCleanStash: () => { requested.resolve(); return stash.promise; } },
    } },
    '../../../../clusters/current/cluster-manage/cluster-type-tabs.tsx': {},
    '../../../../clusters/current/cluster-manage/use-cluster-type': {
      CLUSTER_TYPES: { ES: 'es' },
      useClusterType: ({ onTabChange }) => ({
        activeTab: ref('es'), isDorisMode: ref(false), checkDorisAccess() {}, handleTabClick: onTabChange.bind(null, 'es', '', true),
      }),
    },
    '../../hook/useOperation': { useOperation: () => ({ cardRender: value => { cards = value; }, sortByPermission: v => v }) },
    '../../save-failure': {}, '../../utils': { showUnshownRequestError() {} }, '../business-comp/step4/cluster-table': {},
    './route-utils': { isCollectionEditRoute: () => true },
    './storage-submit-params': loadTypeScript(new URL('../src/features/collection/current/components/create-operation/storage-submit-params.ts', import.meta.url)),
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' });
  const render = component.setup({ isEdit: true, configData: { storage_cluster_id: 1, collector_config_id: 1 } },
    { emit() {}, expose: api => { exposed = api; } });
  const ready = mounted();
  await requested.promise;
  render();
  const findInput = node => {
    if (node?.props?.onChange && node.props.value === 7) return node.props;
    if (Array.isArray(node)) return node.map(findInput).find(Boolean);
    if (node?.children) return findInput(node.children);
  };
  const retention = findInput(cards.find(card => card.key === 'storage').renderFn());
  assert.equal(exposed.hasConfigChanged(), false);
  retention.onChange(8);
  assert.equal(exposed.hasConfigChanged(), true);
  assert.equal(exposed.hasConfigChanged(true), true);
  retention.onChange(7);
  assert.equal(exposed.hasConfigChanged(), false);
  retention.onChange(8);
  const saving = exposed.handleSubmitSave({ action: 'saveOnly' });
  await nextTick();
  assert.equal(submissions.length, 0);
  stash.resolve({ data: { etl_fields: [{ field_name: 'x' }] } });
  await Promise.all([ready, saving]);
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].retention, 8);
  assert.deepEqual(submissions[0].fields, [{ field_name: 'x' }]);
  assert.equal(exposed.hasConfigChanged(), false);
  // 保存后基线是已提交的 8，再改回初始值 7 也是一笔新编辑。
  retention.onChange(7);
  assert.equal(exposed.hasConfigChanged(), true);
  retention.onChange(8);
  assert.equal(exposed.hasConfigChanged(), false);
});
