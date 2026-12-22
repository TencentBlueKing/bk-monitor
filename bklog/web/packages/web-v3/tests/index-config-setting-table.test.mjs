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
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = new URL('../src/shared/global/setting-table.vue', import.meta.url);
const { descriptor } = parse(readFileSync(source, 'utf8'));
const dependencies = {
  pinia: { mapState: () => ({}) },
  '@/shared/lib/clone-reactive-data': loadTypeScript(new URL('../src/shared/lib/clone-reactive-data.ts', import.meta.url), {
    vue: Vue,
  }),
};
const exports = {};
new Function('exports', 'require', ts.transpile(descriptor.script.content, {
  module: ts.ModuleKind.CommonJS,
  target: ts.ScriptTarget.ES2022,
}))(exports, id => dependencies[id] ?? {});

function createTable() {
  const { methods, computed } = exports.default;
  const table = Vue.reactive({
    ...methods,
    $t: key => key,
    $emit() {},
    $refs: {},
    $nextTick: Vue.nextTick,
    globalsData: { field_built_in: [] },
    extractMethod: 'bk_log_json',
    keyword: '',
    builtFieldVisible: false,
    builtFields: [{ field_index: 6, field_name: 'system', is_built_in: true }],
    formData: {
      tableList: [
        { field_index: 1, field_name: 'alpha', field_type: 'string', alias_name: 'title' },
        { field_index: 3, field_name: 'beta', field_type: 'object', children: [{ field_index: 7, field_name: 'child' }] },
      ],
    },
  });
  for (const key of ['tableList', 'tableAllList', 'changeTableList']) {
    Object.defineProperty(table, key, { get: computed[key] });
  }
  return table;
}

test('index config keeps the full draft across filtering, expanding and appending', async () => {
  const table = createTable();
  table.builtFieldVisible = true;
  table.expandObject(table.tableList[1], true);
  table.keyword = 'CHILD';
  assert.deepEqual(table.changeTableList.map(row => row.field_name), ['child']);
  const before = table.getData();
  assert.deepEqual(before.map(row => row.field_name), ['alpha', 'beta']);
  table.tableList[0].alias_name = 'edited';
  await table.appendField({ field_name: 'added' });
  assert.equal(table.keyword, '');
  assert.equal(before[0].alias_name, 'title');
  assert.equal(table.tableList[0].alias_name, 'edited');
  assert.deepEqual(table.getData().map(row => row.field_index), [1, 3, 8]);
  assert.equal(table.getAllData().length, 5);
  table.expandObject(table.tableList[1], false);
  assert.equal(table.getAllData().length, 5);
});

test('editing an alias keeps the row mounted and validation reveals hidden errors', async () => {
  const table = createTable();
  table.keyword = 'TITLE';
  const [row] = table.changeTableList;
  assert.equal(row, table.tableList[0]);
  table.editingAliasRow = row;
  row.alias_name = '';
  assert.equal(table.aliasShow(row), false);
  assert.equal(table.changeTableList[0], row);
  row.alias_name = 'alpha';
  table.handleAliasBlur(row);
  assert.equal(table.keyword, '');
  assert.ok(row.fieldErr);
  table.keyword = 'beta';
  await assert.rejects(Promise.all(table.validateFieldTable()));
  assert.ok(row.fieldErr);
  assert.equal(table.keyword, '');
  row.alias_name = 'valid';
  await Promise.all(table.validateFieldTable());
  assert.equal(row.fieldErr, '');
  assert.equal('fieldErr' in table.getData()[0], false);
});
