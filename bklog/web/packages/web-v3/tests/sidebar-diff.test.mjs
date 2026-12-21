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
import { createMemoryHistory, createRouter } from 'vue-router';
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

test('space changes commit only on successful navigation, before the destination renders', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { name: 'edit', path: '/edit', component: {}, meta: { needBack: true, backName: 'list' } },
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
    mySpaceList: [space],
    spaceUid: 'a',
    storage: { uid: 'a', biz: 1 },
    updateState: patch => Object.assign(store, patch),
    updateSpace: id => { store.spaceUid = id; calls.push(id); },
    updateStorage: patch => Object.assign(store.storage, patch),
  };
  let dialog;
  let blocked = true;
  router.beforeEach(to => {
    calls.push([to.name, to.query.spaceUid, store.showRouterLeaveTip, store.spaceUid]);
    return !blocked;
  });
  const rendered = [];
  const stop = vue.watch(router.currentRoute, () => rendered.push(store.spaceUid));
  const { useNavMenu } = loadTypeScript(new URL('../src/shared/composables/use-nav-menu.ts', import.meta.url), {
    ...routeDependency,
    '@/shared/composables/use-page-change-detector': page,
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({ updateAuthContainerInfo() {} }) },
    '@/shared/utils/typed-record': {},
    '@/shared/lib/authority-map': { VIEW_BUSINESS: 'view' },
    '@/shared/composables/use-router': () => ({
      get currentRoute() { return router.currentRoute.value; },
      push: target => router.push(target).catch(error => error), resolve: router.resolve, afterEach: router.afterEach,
    }),
    '@/app/router/helper': {},
    '@/app/state/modules/report-log': {},
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: { BK_SPACE_UID: 'uid', BK_BIZ_ID: 'biz' } },
    '@/shared/ui/dialog/show-confirmation': { showConfirmation: options => { dialog = options; } },
  });
  const nav = useNavMenu({ t: s => s });
  nav.isFirstLoad.value = false;
  const switchSpace = () => nav.checkSpaceChange(space, { name: 'edit', query: { spaceUid: 'b' } }, () => calls.push('cache'));
  const scope = effectScope();
  let dirty = false;
  assert.equal(page.pageHasChanges(route), true);
  scope.run(() => page.usePageChangeDetector({ hasChanges: () => dirty }));
  await switchSpace();
  assert.equal(dialog, undefined);
  assert.deepEqual(calls, [['list', 'b', undefined, 'a']]);
  assert.deepEqual(store.storage, { uid: 'a', biz: 1 });
  assert.equal(store.spaceUid, 'a');
  calls.length = 0;
  dirty = true;
  switchSpace();
  const first = dialog;
  switchSpace();
  assert.equal(dialog, first);
  first.cancelFn();
  assert.deepEqual(calls, []);
  switchSpace();
  await dialog.confirmFn();
  assert.deepEqual(calls, [['list', 'b', true, 'a']]);
  assert.deepEqual(store.storage, { uid: 'a', biz: 1 });
  assert.equal(store.spaceUid, 'a');
  assert.equal(store.showRouterLeaveTip, false);
  calls.length = 0;
  blocked = false;
  switchSpace();
  await dialog.confirmFn();
  assert.deepEqual(calls, [['list', 'b', true, 'a'], 'b', 'cache']);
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
    '../../save-failure': {}, '../../utils': {}, '../business-comp/step4/cluster-table': {},
    './route-utils': { isCollectionEditRoute: () => true },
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
  const saving = exposed.handleSubmitSave({ action: 'saveOnly' });
  await nextTick();
  assert.equal(submissions.length, 0);
  stash.resolve({ data: { etl_fields: [{ field_name: 'x' }] } });
  await Promise.all([ready, saving]);
  assert.equal(submissions.length, 1);
  assert.equal(submissions[0].retention, 8);
  assert.deepEqual(submissions[0].fields, [{ field_name: 'x' }]);
  retention.onChange(7);
  assert.equal(exposed.hasConfigChanged(), false);
});
