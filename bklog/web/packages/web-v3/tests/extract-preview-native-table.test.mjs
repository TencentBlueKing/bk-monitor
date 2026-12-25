/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company. All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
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

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { compileTemplate, parse } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as Vue from 'vue';

import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

function findVNode(node, matches) {
  if (!node || typeof node !== 'object') return undefined;
  if (Array.isArray(node)) {
    for (const child of node) {
      const match = findVNode(child, matches);
      if (match) return match;
    }
    return undefined;
  }
  if (matches(node)) return node;
  return findVNode(node.children?.default?.() ?? node.children, matches);
}

const Table = { name: 'Table' };
const Button = { name: 'Button' };
const Loading = { name: 'ManagementListLoading' };
const EmptyStatus = { name: 'EmptyStatus' };
const PermissionNotice = { name: 'PermissionNotice' };
const directory = { path: '/folder', type: 'dir', size: '0' };
const files = Array.from({ length: 11 }, (_, i) => ({ path: `/file-${i}`, size: `${i + 1} KB` }));
const permission = loadTypeScript(new URL('../src/platform/http/permission.ts', import.meta.url));
const debounce = fn => Object.assign(fn, { cancel() {} });

function loadTaskPreview(getExplorerList) {
  let onUnmount;
  const component = loadTypeScript(new URL('../src/features/extraction/current/extract-task/task-create/preview-files.tsx', import.meta.url), {
    vue: { ...Vue, onBeforeUnmount: fn => { onUnmount = fn; } },
    'tdesign-vue-next': { Table, Button, Checkbox: {}, Radio: {}, RadioGroup: {}, Alert: {} },
    'lodash-es': { debounce },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/platform/http/permission': permission,
    '@/platform/services': { ServicesInstance: { extract: { getExplorerList } } },
    '@/shared/lib/util': { formatDate: String },
    '@/shared/ui/common/permission-notice.vue': PermissionNotice,
    '@/shared/ui/empty-status/index.vue': EmptyStatus,
    '@/shared/ui/loading/management-list-loading': Loading,
    '@/shared/composables/use-locale': { default: () => ({ t: text => text }), __esModule: true },
    './file-date-picker.tsx': {},
    './files-input.tsx': {},
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;

  const exposed = {};
  const events = [];
  const props = Vue.reactive({ availablePaths: [], downloadFiles: [files[0].path], fileOrPath: '/', ipList: [], ipSelectNewNameList: [] });
  const scope = Vue.effectScope();
  const render = scope.run(() => component.setup(props, {
    expose: values => Object.assign(exposed, values),
    emit: (...args) => events.push(args),
  }));
  const tableProps = () => findVNode(render(), node => node.type === Table).props;
  const emptyNode = () => findVNode(tableProps()['v-slots'].empty(), node => node.type === EmptyStatus);
  return {
    exposed, events, props, render, tableProps,
    empty: () => emptyNode()?.props,
    hasCustomEmpty: () => Boolean(emptyNode().children || emptyNode().props['v-slots']?.default),
    filter: value => findVNode(render(), node => node.props?.class === 'preview-file-filter-input').props.onChange(value),
    notice: () => findVNode(render(), node => node.type === PermissionNotice)?.props,
    loading: () => findVNode(render(), node => node.type === Loading).props.loading,
    changeHosts: () => { props.ipList = []; },
    dispose() {
      onUnmount();
      scope.stop();
    },
  };
}

function loadDownloadPreview(getExplorerList) {
  const file = new URL('../src/features/extraction/download/create/preview-files.vue', import.meta.url);
  const component = loadScriptSetup(file, {
    ServicesInstance: { extract: { getExplorerList } },
    useApplicationStore: () => ({}),
    parsePermissionFailure: permission.parsePermissionFailure,
    debounce, formatDate: String, EmptyStatus, PermissionNotice, ManagementListLoading: Loading,
  });
  const events = [];
  const vm = {
    ...component.data(),
    ipList: [], ipSelectNewNameList: [], fileOrPath: '/', downloadFiles: [files[0].path],
    $emit: (...args) => events.push(args),
    $t: text => text,
  };
  for (const [name, method] of Object.entries(component.methods)) vm[name] = method.bind(vm);
  for (const [name, get] of Object.entries(component.computed)) Object.defineProperty(vm, name, { get });
  vm.waitTableSelectionStable = async () => {};
  component.created.call(vm);
  component.watch.downloadFiles.handler.call(vm, vm.downloadFiles);

  const { descriptor } = parse(readFileSync(file, 'utf8'));
  const { code, errors } = compileTemplate({
    source: descriptor.template.content, filename: file.pathname, id: 'preview', compilerOptions: { mode: 'function' },
  });
  assert.deepEqual(errors, []);
  const render = new Function('Vue', code)({
    ...Vue,
    resolveComponent: name => ({
      't-table': Table, 'empty-status': EmptyStatus, 'management-list-loading': Loading, PermissionNotice,
    })[name] ?? name,
    resolveDirective: () => undefined,
  });
  const find = type => findVNode(render(vm, []), node => node.type === type);
  const emptyNode = () => findVNode(find(Table).children.empty(), node => node.type === EmptyStatus);
  return {
    exposed: vm, events,
    tableProps: () => find(Table).props,
    hasCustomEmpty: () => Boolean(emptyNode().children?.default),
    filter: vm.handleFilterChange,
    empty: () => {
      const props = emptyNode()?.props;
      return props && { ...props, emptyType: props['empty-type'], permissionFailure: props['permission-failure'] };
    },
    notice: () => find(PermissionNotice)?.props,
    loading: () => find(Loading).props.loading,
    changeHosts: () => component.watch.ipList.call(vm, []),
    dispose: () => component.beforeUnmount.call(vm),
  };
}

test('native extract preview preserves page selection, directory navigation, sorting and loading', async () => {
  const { exposed, events, props, render, tableProps, dispose } = loadTaskPreview(
    async ({ data }) => ({ data: data.path === directory.path ? [] : [directory, ...files] }),
  );
  try {
    const pending = exposed.handleClone({ ip_list: [], preview_directory: '/', file_path: props.downloadFiles });
    assert.equal(findVNode(render(), node => node.type === Loading).props.loading, true);
    await pending;
    assert.equal(findVNode(render(), node => node.type === Loading).props.loading, false);
    let table = tableProps();
    assert.deepEqual(table.columns.map(column => column.colKey), ['row-select', 'path', 'mtime', 'size', 'ip']);
    assert.equal(table.columns[0].disabled({ row: directory }), true);
    assert.equal(table.columns[0].disabled({ row: files[0] }), false);
    assert.equal(table.disableDataPage, true);
    assert.deepEqual(table.selectedRowKeys, [files[0].path]);
    assert.equal(table.data.length, 10);
    assert.equal(table.pagination.total, 12);

    table.onPageChange({ current: 2, pageSize: 10 });
    table = tableProps();
    assert.deepEqual(table.data.map(row => row.path), [files[9].path, files[10].path]);
    assert.deepEqual(table.selectedRowKeys, []);
    table.onSelectChange([files[10].path, directory.path]);
    assert.deepEqual(events.at(-1), ['update:downloadFiles', [files[0].path, files[10].path]]);

    const filter = findVNode(render(), node => node.props?.class === 'preview-file-filter-input');
    filter.props.onChange('file-0');
    assert.deepEqual(tableProps().selectedRowKeys, [files[0].path]);
    filter.props.onChange('');

    table.onSortChange({ sortBy: 'size', descending: true });
    table = tableProps();
    assert.equal(table.pagination.current, 1);
    assert.equal(table.data[0].path, files[10].path);
    assert.deepEqual(table.selectedRowKeys, [files[10].path]);
    table.onPageChange({ current: 2, pageSize: 20 });
    table = tableProps();
    assert.equal(table.pagination.current, 1);
    assert.deepEqual(table.selectedRowKeys, [files[10].path, files[0].path]);

    await table.columns[1].cell(null, { row: directory }).props.onClick();
    table = tableProps();
    assert.equal(table.pagination, undefined);
    assert.equal(table.firstFullRow, undefined);
    const empty = table['v-slots'].empty();
    assert.ok(findVNode(empty, node => node.type === EmptyStatus));
    findVNode(empty, node => node.type === Button).props.onClick();
    assert.equal(tableProps().pagination.total, 12);
  } finally {
    dispose();
  }
});

const denied = { code: 9900403, message: '策略中的执行人缺少权限' };
const clone = { ip_list: [], preview_directory: '/root', file_path: [files[0].path] };

for (const [name, load] of [['task', loadTaskPreview], ['download', loadDownloadPreview]]) {
  test(`${name} preview leaves the refresh and clear-filter controls available outside permission failures`, async t => {
    let count = 0;
    const preview = load(async () => {
      if (++count === 1) throw new Error('unavailable');
      return { data: [files[0]] };
    });
    t.after(preview.dispose);
    await preview.exposed.getExplorerList({});
    assert.equal(preview.empty().emptyType, '500');
    assert.equal(preview.hasCustomEmpty(), false);
    await preview.empty().onOperation('refresh');
    preview.filter('not-found');
    assert.equal(preview.tableProps().data.length, 0);
    assert.equal(preview.hasCustomEmpty(), false);
    await preview.empty().onOperation('clear-filter');
    assert.equal(preview.tableProps().data[0].path, files[0].path);
  });

  test(`${name} preview retries only the denied read and preserves directory history and selection`, async t => {
    const calls = [];
    let reject = true;
    const preview = load(async ({ data }, options) => {
      calls.push([data.path, options]);
      if (reject) throw denied;
      return { data: data.path === directory.path ? [] : [directory, files[0]] };
    });
    t.after(preview.dispose);
    const { exposed, empty, notice, events, tableProps } = preview;
    await exposed.handleClone(clone);
    assert.equal(empty().permissionFailure.subject, 'operator');
    assert.equal(notice(), undefined);
    assert.deepEqual(calls, [[clone.preview_directory, { permissionMode: 'local' }]]);

    reject = false;
    await empty().onOperation('refresh');
    assert.equal(calls[1][0], clone.preview_directory);
    assert.deepEqual(events.at(-1), ['update:downloadFiles', clone.file_path]);
    reject = true;
    const before = events.length;
    await exposed.getExplorerList(directory);
    assert.equal(calls.length, 3);
    assert.deepEqual(events.slice(before), [
      ['update:fileOrPath', directory.path], ['update:fileOrPath', clone.preview_directory],
    ]);
    assert.deepEqual(tableProps().data.map(row => row.path), [directory.path, files[0].path]);
    assert.deepEqual(tableProps().selectedRowKeys ?? tableProps()['selected-row-keys'], clone.file_path);
    assert.equal(notice().failure.subject, 'operator');
    const retry = notice().onRetry;
    reject = false;
    await retry();
    assert.equal(notice(), undefined);
    await retry();
    await exposed.getExplorerList({ path: '../' });
    assert.equal(calls.length, 4);
    assert.equal(calls[3][0], directory.path);
    assert.ok(calls.every(([, options]) => options.permissionMode === 'local'));
    assert.equal(tableProps().data.length, 2);
    assert.deepEqual(events.at(-1), ['update:fileOrPath', clone.preview_directory]);
  });

  test(`${name} preview isolates ordinary errors, empty results, late reads and unmount`, async t => {
    const pending = [];
    const preview = load(() => {
      const request = Promise.withResolvers();
      pending.push(request);
      return request.promise;
    });
    const { exposed, empty, loading, events } = preview;
    const old = exposed.handleClone(clone);
    const current = exposed.getExplorerList({});
    pending[0].reject(denied);
    await old;
    assert.equal(loading(), true);
    pending[1].reject(new Error('unavailable'));
    await current;
    assert.equal(empty().emptyType, '500');
    assert.equal(empty().permissionFailure, undefined);
    const refresh = empty().onOperation('refresh');
    pending[2].resolve({ data: [] });
    await refresh;
    assert.equal(empty().emptyType, 'search-empty');
    assert.equal(empty().permissionFailure, undefined);

    const changed = exposed.getExplorerList({});
    preview.changeHosts();
    await Vue.nextTick();
    pending[3].reject(denied);
    await changed;
    assert.equal(loading(), false);
    assert.equal(empty().permissionFailure, undefined);
    const last = exposed.handleClone(clone);
    preview.dispose();
    const count = events.length;
    pending[4].resolve({ data: [files[0]] });
    await last;
    assert.equal(events.length, count);
    assert.deepEqual(preview.tableProps().data, []);
  });
}
