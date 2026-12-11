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
import { computed, ref, nextTick, watch, effectScope } from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { filterWithPinyin } = loadTypeScript(new URL('../src/platform/compat/tdesign/select-filter.ts', import.meta.url));
const sourceFile = new URL(
  '../../web-v2/src/views/retrieve-v2/search-result-tab/components/dashboard-dialog.vue',
  import.meta.url,
);
const nativeFile = new URL(
  '../src/features/retrieval/workbench/search-result-tab/components/dashboard-dialog.vue',
  import.meta.url,
);
const clone = value => JSON.parse(JSON.stringify(value));
function fixture(file, searchType = 0) {
  const calls = [];
  const events = [];
  const opens = [];
  const store = {
    state: { bkBizId: 99, indexItem: { ids: ['900103'] }, storage: { searchType } },
    getters: {
      retrieveParams: { addition: [{ field: 'log', operator: '=', value: ['ERROR'] }], keyword: 'level:ERROR' },
    },
  };
  const component = loadScriptSetup(file, {
    ref,
    computed,
    watch,
    useStore: () => store,
    useLocale: () => ({ t: text => text }),
    BK_LOG_STORAGE: { SEARCH_TYPE: 'searchType' },
    bkMessage() {},
    MessagePlugin() {},
    window: { MONITOR_URL: 'https://monitor.example', open: (...args) => opens.push(args) },
    $http: {
      request: async (...args) => {
        calls.push(clone(args));
        return args[0] === 'retrieve/generateQueryString'
          ? { data: { querystring: 'compiled-query' } }
          : { result: false };
      },
    },
  });
  const scope = effectScope();
  const vm = scope.run(() => component.setup({ isShow: false }, { expose() {}, emit: (...args) => events.push(args) }));
  return { vm, calls, events, opens, stop: () => scope.stop() };
}
for (const searchType of [0, 1])
  test(`dashboard save retains V2 compiled/UI or SQL request sequence (${searchType})`, async () => {
    const source = fixture(sourceFile, searchType);
    const target = fixture(nativeFile, searchType);
    try {
      for (const f of [source, target]) {
        f.vm.directoryRawData.value = [
          { id: 7, title: 'test-folder', dashboards: [{ id: 8, title: 'test-dashboard', uid: 'test-uid' }] },
        ];
        f.vm.formData.value.directory = 'folder_7';
        await nextTick();
        f.vm.formData.value.dashboard = '8';
        f.vm.formData.value.chartName = 'test-chart';
        f.vm.formRef.value = { validate: async () => true };
        await f.vm.handleSubmit();
      }
      assert.deepEqual(target.calls, source.calls);
      assert.equal(target.calls.at(-1)[0], 'dashboard/saveToDashboard');
      assert.deepEqual(target.calls.at(-1)[1].data.dashboard_uids, ['test-uid']);
    } finally {
      source.stop();
      target.stop();
    }
  });
test('native dashboard validation error object prevents directory/query/save requests', async () => {
  const f = fixture(nativeFile);
  try {
    f.vm.formRef.value = { validate: async () => ({ chartName: [{ result: false }] }) };
    await f.vm.handleSubmit();
    assert.deepEqual(f.calls, []);
    assert.equal(f.vm.basicLoading.value, false);
  } finally {
    f.stop();
  }
});
for (const type of ['directory', 'dashboard'])
  test(`dashboard inline ${type} creation preserves V2 payload and cleanup`, async () => {
    const source = fixture(sourceFile);
    const target = fixture(nativeFile);
    try {
      for (const f of [source, target]) {
        f.vm.formData.value.directory = 'folder_7';
        await nextTick();
        f.vm.newDirectoryName.value = ' folder ';
        f.vm.newDashboardName.value = ' dashboard ';
        f.vm.isCreatingDirectory.value = true;
        f.vm.isCreatingDashboard.value = true;
        await f.vm.saveItem(type);
      }
      assert.deepEqual(target.calls, source.calls);
      assert.equal(target.calls[0][0], 'dashboard/createDashboardDirectory');
      assert.equal(target.vm.isSaving.value, false);
      assert.equal(target.vm.basicLoading.value, false);
      assert.equal((type === 'directory' ? target.vm.newDirectoryName : target.vm.newDashboardName).value, '');
    } finally {
      source.stop();
      target.stop();
    }
  });
test('native select filtering preserves case-insensitive, full pinyin, initials and empty-query searches', () => {
  const option = { label: '日志 API' };
  for (const q of ['日志', 'RiZhi', 'rz', 'api', '  ', 'rizhi api']) assert.equal(filterWithPinyin(q, option), true, q);
  assert.equal(filterWithPinyin('unknown', option), false);
});
