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
import { renderToString } from '@vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const core = new URL('../src/features/retrieval/core/', import.meta.url);
const highlight = loadTypeScript(new URL('page-highlight.ts', core), {
  vue: Vue,
  './highlight-range': loadTypeScript(new URL('highlight-range.ts', core)),
  '@/shared/utils/search-regexp': loadTypeScript(new URL('../src/shared/utils/search-regexp.ts', import.meta.url)),
});
const logRows = new URL(
  '../src/features/retrieval/workbench/search-result-panel/log-result/log-rows.tsx',
  import.meta.url,
);
const settings = loadTypeScript(new URL('../src/shared/composables/result-render-settings.ts', import.meta.url));

function loadColumnFactory() {
  const source = ts.createSourceFile(
    logRows.pathname,
    readFileSync(logRows, 'utf8'),
    ts.ScriptTarget.Latest,
    true,
    ts.ScriptKind.TSX,
  );
  let factory;
  function visit(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'originalColumns') {
      factory = node.initializer.arguments[0];
    } else {
      ts.forEachChild(node, visit);
    }
  }
  visit(source);
  assert.ok(factory, 'exercise the actual originalColumns render function');
  const { outputText } = ts.transpileModule(`const factory = ${factory.getText(source)};`, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.React,
      jsxFactory: 'h',
    },
  });
  return new Function(
    '{ h, OriginalLogTimeCell, store, timeFieldType, timeField, ROW_F_ORIGIN_TIME, ROW_F_ORIGIN_CTX }',
    `${outputText}\nreturn factory();`,
  );
}

const createColumns = loadColumnFactory();

function timeColumn({ formatDate, fieldType, formatted }) {
  const calls = [];
  const [column] = createColumns({
    h: Vue.h,
    store: { indexItem: { timezone: 'Asia/Shanghai' } },
    timeFieldType: Vue.ref(fieldType),
    timeField: Vue.ref('custom_timestamp'),
    ROW_F_ORIGIN_TIME: 'origin-time',
    ROW_F_ORIGIN_CTX: 'origin-context',
    OriginalLogTimeCell: loadTypeScript(new URL('./original-log-time-cell.ts', logRows), {
      vue: Vue,
      '@/shared/composables/result-render-settings': settings,
      '@/features/retrieval/core/page-highlight': highlight,
      '../../../retrieve-helper': {
        formatTimeZoneValue(...args) {
          calls.push(args);
          return formatted;
        },
      },
    }).default,
  });
  return {
    column,
    calls,
    render(row) {
      return renderToString(
        Vue.h({
          setup() {
            Vue.provide(settings.resultRenderSettingsKey, Vue.shallowRef({ formatDate }));
            return () => column.renderBodyCell({ row });
          },
        }),
      );
    },
  };
}

test('original log time column passes the field type and timezone and highlights the formatted nanoseconds', async () => {
  const raw = '<mark>2000-01-01</mark> 00:00:00.137433000';
  const { column, calls, render } = timeColumn({
    formatDate: true,
    fieldType: 'date_nanos',
    formatted: '<mark>2000-01-01</mark> 08:00:00.137433000',
  });
  assert.equal(column.minWidth, 250);
  assert.equal(
    await render({ custom_timestamp: raw }),
    '<span class="time-field" data-field-name="custom_timestamp"><mark class="result-highlight">2000-01-01</mark> 08:00:00.137433000</span>',
  );
  assert.deepEqual(calls, [[raw, 'date_nanos', 'Asia/Shanghai']]);
});

test('unformatted time preserves zero, escapes raw values, and retains missing-value fallback', async () => {
  const { column, calls, render } = timeColumn({
    formatDate: false,
    fieldType: 'date',
  });
  assert.equal(column.minWidth, 200);
  for (const [value, expected] of [
    [0, '0'],
    [null, '--'],
    [undefined, '--'],
    ['', '--'],
    ['<img src=x onerror=alert(1)>', '&lt;img src=x onerror=alert(1)&gt;'],
    ['<mark>A & B</mark>', '<mark class="result-highlight">A &amp; B</mark>'],
  ]) {
    assert.equal(
      await render({ custom_timestamp: value }),
      `<span class="time-field" data-field-name="custom_timestamp">${expected}</span>`,
      String(value),
    );
  }
  assert.deepEqual(calls, []);
});
