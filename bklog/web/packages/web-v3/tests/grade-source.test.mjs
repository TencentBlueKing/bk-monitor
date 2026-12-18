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
import ts from 'typescript';
import { effectScope, nextTick } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const nativeFile = new URL('../src/features/charts/components/grade-option.tsx', import.meta.url);
const gradeTypes = loadTypeScript(new URL('../src/features/retrieval/core/interface.ts', import.meta.url));
const gradeOptions = loadTypeScript(new URL('../src/features/retrieval/core/grade-options.ts', import.meta.url), {
  './interface': gradeTypes,
});
const workerMessage = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url));

const expectedDefaults = {
  disabled: false,
  type: 'normal',
  field: null,
  fieldType: 'string',
  valueType: 'value',
  settings: [
    ['level_1', 'fatal', '#D46D5D', '/\\b(?:FATAL|CRITICAL|EMERGENCY)\\b/i'],
    ['level_2', 'error', '#F59789', '/\\b(?:ERROR|ERR|FAIL(?:ED|URE)?)\\b/i'],
    ['level_3', 'warn', '#F5C78E', '/\\b(?:WARNING|WARN|ALERT|NOTICE)\\b/i'],
    ['level_4', 'info', '#6FC5BF', '/\\b(?:INFO|INFORMATION)\\b/i'],
    ['level_5', 'debug', '#92D4F1', '/\\b(?:DEBUG|DIAGNOSTIC)\\b/i'],
    ['level_6', 'trace', '#A3B1CC', '/\\b(?:TRACE|TRACING)\\b/i'],
    ['others', 'others', '#DCDEE5', '--'],
  ].map(([id, name, color, regExp]) => ({ id, name, color, regExp, fieldValue: [], enable: true })),
};

function fixture(t, valid = true) {
  const calls = [];
  const updates = [];
  const messages = [];
  const events = [];
  const validations = [];
  const request = Promise.withResolvers();
  const event = { type: 'click' };
  const store = {
    indexId: 'a',
    indexItem: { ids: ['a', 'b'], isUnionIndex: true },
    indexSetQueryResult: { row_query_key: 'q', cached_count: 0 },
    rawFieldList: [],
    updateIndexSetCustomConfig: data => updates.push(data),
  };
  const { default: component } = loadTypeScript(
    nativeFile,
    {
      '../../retrieval/core/interface': gradeTypes,
      '../../retrieval/core/grade-options': gradeOptions,
      '@/shared/lib/worker-message': workerMessage,
      '@/app/state/domains/application-store': { useApplicationStore: () => store },
      '@/app/state/domains/retrieve-store': { useRetrieveStore: () => ({ $state: { flatIndexSetList: [] } }) },
      '@/shared/composables/use-locale': () => ({ $t: text => text }),
      '@/platform/services': {
        ServicesInstance: createServiceFixture((...args) => {
          calls.push(args);
          return request.promise;
        }),
      },
      '@/platform/persistence/index': {},
      '../../../shared/lib/util': {},
      '@/shared/ui/form/feedback': { LogFormItem: 'FormItem' },
      '@/shared/ui/bk-tag-input': 'BkTagInput',
      'tdesign-vue-next': {
        Form: 'Form',
        Select: 'Select',
        Option: 'Option',
        Input: 'Input',
        Switch: 'Switch',
        RadioGroup: 'RadioGroup',
        Radio: 'Radio',
        Button: 'Button',
        MessagePlugin: { error: options => messages.push(options) },
      },
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  );
  const scope = effectScope();
  t.after(() => scope.stop());
  const render = scope.run(() => component.setup({}, { emit: (...args) => events.push(args), expose() {} }));
  function find(node, type, theme) {
    if (node?.type === type && (!theme || node.props.theme === theme)) return node;
    if (!Array.isArray(node?.children)) return;
    for (const child of node.children.flat(Infinity)) {
      const found = find(child, type, theme);
      if (found) return found;
    }
  }
  const form = find(render(), 'Form');
  form.props.ref.value = {
    validate: async () => {
      validations.push('validate');
      return valid;
    },
    clearValidate: () => validations.push('clear'),
  };
  return {
    calls,
    messages,
    updates,
    events,
    event,
    validations,
    data: () => find(render(), 'Form').props.data,
    submit: () => find(render(), 'Button', 'primary').props.onClick(event),
    cancel: () => find(render(), 'Button', 'default').props.onClick(event),
    loading: () => find(render(), 'Button', 'primary').props.loading,
    finish: async result => {
      request.resolve(result);
      await request.promise;
      await nextTick();
    },
  };
}

test('grade settings send the complete union configuration once and report a failed save without updating state', async t => {
  const f = fixture(t);
  await f.submit();
  assert.equal(f.loading(), true);
  await f.submit();
  await f.cancel();
  assert.deepEqual(f.validations, ['validate']);
  assert.deepEqual(f.calls, [
    [
      'retrieve/setIndexSetCustomConfig',
      {
        data: {
          index_set_id: 'a',
          index_set_ids: ['a', 'b'],
          index_set_type: 'union',
          index_set_config: { grade_options: expectedDefaults },
        },
      },
    ],
  ]);
  await f.finish({ result: false, message: 'test' });
  assert.equal(f.loading(), false);
  assert.deepEqual(f.messages, [{ content: 'test' }]);
  assert.deepEqual(f.updates, []);
  assert.deepEqual(f.events, []);
});

test('grade settings update the store with a detached copy and emit change only after success', async t => {
  const f = fixture(t);
  await f.submit();
  assert.deepEqual(f.updates, []);
  assert.deepEqual(f.events, []);
  await f.finish({ result: true });
  assert.deepEqual(f.updates, [{ grade_options: expectedDefaults }]);
  assert.deepEqual(f.events, [['change', { event: f.event, isSave: true, data: expectedDefaults }]]);
  assert.deepEqual(f.messages, []);
  assert.equal(f.loading(), false);
  f.data().settings[0].enable = false;
  assert.deepEqual(f.updates[0].grade_options, expectedDefaults);
});

test('grade settings do not save when TDesign resolves an error list', async t => {
  const f = fixture(t, { field: [{ result: false }] });
  await f.submit();
  assert.deepEqual(f.validations, ['validate']);
  assert.equal(f.loading(), false);
  assert.deepEqual(f.calls, []);
  assert.deepEqual(f.updates, []);
  assert.deepEqual(f.events, []);
  assert.deepEqual(f.messages, []);
});

test('grade cancel clears validation and emits the complete default configuration without saving', async t => {
  const f = fixture(t);
  const draft = f.data();
  draft.type = 'custom';
  draft.settings[0].enable = false;
  await f.cancel();
  assert.deepEqual(f.data(), expectedDefaults);
  assert.deepEqual(f.validations, ['clear']);
  assert.deepEqual(f.events, [['change', { event: f.event, isSave: false, data: expectedDefaults }]]);
  assert.deepEqual(f.calls, []);
  assert.deepEqual(f.updates, []);
  assert.deepEqual(f.messages, []);
});
