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
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
test('hidden graph defers refresh; leaving aborts SQL generation and query and ignores late responses', async () => {
  const file = new URL(
      '../src/features/retrieval/workbench/search-result-panel/graph-analysis/sql-editor/index.tsx',
      import.meta.url,
    ),
    dependencies = {};
  for (const [, id] of readFileSync(file, 'utf8').matchAll(/from ['"]([^'"]+)['"]/g)) dependencies[id] = {};
  let mount, unmount, exposed, resolveGeneration, resolveQuery, querySignal, generationSignal, refresh;
  const active = Vue.ref(false);
  let generations = 0;
  const events = [],
    writes = [],
    cancellations = [];
  const editor = {
    getValue: () => 'SELECT 1',
    setValue: value => writes.push(value),
    focus: () => writes.push('focus'),
  };
  dependencies.vue = {
    ...Vue,
    inject: (key, fallback) => key === 'bklog.graph.active' ? active : fallback,
    defineComponent: x => x,
    onMounted: fn => {
      mount = fn;
    },
    onBeforeUnmount: fn => {
      unmount = fn;
    },
  };
  dependencies['@/shared/composables/use-store'] = {
    __esModule: true,
    default: () => ({
      state: { indexId: '900101', indexItem: { chart_params: { sql: 'SELECT 1' } } },
      getters: { retrieveParams: { start_time: 1, end_time: 2, keyword: '*' }, requestAddition: [] },
      commit: (...args) => writes.push(args),
    }),
  };
  dependencies['@/shared/composables/use-locale'] = { __esModule: true, default: () => ({ $t: x => x }) };
  dependencies['@/shared/composables/use-field-alias-request-params'] = {
    __esModule: true,
    default: () => ({ alias_settings: Vue.ref({}) }),
  };
  dependencies['@/shared/composables/use-retrieve-event'] = {
    __esModule: true,
    default: () => ({ addEvent: (_, handler) => { refresh = handler; } }),
  };
  dependencies['@/shared/composables/use-resize-observe'] = { __esModule: true, default: () => {} };
  dependencies['lodash-es'] = {
    debounce: fn => Object.assign((...args) => fn(...args), { cancel: () => cancellations.push(true) }),
  };
  dependencies['sql-formatter'] = { transactsql: { tokenizerOptions: { identTypes: [], identChars: {} } } };
  dependencies['./use-editor'] = { __esModule: true, default: () => ({ editorInstance: Vue.shallowRef(editor) }) };
  dependencies['../../../../../../app/state/helper'] = { getCommonFilterAdditionWithValues: () => [] };
  dependencies['../../../../retrieve-helper'] = {
    __esModule: true,
    default: { isSearching: false, reportLog: () => {} },
    RetrieveEvent: {},
  };
  dependencies['@/platform/services'] = {
    ServicesInstance: {
      graphAnalysis: {
        generateSql: (_, config) => {
          generations++;
          generationSignal = config.signal;
          return new Promise(resolve => {
            resolveGeneration = resolve;
          });
        },
      },
    },
  };
  dependencies['@/platform/request/index'] = {
    requestBlob: options => {
      querySignal = options.signal;
      return new Promise(resolve => {
        resolveQuery = resolve;
      });
    },
  };
  dependencies['@/shared/lib/util'] = { readBlobRespToJson: async () => ({ result: true, data: { list: [] } }) };
  dependencies['./index.scss'] = {};
  const component = loadTypeScript(file, dependencies, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;
  component.setup(
    {},
    {
      emit: (...args) => events.push(args),
      expose: value => {
        exposed = value;
      },
    },
  );
  mount();
  refresh();
  refresh();
  assert.equal(generations, 0);
  active.value = true;
  await Vue.nextTick();
  assert.equal(generations, 1);
  const request = exposed.handleQueryBtnClick();
  const initialEvents = events.length;
  unmount();
  assert.equal(querySignal.aborted, true);
  assert.equal(generationSignal.aborted, true);
  assert.equal(cancellations.length, 3);
  resolveGeneration({ data: { sql: 'SELECT late', additional_where_clause: '' } });
  resolveQuery({ ok: true, blob: async () => ({}) });
  await request;
  for (let i = 0; i < 5; i++) await Promise.resolve();
  assert.deepEqual(writes, []);
  assert.equal(events.length, initialEvents);
});
