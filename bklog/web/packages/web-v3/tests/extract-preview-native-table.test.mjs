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
import test from 'node:test';
import ts from 'typescript';
import * as Vue from 'vue';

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

test('native extract preview preserves page selection, directory navigation, sorting and loading', async () => {
  const Table = { name: 'Table' };
  const Button = { name: 'Button' };
  const Loading = { name: 'ManagementListLoading' };
  const EmptyStatus = { name: 'EmptyStatus' };
  const directory = { path: '/folder', type: 'dir', size: '0' };
  const files = Array.from({ length: 11 }, (_, i) => ({ path: `/file-${i}`, size: `${i + 1} KB` }));
  let onUnmount;
  const component = loadTypeScript(new URL('../src/features/extraction/current/extract-task/task-create/preview-files.tsx', import.meta.url), {
    vue: { ...Vue, onBeforeUnmount: fn => { onUnmount = fn; } },
    'tdesign-vue-next': { Table, Button, Checkbox: {}, Radio: {}, RadioGroup: {}, Alert: {} },
    'lodash-es': { debounce: fn => Object.assign(fn, { cancel() {} }) },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/platform/services': { ServicesInstance: {
      extract: { getExplorerList: async ({ data }) => ({ data: data.path === directory.path ? [] : [directory, ...files] }) },
    } },
    '@/shared/lib/util': { formatDate: String },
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
    onUnmount();
    scope.stop();
  }
});
