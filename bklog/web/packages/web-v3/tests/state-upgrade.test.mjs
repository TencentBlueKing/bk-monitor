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
import ts from 'typescript';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { reactive, effect, stop, toRaw } from 'vue';
import { createPinia } from 'pinia';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { useCollectionStore } = loadTypeScript(
  new URL('../src/app/state/domains/collection-store.ts', import.meta.url),
  { '../pinia': { resolveApplicationPinia: (p) => p } },
);

function loadMutations() {
  const url = new URL('../src/app/state/mutations/index.js', import.meta.url);
  const { outputText } = ts.transpileModule(readFileSync(url, 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const effects = [];
  // Snapshot each write before the next mutation changes the same reactive object.
  const record = (name) => async (...args) => {
    effects.push([name, ...structuredClone(args.map(toRaw))]);
  };
  const storeCacheService = {
    setLocalStorageMirror: record('setLocalStorageMirror'),
    setApiCache: record('setApiCache'),
  };
  const context = {
    exports: {},
    console,
    require(id) {
      if (id === '@/platform/persistence/index') return { storeCacheService };
      if (id === '../default-values.ts') return { BkLogGlobalStorageKey: 'GLOBAL' };
      return {};
    },
    localStorage: { setItem: (...args) => effects.push(['localStorage', ...args]) },
  };
  vm.runInNewContext(outputText, context, { filename: fileURLToPath(url) });
  return { mutations: context.exports, effects };
}

test('native mutations persist storage and API errors while Vue tracks added and deleted keys', (t) => {
  const { mutations, effects } = loadMutations();
  const state = reactive({ aiMode: {}, storage: {}, apiErrorInfo: {} });
  const errorChanges = [];
  const runner = effect(() => {
    errorChanges.push(state.apiErrorInfo.search);
  });
  t.after(() => stop(runner));

  mutations.updateAiMode(state, { enabled: true });
  assert.deepEqual(state, { aiMode: { enabled: true }, storage: {}, apiErrorInfo: {} });
  assert.deepEqual(effects, []);

  mutations.updateStorage(state, { width: 240 });
  const stored = { aiMode: { enabled: true }, storage: { width: 240 }, apiErrorInfo: {} };
  const writes = [
    ['localStorage', 'GLOBAL', '{"width":240}'],
    ['setLocalStorageMirror', 'GLOBAL', { width: 240 }],
  ];
  assert.deepEqual(state, stored);
  assert.deepEqual(effects, writes);

  mutations.updateApiError(state, { apiName: 'search', errorMessage: 'failed' });
  assert.deepEqual(state, { ...stored, apiErrorInfo: { search: 'failed' } });
  assert.deepEqual(errorChanges, [undefined, 'failed']);
  writes.push(['setApiCache', 'store/api-error-info', 'default', { search: 'failed' }]);
  assert.deepEqual(effects, writes);

  mutations.deleteApiError(state, 'search');
  assert.deepEqual(state, stored);
  assert.deepEqual(errorChanges, [undefined, 'failed', undefined]);
  assert.deepEqual(effects, [...writes, ['setApiCache', 'store/api-error-info', 'default', {}]]);
});

test('collection store replaces selections but patches current collection keys in place', () => {
  const store = useCollectionStore(createPinia());
  const expected = {
    curCollect: {},
    curIndexSet: {},
    scenarioMap: null,
    exportCollectObj: { collectID: null, syncType: [], collect: {} },
  };
  assert.deepEqual(store.$state, expected);

  store.setCurCollect({ id: 1 });
  expected.curCollect = { id: 1 };
  assert.deepEqual(store.$state, expected);
  const selected = store.curCollect;
  store.updateCurCollect({ id: 2, name: 'sample' });
  expected.curCollect = { id: 2, name: 'sample' };
  assert.equal(store.curCollect, selected);
  assert.deepEqual(store.$state, expected);

  store.updateCurIndexSet({ id: 3 });
  expected.curIndexSet = { id: 3 };
  assert.deepEqual(store.$state, expected);
  store.updateScenarioMap({ container: true });
  expected.scenarioMap = { container: true };
  assert.deepEqual(store.$state, expected);
  store.updateExportCollectObj({ collectID: 4 });
  expected.exportCollectObj = { collectID: 4 };
  assert.deepEqual(store.$state, expected);

  store.updateCurCollect({ id: 5 });
  expected.curCollect = { id: 5, name: 'sample' };
  assert.deepEqual(store.$state, expected);
  store.setCurCollect({ id: 6 });
  expected.curCollect = { id: 6 };
  assert.notEqual(store.curCollect, selected);
  assert.deepEqual(store.$state, expected);
});
