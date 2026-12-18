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
import { reactive, effectScope } from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { toWorkerMessage } = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url));
const nativeFile = new URL('../src/features/retrieval/workbench/result-comp/update/table-sort.vue', import.meta.url);

function fixture(t, initData) {
  let seq = 0;
  const store = {
    storage: { direction: 'start' },
    filteredFieldList: [
      { field_name: 'time', field_type: 'date', es_doc_values: true },
      { field_name: 'host', field_type: 'keyword', es_doc_values: true },
      { field_name: 'virtual', field_type: '__virtual__', es_doc_values: true },
      { field_name: 'flat', field_type: 'flattened', es_doc_values: true },
      { field_name: 'raw', field_type: 'text', es_doc_values: false },
    ],
  };
  const component = loadScriptSetup(nativeFile, {
    useApplicationStore: () => store,
    useLocale: () => ({ $t: text => text }),
    random: () => String(++seq),
    BK_LOG_STORAGE: { TEXT_ELLIPSIS_DIR: 'direction' },
    structuredClone,
    toWorkerMessage,
  });
  const scope = effectScope();
  t.after(() => scope.stop());
  return scope.run(() => component.setup({ initData, shouldRefresh: false }, { expose() {} }));
}

test('sorting excludes unsupported fields, disables duplicates and preserves reordered complete pairs', t => {
  const input = [
    ['time', 'desc'],
    ['host', 'asc'],
  ];
  const vm = fixture(t, input);
  const time = { field_name: 'time', field_type: 'date', es_doc_values: true, disabled: true };
  const host = { field_name: 'host', field_type: 'keyword', es_doc_values: true, disabled: true };
  assert.deepEqual(vm.shadowSort.value, [['time', 'desc'], ['host', 'asc']]);
  assert.deepEqual(vm.selectList.value, [time, host]);

  vm.sortList.value.reverse();
  assert.deepEqual(vm.shadowSort.value, [['host', 'asc'], ['time', 'desc']]);
  vm.addTableItem();
  assert.deepEqual(vm.sortList.value[2].sorts, ['', '']);
  assert.deepEqual(vm.shadowSort.value, [['host', 'asc'], ['time', 'desc']]);
  vm.deleteTableItem(vm.sortList.value[0].key);
  assert.deepEqual(vm.shadowSort.value, [['time', 'desc']]);
  assert.deepEqual(vm.selectList.value, [time, { ...host, disabled: false }]);
  assert.deepEqual(input, [['time', 'desc'], ['host', 'asc']]);
});

test('incomplete rows and cleared selects never reserve a sort field', t => {
  const vm = fixture(t, []);
  const row = vm.sortList.value[0].sorts;
  vm.updateSortValue(row, 0, 'host');
  assert.deepEqual(vm.shadowSort.value, []);
  assert.equal(vm.selectList.value[1].disabled, false);
  vm.updateSortValue(row, 1, 'asc');
  assert.deepEqual(vm.shadowSort.value, [['host', 'asc']]);
  assert.equal(vm.selectList.value[1].disabled, true);
  vm.updateSortValue(row, 0, undefined);
  assert.deepEqual(row, ['', 'asc']);
  assert.deepEqual(vm.shadowSort.value, []);
  assert.equal(vm.selectList.value[1].disabled, false);
});

test('native sorting clones reactive initial props without mutating the caller', t => {
  const input = reactive([['time', 'desc']]);
  const vm = fixture(t, input);
  vm.sortList.value[0].sorts[1] = 'asc';
  assert.equal(input[0][1], 'desc');
  assert.deepEqual(vm.shadowSort.value, [['time', 'asc']]);
});
