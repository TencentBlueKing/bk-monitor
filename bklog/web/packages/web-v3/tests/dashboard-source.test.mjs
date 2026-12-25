/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { nextTick, effectScope } from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const { filterWithPinyin } = loadTypeScript(
  new URL('../src/platform/compat/tdesign/select-filter.ts', import.meta.url),
);
const nativeFile = new URL(
  '../src/features/retrieval/workbench/search-result-tab/components/dashboard-dialog.vue',
  import.meta.url,
);

function fixture(t, searchType = 0, response = { result: false }) {
  const calls = [];
  const events = [];
  const opens = [];
  const messages = [];
  const store = {
    bkBizId: 1,
    indexItem: { ids: ['2'] },
    storage: { searchType },
    retrieveParams: { addition: [{ field: 'log', operator: '=', value: ['ERROR'] }], keyword: 'level:ERROR' },
  };
  const component = loadScriptSetup(nativeFile, {
    useApplicationStore: () => store,
    useLocale: () => ({ t: text => text }),
    BK_LOG_STORAGE: { SEARCH_TYPE: 'searchType' },
    MessagePlugin: message => messages.push(message),
    window: { MONITOR_URL: 'https://monitor.example', open: (...args) => opens.push(args) },
    ServicesInstance: createServiceFixture(async (...args) => {
      calls.push(args);
      return args[0] === 'retrieve/generateQueryString' ? { data: { querystring: 'compiled-query' } } : response;
    }),
  });
  const scope = effectScope();
  t.after(() => scope.stop());
  const vm = scope.run(() => component.setup({ isShow: false }, { expose() {}, emit: (...args) => events.push(args) }));
  return { vm, calls, events, opens, messages };
}

async function fillForm(vm) {
  vm.visible.value = true;
  vm.directoryRawData.value = [
    { id: 7, title: 'test-folder', dashboards: [{ id: 8, title: 'test-dashboard', uid: 'test-uid' }] },
  ];
  vm.formData.value.dashboard = 'old';
  vm.formData.value.directory = 'folder_7';
  await nextTick();
  assert.equal(vm.formData.value.dashboard, '');
  vm.formData.value.dashboard = '8';
  vm.formData.value.chartName = 'test-chart';
}

const compileQuery = [
  'retrieve/generateQueryString',
  { data: { addition: [{ field: 'log', operator: '=', value: ['ERROR'] }] } },
];
const saveChart = query => [
  'dashboard/saveToDashboard',
  {
    data: {
      panel_name: 'test-chart',
      query_string: query,
      index_set_id: 2,
      dashboard_uids: ['test-uid'],
      bk_biz_id: 1,
    },
  },
];
for (const [mode, searchType, expected] of [
  ['UI', 0, [compileQuery, saveChart('compiled-query')]],
  ['SQL', 1, [saveChart('level:ERROR')]],
]) {
  test(`dashboard submits the ${mode} query and stays open when saving fails`, async t => {
    const { vm, calls, events, opens, messages } = fixture(t, searchType);
    await fillForm(vm);
    vm.formRef.value = { validate: async () => true };
    await vm.handleSubmit();
    assert.deepEqual(calls, expected);
    assert.equal(vm.basicLoading.value, false);
    assert.equal(vm.visible.value, true);
    assert.deepEqual(vm.formData.value, { directory: 'folder_7', dashboard: '8', chartName: 'test-chart' });
    assert.deepEqual(messages, [{ theme: 'error', content: '添加到仪表盘保存失败' }]);
    assert.deepEqual(events, []);
    assert.deepEqual(opens, []);
  });
}

test('successful save clears validation, closes the dialog and opens the returned dashboard', async t => {
  const { vm, calls, events, opens, messages } = fixture(t, 0, { result: true, data: [{ url: '/chart' }] });
  await fillForm(vm);
  let cleared = 0;
  vm.formRef.value = { validate: async () => true, clearValidate: () => cleared++ };
  await vm.handleSubmit();
  assert.deepEqual(calls, [compileQuery, saveChart('compiled-query')]);
  assert.equal(cleared, 1);
  assert.equal(vm.basicLoading.value, false);
  assert.equal(vm.visible.value, false);
  assert.deepEqual(events, [['update:isShow', false]]);
  assert.deepEqual(messages, [{ theme: 'success', content: '添加到仪表盘保存成功' }]);
  assert.deepEqual(opens, [['https://monitor.example/?bizId=1#/chart', '_blank', 'noopener,noreferrer']]);
});

test('native dashboard validation error object prevents directory/query/save requests', async t => {
  const { vm, calls, opens, events, messages } = fixture(t);
  vm.formRef.value = { validate: async () => ({ chartName: [{ result: false }] }) };
  await vm.handleSubmit();
  assert.deepEqual(calls, []);
  assert.equal(vm.basicLoading.value, false);
  assert.deepEqual(opens, []);
  assert.deepEqual(events, []);
  assert.deepEqual(messages, []);
});

for (const [type, data] of [
  ['directory', { title: 'folder', type: 'folder', bk_biz_id: 1 }],
  ['dashboard', { title: 'dashboard', type: 'dashboard', folderId: '7', bk_biz_id: 1 }],
]) {
  test(`inline ${type} trims its title, prevents duplicate submits and cleans up after failure`, async t => {
    const { vm, calls, messages } = fixture(t);
    vm.formData.value.directory = 'folder_7';
    await nextTick();
    vm.newDirectoryName.value = ' folder ';
    vm.newDashboardName.value = ' dashboard ';
    vm.isCreatingDirectory.value = true;
    vm.isCreatingDashboard.value = true;
    const pending = vm.saveItem(type);
    assert.equal(vm.isSaving.value, true);
    assert.equal(vm.basicLoading.value, true);
    await Promise.all([pending, vm.saveItem(type)]);
    assert.deepEqual(calls, [['dashboard/createDashboardDirectory', { data }]]);
    assert.equal(vm.isSaving.value, false);
    assert.equal(vm.basicLoading.value, false);
    assert.equal(vm.isCreatingDirectory.value, type !== 'directory');
    assert.equal(vm.isCreatingDashboard.value, type !== 'dashboard');
    assert.equal(vm.newDirectoryName.value, type === 'directory' ? '' : ' folder ');
    assert.equal(vm.newDashboardName.value, type === 'dashboard' ? '' : ' dashboard ');
    assert.deepEqual(vm.directoryRawData.value, []);
    assert.deepEqual(messages, []);
  });
}

test('inline creation selects the new folder and clears the previous dashboard', async t => {
  const { vm, messages } = fixture(t, 0, { result: true, data: { id: 9, title: 'new' } });
  await fillForm(vm);
  vm.startCreateDirectory();
  vm.newDirectoryName.value = 'new';
  await vm.saveItem('directory');
  await nextTick();
  assert.deepEqual(vm.directoryRawData.value[1], { id: 9, title: 'new', dashboards: [] });
  assert.equal(vm.formData.value.directory, 'folder_9');
  assert.equal(vm.formData.value.dashboard, '');
  assert.deepEqual(messages, [{ theme: 'success', content: '目录创建成功' }]);
});

test('inline creation selects the new dashboard using its UID when the numeric ID is absent', async t => {
  const { vm, messages } = fixture(t, 0, { result: true, data: { uid: 'new-uid' } });
  await fillForm(vm);
  vm.startCreateDashboard();
  vm.newDashboardName.value = ' new ';
  await vm.saveItem('dashboard');
  assert.deepEqual(vm.directoryRawData.value[0].dashboards[1], { id: 'new-uid', title: 'new', uid: 'new-uid' });
  assert.equal(vm.formData.value.dashboard, 'new-uid');
  assert.deepEqual(messages, [{ theme: 'success', content: '仪表盘创建成功' }]);
});
test('native select filtering preserves case-insensitive, full pinyin, initials and empty-query searches', () => {
  const option = { label: '日志 API' };
  for (const q of ['日志', 'RiZhi', 'rz', 'api', '  ', 'rizhi api']) assert.equal(filterWithPinyin(q, option), true, q);
  assert.equal(filterWithPinyin('unknown', option), false);
});
