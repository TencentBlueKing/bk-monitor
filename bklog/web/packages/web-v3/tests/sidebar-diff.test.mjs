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
import { effectScope, reactive, ref, nextTick } from 'vue';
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

test('space changes consult mounted forms before cache writes and only bypass the confirmed navigation', async () => {
  const route = { name: 'edit', fullPath: '/edit', meta: { needBack: true, backName: 'list' }, query: {}, params: {} };
  const vue = await import('vue');
  const routeDependency = { '@/shared/composables/use-route': () => route };
  const page = loadTypeScript(new URL('../src/shared/composables/use-page-change-detector.ts', import.meta.url), {
    ...routeDependency,
    vue: { ...vue, onActivated() {}, onDeactivated() {} },
  });
  const calls = [];
  const store = {
    mySpaceList: [{ space_uid: 'b', permission: { view: true } }],
    updateState: patch => Object.assign(store, patch),
    updateSpace: id => calls.push(id),
    updateStorage() {},
  };
  let dialog;
  const { useNavMenu } = loadTypeScript(new URL('../src/shared/composables/use-nav-menu.ts', import.meta.url), {
    ...routeDependency,
    '@/shared/composables/use-page-change-detector': page,
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({ updateAuthContainerInfo() {} }) },
    '@/shared/utils/typed-record': {},
    '@/shared/lib/authority-map': { VIEW_BUSINESS: 'view' },
    '@/shared/composables/use-router': () => ({
      push: target => calls.push([target.name, target.query.spaceUid, store.showRouterLeaveTip]),
    }),
    '@/app/router/helper': {},
    '@/app/state/modules/report-log': {},
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: {} },
    '@/shared/ui/dialog/show-confirmation': { showConfirmation: options => { dialog = options; } },
  });
  const nav = useNavMenu({ t: s => s });
  nav.isFirstLoad.value = false;
  const switchSpace = () => nav.checkSpaceChange('b', () => calls.push('cache'));
  const scope = effectScope();
  let dirty = false;
  assert.equal(page.pageHasChanges(route), true);
  scope.run(() => page.usePageChangeDetector({ hasChanges: () => dirty }));
  await switchSpace();
  assert.equal(dialog, undefined);
  assert.deepEqual(calls, ['cache', 'b', ['list', 'b', undefined]]);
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
  assert.deepEqual(calls, ['cache', 'b', ['list', 'b', true]]);
  assert.equal(store.showRouterLeaveTip, false);
  dirty = false;
  scope.stop();
  assert.equal(page.pageHasChanges(route), true);
  route.meta.readOnlyDetail = true;
  assert.equal(page.pageHasChanges(route), false);
});
