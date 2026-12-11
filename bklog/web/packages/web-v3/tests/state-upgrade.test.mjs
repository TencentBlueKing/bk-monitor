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
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { reactive, effect, stop } from 'vue';
import { createPinia } from 'pinia';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { useCollectionStore } = loadTypeScript(
  new URL('../src/app/state/domains/collection-store.ts', import.meta.url),
  { '../pinia': { resolveApplicationPinia: (p) => p } },
);
const sourceRequire = createRequire(new URL('../package.json', import.meta.url));
const { parse } = sourceRequire('@babel/parser');
function load(relativePath) {
  const url = new URL(relativePath, import.meta.url);
  let source = readFileSync(url, 'utf8');
  if (url.pathname.endsWith('.ts'))
    source = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
    }).outputText;
  const ast = parse(source, { sourceType: 'module' });
  const edits = [];
  for (const node of ast.program.body) {
    if (node.type === 'ImportDeclaration') edits.push({ start: node.start, end: node.end, text: '' });
    if (node.type === 'ExportNamedDeclaration' && node.declaration)
      edits.push({ start: node.start, end: node.declaration.start, text: '' });
    if (node.type === 'ExportDefaultDeclaration')
      edits.push({ start: node.start, end: node.start + 'export default'.length, text: 'module.exports =' });
  }
  for (const edit of edits.sort((a, b) => b.start - a.start))
    source = source.slice(0, edit.start) + edit.text + source.slice(edit.end);
  const effects = [];
  const cache = new Proxy(
    {},
    {
      get:
        (_, name) =>
        (...args) => {
          effects.push([name, ...JSON.parse(JSON.stringify(args))]);
          return Promise.resolve();
        },
    },
  );
  const context = {
    module: { exports: {} },
    console,
    storeCacheService: cache,
    BkLogGlobalStorageKey: 'GLOBAL',
    localStorage: { setItem: (...args) => effects.push(['localStorage', ...args]) },
  };
  context.Vue = {
    set: (object, key, value) => (object[key] = value),
    delete: (object, key) => {
      delete object[key];
    },
  };
  context.vue = context.Vue;
  context.set = context.Vue.set;
  if (relativePath.includes('/app/state/mutations/'))
    source += '\nmodule.exports={updateAiMode,updateStorage,updateApiError,deleteApiError};';
  vm.runInNewContext(source, context, { filename: fileURLToPath(url) });
  return { value: context.module.exports, effects };
}
const plain = (value) => JSON.parse(JSON.stringify(value));
test('native mutations retain source state and persistence effects while Vue3 tracks new keys', () => {
  const source = load('../../web-v2/src/store/mutations/index.js');
  const native = load('../src/app/state/mutations/index.js');
  const initial = () => ({ aiMode: {}, storage: {}, apiErrorInfo: {} });
  const oldState = initial();
  const state = reactive(initial());
  let errorText;
  const runner = effect(() => {
    errorText = state.apiErrorInfo.search;
  });
  for (const [method, payload] of [
    ['updateAiMode', { enabled: true }],
    ['updateStorage', { width: 240 }],
    ['updateApiError', { apiName: 'search', errorMessage: 'failed' }],
    ['deleteApiError', 'search'],
  ]) {
    source.value[method](oldState, payload);
    native.value[method](state, payload);
    assert.deepEqual(plain(state), plain(oldState));
    if (method === 'updateApiError') assert.equal(errorText, 'failed');
  }
  assert.equal(errorText, undefined);
  assert.deepEqual(plain(native.effects), plain(source.effects));
  stop(runner);
});
test('collection upgrade preserves replace/patch semantics, including newly introduced keys', () => {
  const source = load('../../web-v2/src/store/collect.js').value;
  const native = useCollectionStore(createPinia());
  const a = structuredClone(source.state),
    b = native.$state;
  for (const [method, payload] of [
    ['setCurCollect', { id: 1 }],
    ['updateCurCollect', { id: 2, name: 'source' }],
    ['updateCurIndexSet', { id: 3 }],
    ['updateScenarioMap', { container: true }],
    ['updateExportCollectObj', { collectID: 4 }],
  ]) {
    source.mutations[method](a, payload);
    native[method](payload);
    assert.deepEqual(plain(a), plain(b));
  }
});
