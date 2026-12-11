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
const sourceFile = new URL('../../web-v2/src/views/retrieve-v2/result-comp/update/table-sort.vue', import.meta.url);
const nativeFile = new URL('../src/features/retrieval/workbench/result-comp/update/table-sort.vue', import.meta.url);
function fixture(file, initData) {
  let seq = 0;
  const store = {
    state: {
      storage: { direction: 'start' },
      globals: { fieldTypeMap: { keyword: { color: '#fff', textColor: '#000', icon: 'keyword' } } },
    },
    getters: {
      filteredFieldList: [
        { field_name: 'time', field_type: 'date', es_doc_values: true },
        { field_name: 'host', field_type: 'keyword', es_doc_values: true },
        { field_name: 'virtual', field_type: '__virtual__', es_doc_values: true },
        { field_name: 'flat', field_type: 'flattened', es_doc_values: true },
        { field_name: 'raw', field_type: 'text', es_doc_values: false },
      ],
    },
  };
  const component = loadScriptSetup(file, {
    useStore: () => store,
    useLocale: () => ({ $t: text => text }),
    random: () => String(++seq),
    BK_LOG_STORAGE: { TEXT_ELLIPSIS_DIR: 'direction' },
    structuredClone,
    toWorkerMessage,
  });
  const scope = effectScope();
  const vm = scope.run(() => component.setup({ initData, shouldRefresh: false }, { expose() {} }));
  return { vm, stop: () => scope.stop() };
}
test('native sorting keeps V2 field exclusions, duplicate disabling and sort ordering', () => {
  const input = [
    ['time', 'desc'],
    ['host', 'asc'],
  ];
  const source = fixture(sourceFile, input);
  const target = fixture(nativeFile, input);
  try {
    assert.deepEqual(target.vm.shadowSort.value, source.vm.shadowSort.value);
    assert.deepEqual(target.vm.selectList.value, source.vm.selectList.value);
    assert.deepEqual(
      target.vm.selectList.value.map(x => x.field_name),
      ['time', 'host'],
    );
    for (const f of [source, target]) {
      f.vm.sortList.value.reverse();
      f.vm.addTableItem();
      f.vm.deleteTableItem(f.vm.sortList.value[0].key);
    }
    assert.deepEqual(target.vm.shadowSort.value, source.vm.shadowSort.value);
  } finally {
    source.stop();
    target.stop();
  }
});
test('native sorting clones reactive initial props without mutating the caller', () => {
  const input = reactive([['time', 'desc']]);
  const target = fixture(nativeFile, input);
  try {
    target.vm.sortList.value[0].sorts[1] = 'asc';
    assert.equal(input[0][1], 'desc');
    assert.deepEqual(target.vm.shadowSort.value, [['time', 'asc']]);
  } finally {
    target.stop();
  }
});
