/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { baselineUrl } from '../tools/source-baseline.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';
const current = new URL('../src/features/index-sets/log-collection/collection-item/manage-collection/field-info.tsx', import.meta.url);
const baseline = baselineUrl('views/manage/manage-access/log-collection/collection-item/manage-collection/field-info.tsx');
const clone = value => structuredClone(value);
function fixture(file, responses = {}) {
  const calls = [];
  const request = async (service, options, config) => {
    calls.push([service, clone(options), clone(config)]);
    const response = responses[service];
    if (response instanceof Error) throw response;
    return clone(response);
  };
  const dependencies = {
    'vue-property-decorator': { Component: ctor => ctor, Prop: () => () => {} },
    'vue-tsx-support': { Component: class { $t = text => text; } },
    'bk-magic-vue': {},
    '@/platform/compat/tdesign/magic-controls': {},
    'tdesign-vue-next': {},
    '@/app/state/domains/globals-store': { useGlobalsStore: () => ({fieldTypeMap: {}}) },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({spaceUid: 'fixture-space'}) },
    '@/platform/services': { ServicesInstance: createServiceFixture(request) },
    '@/shared/utils/typed-record': { asDictionary: value => value },
    '@/shared/ui/loading/management-list-loading': { name: 'ManagementListLoading' },
    '@/shared/ui/empty-status/index': { name: 'EmptyStatus' },
    './field-info.scss': {},
  };
  for (const match of readFileSync(file, 'utf8').matchAll(/from ['"]([^'"]+)['"]/g)) {
    if (match[1].endsWith('/api')) dependencies[match[1]] = { request };
    if (match[1].endsWith('/util')) dependencies[match[1]] = {
      // Flattening is a separate utility; this fixture exercises field matching and API serialization.
      getFlatObjValues: row => ({ newKeyStrList: Object.keys(row), newObject: row }),
    };
  }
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
  model.$store = { state: { spaceUid: 'fixture-space' } };
  model.collectorData = { index_set_id: 900102 };
  return { model, calls };
}
const rule = { rule_id: 1, field_name: 'message', state: '', match_pattern: 'a', operator: 'mask_shield', params: { preserve_head: 1, preserve_tail: 2 } };
const fields = [{ field_name: 'message', rules: [rule], previewRules: [rule] }];

test('field previews preserve V2 null filtering, original formatting and empty states', () => {
  for (const file of [baseline, current]) {
    const { model } = fixture(file);
    assert.deepEqual(model.getFieldPreview('message', ['masked']), []);
    model.jsonParseList = [{ message: 'first' }];
    model.fieldOriginValueList = { message: ['first', { nested: 'second' }] };
    assert.deepEqual(model.getFieldPreview('message', [null, 'masked']), [
      { origin: 'first', afterMasking: 'masked' },
      { origin: '{"nested":"second"}', afterMasking: '' },
    ]);
    assert.deepEqual(model.getFieldPreview('missing', ['masked']), []);
  }
});

test('field preview API keeps updated-rule serialization and failure recovery identical to V2', async () => {
  for (const fails of [false, true]) {
    const results = [];
    for (const file of [baseline, current]) {
      const { model, calls } = fixture(file, {
        'masking/getConfigPreview': fails ? new Error('fixture failure') : { data: { message: ['masked'] } },
      });
      model.jsonParseList = [{ message: 'original' }];
      model.fieldOriginValueList = { message: ['original'] };
      const input = clone(fields);
      input[0].previewRules.push({ ...rule, state: 'update', rule_id: 2 });
      const output = await model.getConfigPreview(input);
      if (fails) assert.equal(output, input);
      results.push({ output, calls });
    }
    assert.deepEqual(results[1], results[0]);
  }
});

test('masking matches and table columns retain V2 request parameters, rules and pagination', async () => {
  const results = [];
  for (const file of [baseline, current]) {
    const { model, calls } = fixture(file, {
      'masking/matchMaskingRule': { data: { message: [{ rule_id: 1 }] } },
      'retrieve/getLogTableHead': { data: { time_field: 'dtEventTimeStamp', fields: [{ field_name: 'message' }, { field_name: 'host' }] } },
    });
    model.jsonParseList = [{ message: 'original' }];
    const matched = await model.matchMaskingRule(clone(fields));
    await model.questFieldsList(matched);
    if (file === baseline) {
      model.pageLimitChange(1);
      model.pageChange(2);
    } else {
      model.pageChange({ current: 1, pageSize: 1 });
      model.pageChange({ current: 2, pageSize: 1 });
    }
    results.push({ matched, calls, rows: model.tableList, pagination: { current: model.pagination.current, total: model.pagination.total ?? model.pagination.count, pageSize: model.pagination.pageSize ?? model.pagination.limit }, timeField: model.timeField });
  }
  assert.deepEqual(results[1], results[0]);
});
