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
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const file = new URL('../src/features/index-sets/log-collection/collection-item/manage-collection/field-info.tsx', import.meta.url);
const util = loadTypeScript(new URL('../src/shared/lib/util.js', import.meta.url), {
  '@/shared/lib/message': {},
  '@/app/state/domains/application-store': {},
  '@/app/state/store.type': {},
});

function fixture(responses = {}) {
  const calls = [];
  const request = async (service, ...args) => {
    calls.push([service, ...structuredClone(args)]);
    const response = responses[service];
    if (response instanceof Error) throw response;
    return structuredClone(response);
  };
  const dependencies = {
    'vue-property-decorator': { Component: ctor => ctor, Prop: () => () => {} },
    'vue-tsx-support': { Component: class { $t = text => text; } },
    'tdesign-vue-next': {},
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({ globalsData: {} }) },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({ spaceUid: 'fixture-space' }) },
    '@/platform/services': { ServicesInstance: createServiceFixture(request) },
    '@/shared/utils/typed-record': { asDictionary: value => value },
    '@/shared/ui/loading/management-list-loading': { name: 'ManagementListLoading' },
    '@/shared/ui/empty-status/index': { name: 'EmptyStatus' },
    '../../../../../shared/lib/util': util,
  };
  const { default: Component } = loadTypeScript(file, dependencies, {
    experimentalDecorators: true, useDefineForClassFields: false,
    jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue',
  });
  const previousWindow = globalThis.window;
  let model;
  try {
    globalThis.window = { mainComponent: { $t: text => text } };
    model = new Component();
  } finally { globalThis.window = previousWindow; }
  model.collectorData = { index_set_id: 2 };
  return { model, calls };
}

const rule = {
  rule_id: 1, field_name: 'message', state: '', match_pattern: 'a', operator: 'mask_shield',
  params: { preserve_head: 1, preserve_tail: 2 },
};
const updated = { ...rule, rule_id: 2, state: 'update', match_pattern: 'b' };
const field = { field_name: 'message', rules: [rule], previewRules: [rule, updated] };
const unmasked = { field_name: 'host', rules: [], previewRules: [] };

test('field previews filter nulls, format object values, pad missing results and handle empty inputs', () => {
  const { model } = fixture();
  model.fieldOriginValueList = { message: ['first', { nested: 'second' }] };
  assert.deepEqual(model.getFieldPreview('message', ['masked']), []);
  model.jsonParseList = [{ message: 'first' }];
  assert.deepEqual(model.getFieldPreview('message', [null, 'masked']), [
    { origin: 'first', afterMasking: 'masked' },
    { origin: '{"nested":"second"}', afterMasking: '' },
  ]);
  assert.deepEqual(model.getFieldPreview('message', []), []);
  assert.deepEqual(model.getFieldPreview('missing', ['masked']), []);
});

for (const fails of [false, true]) {
  test(`field previews submit saved IDs and inline updated rules only: failure=${fails}`, async () => {
    const { model, calls } = fixture({
      'masking/getConfigPreview': fails ? new Error('preview unavailable') : { data: { message: ['masked'] } },
    });
    const input = structuredClone([field, unmasked]);
    assert.equal(await model.getConfigPreview(input), input);
    model.jsonParseList = [{ message: 'original' }];
    model.fieldOriginValueList = { message: ['original'] };
    const empty = [input[1]];
    assert.equal(await model.getConfigPreview(empty), empty);
    assert.deepEqual(calls, []);
    const output = await model.getConfigPreview(input);
    assert.deepEqual(calls, [['masking/getConfigPreview', {
      data: {
        logs: [{ message: 'original' }],
        field_configs: [{
          field_name: 'message',
          rules: [
            { rule_id: 1 },
            { match_pattern: 'b', operator: 'mask_shield', params: { preserve_head: 1, preserve_tail: 2 } },
          ],
        }],
      },
    }]]);
    assert.deepEqual(input, [field, unmasked]);
    if (fails) {
      assert.equal(output, input);
    } else {
      assert.deepEqual(output, [
        { ...field, preview: [{ origin: 'original', afterMasking: 'masked' }] },
        { ...unmasked, preview: [] },
      ]);
    }
  });
}

test('matching deduplicates flattened fields and filters preview rules without dropping saved rules', async () => {
  const { model, calls } = fixture({
    'masking/matchMaskingRule': { data: { message: [{ rule_id: 1 }] } },
  });
  model.jsonParseList = [{ message: 'a', meta: { key: 1 } }, { message: 'b' }];
  const config = { ...field, rules: [rule, updated], previewRules: [] };
  const matched = await model.matchMaskingRule(structuredClone([config, unmasked]));
  assert.deepEqual(calls, [['masking/matchMaskingRule', {
    data: {
      space_uid: 'fixture-space', logs: [{ message: 'a', meta: { key: 1 } }, { message: 'b' }],
      fields: ['message', 'meta.key'],
    },
  }]]);
  assert.deepEqual(matched, [{ ...config, previewRules: [rule] }, unmasked]);
});

test('field loading joins matched previews to realtime columns and resets the page when page size changes', async () => {
  const { model, calls } = fixture({
    'masking/getMaskingConfig': { data: { field_configs: [field] } },
    'masking/getMaskingSearchStr': { data: { list: [{ message: 'a' }, { message: 'b' }] } },
    'masking/matchMaskingRule': { data: { message: [{ rule_id: 1 }] } },
    'masking/getConfigPreview': { data: { message: ['masked'] } },
    'retrieve/getLogTableHead': { data: { time_field: 'time', fields: [{ field_name: 'message' }, { field_name: 'host' }] } },
  });
  model.pagination.current = 3;
  const pending = model.loadFieldInfo();
  assert.equal(model.tableLoading, true);
  await model.loadFieldInfo();
  await pending;
  assert.equal(model.tableLoading, false);
  assert.equal(model.tableFailed, false);
  assert.deepEqual(calls, [
    ['masking/getMaskingConfig', { params: { index_set_id: 2 } }, { catchIsShowMessage: false }],
    ['masking/getMaskingSearchStr', { params: { index_set_id: 2 } }],
    ['masking/matchMaskingRule', { data: { space_uid: 'fixture-space', logs: [{ message: 'a' }], fields: ['message'] } }],
    ['masking/getConfigPreview', { data: {
      logs: [{ message: 'a' }], field_configs: [{ field_name: 'message', rules: [{ rule_id: 1 }] }],
    } }],
    ['retrieve/getLogTableHead', { params: { index_set_id: 2 }, query: { is_realtime: 'True' } }],
  ]);
  assert.equal(model.timeField, 'time');
  assert.deepEqual(model.tableList, [
    { field_name: 'message', desensitize_config: [rule], preview: [{ origin: 'a', afterMasking: 'masked' }] },
    { field_name: 'host', desensitize_config: [], preview: [] },
  ]);
  assert.deepEqual(model.pagination, { current: 1, total: 2, pageSize: 10 });
  model.pageChange({ current: 2, pageSize: 1 });
  assert.deepEqual(model.pagination, { current: 1, total: 2, pageSize: 1 });
  model.pageChange({ current: 2, pageSize: 1 });
  assert.deepEqual(model.pagination, { current: 2, total: 2, pageSize: 1 });
  assert.equal(calls.length, 5);
});
