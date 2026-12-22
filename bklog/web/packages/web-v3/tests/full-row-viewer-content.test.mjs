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
 * The Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';
import * as Vue from 'vue';

import { loadTypeScript } from './helpers/load-typescript.mjs';

const require = createRequire(import.meta.url);
const retrieval = new URL('../src/features/retrieval/', import.meta.url);
const source = new URL('workbench/search-result-panel/log-result/full-row-viewer-content.vue', retrieval);
const { descriptor, errors } = parse(readFileSync(source, 'utf8'));
assert.deepEqual(errors, []);
const { outputText } = ts.transpileModule(descriptor.script.content, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
});
const ranges = loadTypeScript(new URL('core/highlight-range.ts', retrieval));
const highlight = loadTypeScript(new URL('core/page-highlight.ts', retrieval), {
  vue: Vue,
  './highlight-range': ranges,
  '@/shared/utils/search-regexp': loadTypeScript(new URL('../../shared/utils/search-regexp.ts', retrieval)),
});
const markedJson = loadTypeScript(new URL('core/marked-json.ts', retrieval), { './highlight-range': ranges });

function createViewer({ fullRow, preview, rowKey = 'synthetic', truncatedFields = [], fields = [], getRows } = {}) {
  const copied = [];
  const dependencies = {
    'tdesign-vue-next': { MessagePlugin: () => {} },
    '@/platform/persistence/index': {
      retrieveRowCacheService: {
        getRows: getRows ?? (async () => [fullRow]),
        getCopyRows: async () => [fullRow],
        getCopyRowsFromMemory: () => [],
      },
    },
    '@/shared/lib/util': { copyMessage: content => copied.push(content) },
    '@/features/retrieval/core/page-highlight': highlight,
    '@/features/retrieval/core/marked-json': markedJson,
  };
  const exports = {};
  new Function('exports', 'require', outputText)(exports, id => dependencies[id] ?? require(id));
  const options = exports.default;
  const vm = {
    ...options.data(),
    rowData: preview,
    rowKey,
    fields,
    truncatedFields,
    searchKeyword: '',
    $emit: () => {},
    $t: key => key,
    $nextTick: () => {},
  };
  for (const [name, method] of Object.entries(options.methods)) vm[name] = method.bind(vm);
  for (const [name, getter] of Object.entries(options.computed)) {
    Object.defineProperty(vm, name, { get: getter.bind(vm) });
  }
  return { vm, options, copied };
}

test('JSON keeps the original row, indents structured values and escapes opaque strings', async () => {
  const fullRow = {
    structured: '{"details":[{"amount":9999999999999999999}]}',
    opaque: 'quote"\\x00\n<mark>literal</mark>',
    invalid: '{"n":01}',
    marked: 'alpha beta',
    'key"name': { extra: true },
  };
  const { vm } = createViewer({
    fullRow,
    preview: {
      structured: '<mark>truncated</mark>',
      opaque: '<mark>preview</mark> that is unrelated to the original',
      'key"name': '<mark>not the original object</mark>',
      marked: '<mark>alpha</mark>',
      previewOnly: '<mark>not an original field</mark>',
    },
  });
  await vm.loadOriginRow();
  const fields = Object.fromEntries(vm.jsonFieldMetaList.map(field => [field.fieldName, field]));
  assert.match(fields.structured.plainText, /\n\s+"amount": 9999999999999999999\n/);
  assert.equal(JSON.parse(fields.opaque.plainText), fullRow.opaque);
  assert.equal(JSON.parse(fields.invalid.plainText), fullRow.invalid);
  assert.equal(fields['key"name'].keyText, '"key\\"name"');
  assert.deepEqual(JSON.parse(fields['key"name'].plainText), fullRow['key"name']);
  assert.equal(fields.marked.plainText, '"alpha beta"');
  assert.deepEqual(fields.marked.markRanges, [{ start: 1, end: 6 }]);
  assert.equal(fields.previewOnly, undefined);
});

test('incremental JSON keeps a contiguous prefix across search jumps and copies the original before scrolling', async () => {
  const fullRow = {
    first: 'a'.repeat(40_000),
    second: 'second-field-end',
    third: `target ${'c'.repeat(40_000)} third-field-end`,
  };
  const { vm, options, copied } = createViewer({ fullRow, preview: { first: 'preview' }, fields: ['first'] });
  await vm.loadOriginRow();
  assert.equal(vm.hasMoreContent, true);
  assert.deepEqual(vm.jsonRenderRows.map(row => row.key), ['first']);
  assert.doesNotMatch(vm.jsonRenderRows[0].chunks.at(-1).html, /&quot;$/);
  vm.copyContent();
  assert.deepEqual(JSON.parse(copied[0]), fullRow);

  vm.searchKeyword = 'target';
  options.watch.searchKeyword.call(vm);
  options.watch.activeMatchIndex.call(vm);
  assert.deepEqual(vm.jsonRenderRows.map(row => row.key), ['first', 'second', 'third']);
  assert.equal(vm.jsonRenderRows[0].showComma, true);
  assert.match(vm.jsonRenderRows[1].chunks[0].html, /second-field-end/);
  assert.match(vm.jsonRenderRows[2].chunks[0].html, /full-row-search-mark active/);
  assert.equal(vm.hasMoreContent, true);
  for (let count = 0; count < 10 && vm.hasMoreContent; count += 1) vm.loadNextContentChunk();
  assert.equal(vm.hasMoreContent, false);
  assert.match(vm.jsonRenderRows.at(-1).chunks.at(-1).html, /third-field-end/);
});

test('missing full data never falls back to preview, and closing cancels an in-flight read', async () => {
  const preview = { content: 'preview' };
  const { vm } = createViewer({ preview, truncatedFields: ['content'] });
  await vm.loadOriginRow();
  assert.equal(vm.displayRow, null);
  assert.equal(vm.loadError, '读取全量数据失败');
  const unkeyed = createViewer({ preview, rowKey: '', truncatedFields: ['content'] }).vm;
  await unkeyed.loadOriginRow();
  assert.equal(unkeyed.displayRow, null);
  assert.equal(unkeyed.loadError, '读取全量数据失败');

  let resolveRows;
  const pending = createViewer({ preview, getRows: () => new Promise(resolve => { resolveRows = resolve; }) }).vm;
  const loading = pending.loadOriginRow();
  assert.equal(pending.loading, true);
  pending.resetViewer();
  resolveRows([{ content: 'full' }]);
  await loading;
  assert.equal(pending.displayRow, null);
  assert.equal(pending.loading, false);
});
