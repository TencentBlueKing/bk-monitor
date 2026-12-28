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
import ts from 'typescript';
import * as vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const file = new URL('../src/features/client-logs/management/collection-deploy/index.tsx', import.meta.url);
const task = { id: 1, task_id: 'task', task_name: 'fixture', status: 4, status_name: 'completed' };
const running = { ...task, status: 1, status_name: 'running' };
const listRequest = (query = {}) => ['collect/getTaskLogList', { query: { bk_biz_id: '1', page: 1, pagesize: 10, ...query } }];
const creatorsRequest = ['collect/getUsernameList', { query: { bk_biz_id: '1' } }];

function fixture(props = {}) {
  const calls = [];
  const events = [];
  const lifecycle = {};
  const listeners = new Map();
  const state = { rows: [task] };
  const request = async (id, ...args) => {
    calls.push([id, ...structuredClone(args)]);
    if (id === 'collect/getUsernameList') return { data: ['fixture-user'] };
    if (state.error) throw state.error;
    return { data: { total: state.rows.length, list: structuredClone(state.rows) } };
  };
  const store = {
    storage: { biz: '1' }, spaceUid: 'fixture-space',
    async getApplyData(payload) {
      calls.push(['apply', payload]);
      return { data: { apply_url: '/apply' } };
    },
    updateState: data => calls.push(['update', data]),
  };
  const tenantManager = {
    async batchGetUserDisplayInfo(users) {
      calls.push(['display', users]);
      return new Map([['fixture-user', { display_name: 'Fixture User' }]]);
    },
    on: (name, handler) => listeners.set(name, handler),
    off(name, handler) {
      assert.equal(handler, listeners.get(name));
      listeners.delete(name);
    },
  };
  const dependencies = {
    vue: {
      ...vue,
      onMounted: cb => { lifecycle.mount = cb; },
      onBeforeUnmount: cb => { lifecycle.unmount = cb; },
    },
    'tdesign-vue-next': { Button: 'fixture-button' },
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: { BK_BIZ_ID: 'biz' } },
    '@/platform/services': { ServicesInstance: createServiceFixture(request) },
    '@/shared/composables/use-locale': { t: key => key },
    '@/shared/composables/use-utils': () => ({ formatResponseListTimeZoneString: rows => rows }),
    '../../../../shared/lib/authority-map': loadTypeScript(new URL('../src/shared/lib/authority-map.ts', import.meta.url)),
    '@/features/retrieval/core/tenant-manager': { tenantManager },
    './types': loadTypeScript(new URL('./types.ts', file)),
    './collection-table': 'fixture-table',
    '../collection-slider/index': 'fixture-slider',
  };
  const component = loadTypeScript(file, dependencies, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;
  const render = component.setup({
    indexSetId: '2', isAllowedCreate: true, isAllowedDownload: true,
    paginationConfig: { limit: 10, limitList: [10, 20] }, ...props,
  }, { emit: (...args) => events.push(args) });
  function find(type, node = render()) {
    if (node.type === type) return node.props;
    if (Array.isArray(node.children)) {
      for (const child of node.children) {
        if (!vue.isVNode(child)) continue;
        const result = find(type, child);
        if (result) return result;
      }
    }
  }
  return {
    calls, events, lifecycle, listeners, state,
    table: () => find('fixture-table'), slider: () => find('fixture-slider'), button: () => find('fixture-button'),
  };
}

test('client tasks load creator labels, debounce filters, preserve paging and open clone/view sliders', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const { lifecycle, calls, events, listeners, table, slider, button } = fixture();
  async function checkList(query) {
    await setImmediate();
    assert.deepEqual(calls.splice(0), [listRequest(query), creatorsRequest, ['display', ['fixture-user']]]);
    assert.deepEqual(events.splice(0), [['update-total', 1]]);
    assert.equal(table().loading, false);
    assert.equal(table().hasListError, false);
  }
  lifecycle.mount();
  assert.equal(table().loading, true);
  assert.equal(button().disabled, true);
  await checkList();
  assert.deepEqual(table().data, [task]);
  assert.equal(table().indexSetId, '2');
  assert.equal(table().isAllowedDownload, true);
  assert.deepEqual(table().pagination, { current: 1, count: 1, limit: 10, limitList: [10, 20] });
  assert.deepEqual(table().createdBys, [{ text: 'Fixture User', value: 'fixture-user' }]);
  listeners.get('userInfoUpdated')({ userInfo: new Map([['fixture-user', { display_name: 'Updated' }]]) });
  assert.deepEqual(table().createdBys, [{ text: 'Updated', value: 'fixture-user' }]);
  assert.equal(table().hasFilter, false);
  t.mock.timers.tick(30000);
  assert.deepEqual(calls, []);
  table().onFilterChange({ status: [1] });
  table().onFilterChange({ status: [4], created_by: ['fixture-user'] });
  t.mock.timers.tick(299);
  assert.deepEqual(calls, []);
  t.mock.timers.tick(1);
  await checkList({ status: 4, created_by: 'fixture-user' });
  assert.equal(table().hasFilter, true);
  table().onPageChange(2);
  await checkList({ status: 4, created_by: 'fixture-user', page: 2 });
  assert.equal(table().pagination.current, 2);
  table().onCloneTask(table().data[0]);
  assert.equal(slider().showSlider, true);
  assert.equal(slider().operateType, 'clone');
  assert.deepEqual(slider().logData, task);
  slider().onCancelSlider();
  assert.equal(slider().showSlider, false);
  assert.equal(slider().logData, undefined);
  assert.equal(slider().operateType, 'create');
  table().onViewTask(table().data[0]);
  assert.equal(slider().showSlider, true);
  assert.equal(slider().operateType, 'view');
  assert.deepEqual(slider().logData, task);
  table().onFilterChange({ status: [], created_by: [] });
  t.mock.timers.tick(300);
  await checkList();
  assert.equal(table().hasFilter, false);
  assert.equal(table().pagination.current, 1);
  lifecycle.unmount();
  assert.equal(listeners.size, 0);
});

test('running tasks poll every 30 seconds only without status filters and release the timer and listener', async t => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const cancel = t.mock.method(globalThis, 'clearTimeout');
  const { lifecycle, calls, events, listeners, table, state } = fixture();
  state.rows = [running];
  lifecycle.mount();
  await setImmediate();
  table().onFilterChange({ status: [1] });
  t.mock.timers.tick(300);
  await setImmediate();
  t.mock.timers.tick(30000);
  assert.deepEqual(calls.splice(0), [
    listRequest(), creatorsRequest, ['display', ['fixture-user']],
    listRequest({ status: 1 }), creatorsRequest, ['display', ['fixture-user']],
  ]);
  table().onFilterChange({ status: [], created_by: [] });
  t.mock.timers.tick(300);
  await setImmediate();
  assert.deepEqual(calls.splice(0), [listRequest(), creatorsRequest, ['display', ['fixture-user']]]);
  state.rows = [{ ...running, status: 2, status_name: 'stopped', task_name: 'ignored' }];
  t.mock.timers.tick(29999);
  assert.deepEqual(calls, []);
  t.mock.timers.tick(1);
  await setImmediate();
  assert.deepEqual(calls.splice(0), [[...listRequest(), { permissionMode: 'silent' }]]);
  assert.deepEqual(table().data, [{ ...task, status: 2, status_name: 'stopped' }]);
  assert.deepEqual(events, [['update-total', 1], ['update-total', 1], ['update-total', 1]]);
  const beforeUnmount = cancel.mock.callCount();
  lifecycle.unmount();
  assert.equal(cancel.mock.callCount(), beforeUnmount + 1);
  assert.equal(listeners.size, 0);
  t.mock.timers.tick(30000);
  assert.deepEqual(calls, []);
});

test('client task creation requests space access when denied and refreshes after a successful create', async () => {
  const denied = fixture({ isAllowedCreate: false, isAllowedDownload: false });
  await denied.button().onClick();
  assert.equal(denied.table().isAllowedDownload, false);
  assert.equal(denied.slider().showSlider, false);
  assert.deepEqual(denied.calls, [
    ['apply', { action_ids: ['create_client_log_task'], resources: [{ type: 'space', id: 'fixture-space' }] }],
    ['update', { authDialogData: { apply_url: '/apply' } }],
  ]);
  const { button, slider, events, calls } = fixture();
  await button().onClick();
  assert.equal(slider().showSlider, true);
  assert.equal(slider().operateType, 'create');
  assert.equal(slider().logData, undefined);
  slider().onUpdatedTable();
  assert.equal(slider().showSlider, false);
  await setImmediate();
  assert.deepEqual(calls, [listRequest(), creatorsRequest, ['display', ['fixture-user']]]);
  assert.deepEqual(events, [['update-total', 1]]);
});

test('client list failure resets loading and retry clears the error and emits the new total', async t => {
  const { lifecycle, table, state, events, calls } = fixture();
  const warn = t.mock.method(console, 'warn', () => {});
  state.error = new Error('list unavailable');
  lifecycle.mount();
  await setImmediate();
  assert.equal(warn.mock.calls[0].arguments[1], state.error);
  assert.equal(table().hasListError, true);
  assert.equal(table().loading, false);
  assert.deepEqual(events, []);
  assert.deepEqual(calls.splice(0), [listRequest()]);
  state.error = undefined;
  state.rows = [];
  await table().onRetry();
  await setImmediate();
  assert.equal(table().hasListError, false);
  assert.equal(table().loading, false);
  assert.deepEqual(table().data, []);
  assert.deepEqual(calls, [listRequest(), creatorsRequest, ['display', ['fixture-user']]]);
  assert.deepEqual(events, [['update-total', 0]]);
  lifecycle.unmount();
});
