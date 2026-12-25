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

import test from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
const file = new URL(
  '../src/features/retrieval/workbench/search-result-panel/graph-analysis/common/field-settings.vue',
  import.meta.url,
);
function fixture(options) {
  const events = [];
  const component = loadScriptSetup(file, {
    h: Vue.h,
    TTooltip: { name: 'Tooltip' },
    useLocale: () => ({ t: (key) => key }),
  });
  const props = Vue.reactive({
    options,
    resultSchema: [
      { field_alias: 'minute1', field_type: 'string' },
      { field_alias: 'log_count', field_type: 'long' },
      { field_alias: 'host', field_type: 'keyword' },
    ],
  });
  return { props, events, model: component.setup(props, { expose() {}, emit: (...args) => events.push(args) }) };
}
const options = () => ({
  xFields: ['minute1'],
  yFields: ['log_count'],
  dimensions: [],
  hiddenFields: [],
  category: 'line',
});

test('graph selectors keep their own selection, exclude other axes and restrict metrics to numeric fields', () => {
  const { props, model } = fixture(options());
  const minute = { value: 'minute1', label: 'minute1', disabled: false };
  const count = { value: 'log_count', label: 'log_count', disabled: false };
  const host = { value: 'host', label: 'host', disabled: false };
  assert.deepEqual(model.xFieldOptions.value, [minute, host]);
  assert.deepEqual(model.yFieldOptions.value, [count]);
  assert.deepEqual(model.dimensionsOptions.value, [host]);

  props.options.xFields = [];
  props.options.dimensions = ['minute1'];
  assert.deepEqual(model.xFieldOptions.value, [host]);
  assert.deepEqual(model.dimensionsOptions.value, [minute, host]);

  props.options.yFields = [];
  props.options.xFields = ['log_count'];
  assert.deepEqual(model.yFieldOptions.value, []);
  props.options.xFields = [];
  assert.deepEqual(model.yFieldOptions.value, [count]);
});

test('selector changes emit one update per axis without changing parent drafts', () => {
  const f = fixture(options());
  f.model.change('yFields', ['log_count']);
  f.model.change('xFields', ['host']);
  f.model.change('dimensions', 'minute1');
  f.model.change('hiddenFields', []);
  assert.deepEqual(f.events, [
    ['update', 'yFields', ['log_count']],
    ['update', 'xFields', ['host']],
    ['update', 'dimensions', 'minute1'],
    ['update', 'hiddenFields', []],
  ]);
  assert.deepEqual(f.props.options, options());
});

test('hidden-field choices disable only the last visible field and explain why', () => {
  const f = fixture({ ...options(), category: 'table', hiddenFields: ['host', 'minute1'] });
  let rows = f.model.hiddenFieldOptions.value;
  assert.deepEqual(rows.map((row) => [row.value, row.disabled]), [
    ['minute1', false],
    ['log_count', true],
    ['host', false],
  ]);
  assert.equal(rows.find((row) => row.value === 'log_count').content().props.content, '至少需要一个字段');
  f.props.options.hiddenFields = ['host'];
  rows = f.model.hiddenFieldOptions.value;
  assert.equal(
    rows.some((row) => row.disabled),
    false,
  );
});
