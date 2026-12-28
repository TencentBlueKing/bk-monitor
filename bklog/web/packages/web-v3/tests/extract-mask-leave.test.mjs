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
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const changes = loadTypeScript(new URL('../src/shared/lib/change-detector.ts', import.meta.url));
const tick = () => new Promise(resolve => setImmediate(resolve));

function find(node, type) {
  if (node?.type === type) return node;
  for (const child of Array.isArray(node?.children) ? node.children : []) {
    const match = find(child, type);
    if (match) return match;
  }
}

function page(path, route, services, deps = {}) {
  let detector, mount, dispose;
  const dirty = () => detector.hasChanges();
  const leaves = [];
  const navigate = () => leaves.push(dirty());
  const router = { currentRoute: route, go: navigate, push: navigate, replace: navigate };
  const { default: component } = loadTypeScript(new URL(`../src/features/${path}.tsx`, import.meta.url), {
    vue: { ...Vue, onMounted: fn => { mount = fn; }, onBeforeUnmount: fn => { dispose = fn; } },
    'vue-router': { useRoute: () => route, useRouter: () => router },
    'tdesign-vue-next': {
      Button: 'button', Radio: 'radio', RadioGroup: 'group', Alert: 'alert',
      MessagePlugin: Object.assign(() => {}, { success() {} }),
    },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({ isShowMaskingTemplate: true }) },
    '@/shared/composables/use-route': () => route,
    '@/shared/composables/use-router': () => router,
    '@/shared/composables/use-locale': () => ({ t: text => text }),
    '@/shared/composables/use-page-change-detector': { usePageChangeDetector: d => { detector = d; } },
    '@/shared/lib/change-detector': changes,
    '@/shared/lib/clone-reactive-data': loadTypeScript(new URL('../src/shared/lib/clone-reactive-data.ts', import.meta.url)),
    '@/shared/ui/loading/drawer-skeleton': {},
    '@/shared/global/overlay/z-index-manager.js': { Z_INDEX_LAYERS: {} },
    '@/shared/utils/typed-record': { includesValue: (values, value) => values.includes(value) },
    '@/platform/services': { ServicesInstance: services },
    ...deps,
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue', experimentalDecorators: true });
  return { component, dirty, leaves, router, mount: () => mount(), dispose: () => dispose() };
}

for (const standalone of [true, false]) {
  test(`${standalone ? 'standalone' : 'collection'} masking protects cancel and failure, then leaves with saved rules`, async () => {
    let result = false;
    const save = async () => ({ result });
    const route = { params: { indexSetId: 'a' }, query: {} };
    const p = page(standalone ? 'masking/index' : 'collection/current/components/masking-operation/index', route, {
      masking: { createDesensitizeConfig: save, updateDesensitizeConfig: save, deleteDesensitizeConfig: save },
    }, {
      'vue-property-decorator': { Component: Object.assign(cls => cls, { registerHooks() {} }), Ref: () => () => {} },
      'vue-tsx-support': { Component: class {} },
      './components/masking-field': 'field',
      '@/features/masking/components/masking-field': 'field',
      '@/app/state/domains/collection-store': {},
    });
    let rules = [];
    const field = { isUpdate: false, getQueryConfigParams: () => ({ field_configs: [...rules] }) };
    let apply, cancel, ready;
    if (standalone) {
      const vm = Object.assign(new p.component(), { $router: p.router, $route: route, $t: String, maskingFieldRef: field });
      vm.created();
      apply = () => vm.submitSelectRule(true);
      cancel = () => vm.cancelSelectRule();
      ready = find(vm.render(), 'field').props.onInitEditComparedData;
    } else {
      const render = p.component.setup();
      await p.mount();
      const child = find(render(), 'field');
      child.ref.r.value = field;
      ready = child.props.onInitEditComparedData;
      [apply, cancel] = render().children[1].children.map(node => node.props.onClick);
    }
    assert.equal(p.dirty(), false);
    await apply();
    assert.deepEqual(p.leaves, []);
    ready();
    assert.equal(p.dirty(), false);
    field.isShowRuleSideslider = true;
    assert.equal(p.dirty(), true);
    field.isShowRuleSideslider = false;
    rules = ['a'];
    cancel();
    await apply();
    assert.deepEqual(p.leaves, [true]);
    assert.equal(p.dirty(), true);
    result = true;
    await apply();
    assert.deepEqual(p.leaves, [true, false]);
    field.isUpdate = true;
    rules = ['b'];
    const updating = apply();
    rules = ['c'];
    await updating;
    assert.equal(p.dirty(), true);
    rules = ['b'];
    assert.equal(p.dirty(), false);
    rules = [];
    assert.equal(p.dirty(), true);
    await apply();
    assert.deepEqual(p.leaves, [true, false, true, false]);
  });
}

function linkPage(t, params, extractManage) {
  const original = globalThis.window;
  globalThis.window = {};
  t.after(() => { globalThis.window = original; });
  const p = page('extraction/current/extract-link/link-create', { params }, { extractManage }, {
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({}) },
    '@/shared/ui/user-selector/index': 'selector',
    '@/shared/ui/form/validate': { assertValidForm: async () => {} },
  });
  const render = p.component.setup();
  p.mount();
  return { ...p, form: find(render(), 't-form').props.data, save: () => render().children.at(-1).props.onClick() };
}

test('link creation commits only the submitted fields after success', async t => {
  const response = Promise.withResolvers();
  const p = linkPage(t, {}, { createLogExtractLink: () => response.promise });
  p.form.name = 'a';
  const pending = p.save();
  await tick();
  assert.equal(p.dirty(), true);
  response.resolve({ result: true });
  await pending;
  assert.deepEqual(p.leaves, [false]);
  p.form.name = 'b';
  assert.equal(p.dirty(), true);
});

test('a late link save cannot navigate away from the next page', async t => {
  const response = Promise.withResolvers();
  const p = linkPage(t, {}, { createLogExtractLink: () => response.promise });
  p.form.name = 'edited';
  const pending = p.save();
  await tick();
  p.dispose();
  response.resolve({ result: true });
  await pending;
  assert.deepEqual(p.leaves, []);
});

test('link detail merges untouched fields without overwriting a draft or accepting a failed update', async t => {
  const detail = Promise.withResolvers();
  let result = false;
  const p = linkPage(t, { linkId: 'a' }, {
    getLogExtractLinkDetail: () => detail.promise,
    updateLogExtractLink: async () => ({ result }),
  });
  p.form.name = 'b';
  detail.resolve({ data: { name: 'a', hosts: [], operator: 'c' } });
  await tick();
  assert.equal(p.form.name, 'b');
  assert.deepEqual(p.form.operator, ['c']);
  assert.equal(p.dirty(), true);
  p.form.name = 'a';
  assert.equal(p.dirty(), false);
  p.form.name = 'b';
  await p.save();
  assert.deepEqual(p.leaves, []);
  assert.equal(p.dirty(), true);
  result = true;
  await p.save();
  assert.deepEqual(p.leaves, [false]);
});

function taskPage(extract, name = 'extract-create') {
  const p = page('extraction/current/extract-task/task-create/index', { name }, { extract }, {
    '@/features/collection/ip-selector/log-ip-selector': {
      __esModule: true, default: 'targets', toSelectorNode: () => [], toTransformNode: v => v,
    },
    '@/platform/persistence/index': { manageDraftCacheService: { remove: async () => {} } },
    './preview-files.tsx': 'preview',
    './text-filter.tsx': 'filter',
  });
  const render = p.component.setup({}, { emit() {} });
  const preview = () => find(render(), 'preview');
  preview().ref.r.value = { getFindIpList: () => [], timeStringValue: [] };
  find(render(), 'filter').ref.r.value = { handleClone() {} };
  return { ...p, render, preview, link: () => find(render(), 't-select').props, remark: () => find(render(), 't-textarea').props };
}

test('task default link respects edits made before initialization completes', async () => {
  const links = Promise.withResolvers();
  const p = taskPage({ getExtractLinkList: () => links.promise });
  const mounted = p.mount();
  p.link().onChange(2);
  links.resolve({ data: [{ link_id: 1 }] });
  await mounted;
  assert.equal(p.link().value, 2);
  assert.equal(p.dirty(), true);
  p.link().onChange(1);
  assert.equal(p.dirty(), false);
});

test('file selection made while the clone request is pending wins over its response', async t => {
  const files = Promise.withResolvers();
  const p = page('extraction/current/extract-task/task-create/preview-files', {}, {
    extract: { getExplorerList: () => files.promise },
  }, {
    vue: { ...Vue, onBeforeUnmount() {} },
    'lodash-es': { debounce: fn => fn },
    '@/shared/lib/util': { formatDate: String },
    '@/shared/ui/empty-status/index.vue': {},
    '@/shared/ui/common/permission-notice.vue': {},
    '@/shared/lib/permission-actions': { presentPermission: () => ({}) },
    '@/platform/http/permission': { parsePermissionFailure: () => null },
    '@/shared/ui/loading/management-list-loading': {},
    './file-date-picker.tsx': {},
    './files-input.tsx': {},
  });
  const props = Vue.reactive({ downloadFiles: [], ipList: [] });
  const scope = Vue.effectScope();
  t.after(() => scope.stop());
  let preview;
  scope.run(() => p.component.setup(props, { expose: v => { preview = v; }, emit() {} }));
  const pending = preview.handleClone({ ip_list: [], file_path: ['a'] });
  props.downloadFiles = ['b'];
  await Vue.nextTick();
  files.resolve({ data: [] });
  await pending;
  assert.deepEqual(preview.getDownloadFiles(), ['b']);
});

test('clone files edited before topology resolves are preserved', async t => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'sessionStorage');
  const clone = { ip_list: [{}], target_nodes: [{}], target_node_type: 'TOPO', file_path: ['a'] };
  Object.defineProperty(globalThis, 'sessionStorage', { configurable: true, value: {
    getItem: () => JSON.stringify(clone), removeItem() {},
  } });
  t.after(() => {
    if (storage) Object.defineProperty(globalThis, 'sessionStorage', storage);
    else delete globalThis.sessionStorage;
  });
  const paths = Promise.withResolvers();
  const p = taskPage({
    getExtractLinkList: async () => ({ data: [] }),
    getIpListDisplayName: async () => ({ data: [] }),
    getAvailableExplorerPath: () => paths.promise,
  }, 'extract-clone');
  const select = files => p.preview().props['onUpdate:downloadFiles'](files);
  p.preview().ref.r.value.handleClone = async () => {
    await Vue.nextTick();
    select(['a']);
    return true;
  };
  const mounted = p.mount();
  await tick();
  assert.equal(p.dirty(), false);
  const ips = p.preview().props.ipList;
  select(['b']);
  assert.equal(p.dirty(), true);
  paths.resolve({ data: { ip_list: [{ bk_host_id: 1 }] } });
  await mounted;
  // PreviewFiles clears the selection whenever ipList is replaced.
  assert.equal(p.preview().props.ipList, ips);
  assert.equal(p.dirty(), true);
  select(['a']);
  assert.equal(p.dirty(), false);
});

test('task cancel and failure protect edits; only a confirmed successful preview leaves clean', async () => {
  let result = false;
  const p = taskPage({
    getExtractLinkList: async () => ({ data: [] }),
    getAvailableExplorerPath: async () => ({ data: {} }),
    getIpListDisplayName: async () => ({ data: [] }),
    createDownloadTask: async () => ({ result }),
  });
  await p.mount();
  await find(p.render(), 'targets').props.onChange({ node_list: [{}] });
  p.preview().props['onUpdate:downloadFiles'](['a']);
  const buttons = () => p.render().children[1].children;
  buttons()[2].props.onClick();
  assert.deepEqual(p.leaves, [true]);
  const submit = async () => {
    buttons()[1].props.onClick();
    find(p.render(), 't-dialog').props['v-slots'].footer().children[0].props.onClick();
    await tick();
  };
  await submit();
  assert.deepEqual(p.leaves, [true]);
  assert.equal(p.dirty(), true);
  result = true;
  await submit();
  assert.deepEqual(p.leaves, [true, false]);
  p.remark().onChange('b');
  assert.equal(p.dirty(), true);
});
