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
import ts from 'typescript';
import { test } from 'node:test';
import Vue from 'vue';
import { compileTemplate, parseComponent } from 'vue/compiler-sfc';

import { buildDisplayFieldAliasMap, getFieldDisplayName, getFieldLabel, getFieldMatch, matchesField } from './field-display.ts';

function readScriptBlock(file, block) {
  const descriptor = parseComponent(readFileSync(file, 'utf8'));
  assert.deepEqual(descriptor.errors, [], file.pathname);
  assert.ok(descriptor[block], `Missing ${block} in ${file.pathname}`);
  return descriptor[block].content;
}

test('only repeated default aliases include the field name across the full field list', () => {
  const fields = [
    { field_name: 'a', field_alias: 'ip' },
    { field_name: 'obj.b', field_alias: 'ip' },
    { field_name: 'c', field_alias: 'host' },
    { field_name: 'd', field_alias: 'host', query_alias: 'custom' },
    { field_name: 'e' },
  ];
  const names = buildDisplayFieldAliasMap(fields);
  assert.deepEqual(fields.map(field => getFieldDisplayName(field, names)), ['ip(a)', 'ip(obj.b)', 'host', 'custom', 'e']);
  assert.equal(getFieldLabel(fields[0]), 'ip(a)');
  assert.equal(getFieldDisplayName(fields[0]), 'ip');
  assert.equal(buildDisplayFieldAliasMap([fields[0]]).a, 'ip');

  const sameName = buildDisplayFieldAliasMap([fields[0], { field_name: 'ip', field_alias: 'ip' }]);
  assert.equal(sameName.ip, 'ip');
  assert.equal(sameName.a, 'ip(a)');
});

test('resident filters keep duplicate titles short and expose each raw key on hover', () => {
  const file = new URL('../views/retrieve-v2/search-bar/components/common-filter-select.vue', import.meta.url);
  const rawFieldList = [
    { field_name: 'a', field_alias: '同名' },
    { field_name: 'b', field_alias: '同名' },
    { field_name: 'c', field_alias: '默认', query_alias: '自定义' },
    { field_name: 'd' },
  ];
  const saved = rawFieldList.map(({ field_name }) => ({ field_name, field_alias: '旧名称' }));
  const { code, errors } = compileTemplate({
    source: readScriptBlock(file, 'template'),
    filename: file.pathname,
    isProduction: true,
  });
  assert.deepEqual(errors, []);
  const { outputText } = ts.transpileModule(readScriptBlock(file, 'scriptSetup'), {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
  });
  const modules = {
    vue: Vue,
    '@/common/field-display': { getFieldDisplayName },
    '@/hooks/use-store': { default: () => ({ state: {}, getters: { rawFieldList } }) },
    '@/hooks/use-locale': { default: () => ({}) },
    '@/hooks/use-field-egges': { default: () => ({}) },
    'vue-router/composables': { useRoute: () => ({}) },
    '../../../../store/helper': {
      getCommonFilterFieldsList: () => saved,
      getCommonFilterAddition: () => saved.map(() => ({ operator: 'exists' })),
    },
    '../utils/const.common': { withoutValueConditionList: ['exists'] },
  };
  const setup = new Function(
    'require',
    'exports',
    outputText + '\nreturn { filterFieldsList, currentNames, commonFilterAddition, isShowConditonValueSetting, focusIndex };',
  );
  const vm = new Vue({
    setup: () => ({ ...setup(name => modules[name], {}), getFieldDisplayName }),
    render: new Function(code + '\nreturn render;')(),
  });
  const rows = vm._render().children.find(node => node.data?.staticClass === 'filter-container').children;
  const titles = rows.filter(row => row.key).map(row => {
    const title = row.children[0];
    const tip = title.data.directives.find(directive => directive.name === 'bk-tooltips');
    return [tip.value.content, title.children[0].text.trim()];
  });
  assert.deepEqual(titles, [['a', '同名'], ['b', '同名'], ['c', '自定义'], ['d', 'd']]);
  vm.$destroy();
});

test('display aliases never become query aliases or field identifiers', () => {
  const field = Object.freeze({ field_name: 'sample.key', field_alias: '样例', query_alias: '' });
  assert.equal(getFieldDisplayName(field), '样例');
  assert.equal(getFieldLabel(field), '样例(sample.key)');
  assert.equal(getFieldLabel({ field_name: 'raw', field_alias: null }), 'raw');
  assert.equal(getFieldDisplayName({ ...field, query_alias: 'custom' }), 'custom');
  assert.equal(getFieldLabel(field, { 'sample.key': '最新' }), '最新(sample.key)');
  assert.equal(getFieldDisplayName({ ...field, query_alias: 'old' }, { 'sample.key': '样例' }), '样例');
  assert.equal(field.query_alias, '');
  assert.equal(field.field_name, 'sample.key');
});

test('field search matches all three names independently and ranks exact matches first', () => {
  const field = { field_name: 'sample.key', field_alias: '样例', query_alias: 'Custom' };
  for (const keyword of ['sample.key', '样例', 'custom']) {
    const pattern = new RegExp(keyword, 'ig');
    assert.equal(matchesField(field, pattern), true);
    assert.equal(matchesField(field, pattern), true);
    assert.deepEqual(getFieldMatch(field, keyword), { matchIndex: 0, matchType: 2 });
  }
  assert.deepEqual(getFieldMatch(field, '例'), { matchIndex: 1, matchType: 1 });
  assert.equal(getFieldMatch(field, 'absent').matchIndex, -1);
  assert.equal(matchesField(field, /Customsample/), false);
  assert.equal(matchesField({ field_name: 'raw' }, /undefined/), false);
});

test('SQL field suggestions match Chinese aliases and insert the raw field name', () => {
  const fields = [
    { field_name: 'sample.key', field_alias: '样例', query_alias: '' },
    { field_name: 'other', query_alias: 'Custom' },
  ];
  const props = { value: '', focusPosition: null };
  const changes = [];
  const storeRuntimeCacheService = { getFieldNameIndex: () => Object.fromEntries(fields.map(f => [f.field_name, f])) };
  const file = new URL('../views/retrieve-v2/search-bar/sql-mode/sql-query-options.vue', import.meta.url);
  const script = readScriptBlock(file, 'scriptSetup');
  const { outputText } = ts.transpileModule(script, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  });
  const bindings = {
    defineProps: () => props,
    defineEmits: () => (...args) => changes.push(args),
    defineExpose() {},
    ref: value => ({ value }),
    computed: get => ({ get value() { return get(); } }),
    watch() {},
    nextTick() {},
    debounce: fn => fn,
    useStore: () => ({ state: { indexFieldInfo: {} }, getters: { filteredFieldList: fields } }),
    useLocale: () => ({ $t: key => key }),
    useFieldNameHook: () => ({}),
    useFieldEgges: () => ({}),
    storeRuntimeCacheService,
    excludesFields: [],
    getFieldMatch,
  };
  const body = outputText.replace(/^import .*;|^export \{\};/gm, '');
  const setup = new Function(...Object.keys(bindings), body + '\nreturn { calculateDropdown, fieldList, handleClickField };');
  const model = setup(...Object.values(bindings));

  for (const [value, expected] of [
    ['样', ['sample.key']],
    ['样例', ['sample.key']],
    ['SAMPLE.k', ['sample.key']],
    ['custom', ['other']],
    ['other:样', []],
    ['"样"', []],
    ['other:1 AND 样', ['sample.key']],
  ]) {
    props.value = value;
    model.calculateDropdown();
    assert.deepEqual(model.fieldList.value, expected, value);
  }
  model.handleClickField(model.fieldList.value[0]);
  assert.deepEqual(changes.at(-1).slice(0, 2), ['change', 'other:1 AND sample.key']);
});

test('expand JSON disambiguates only duplicate visible aliases and preserves raw keys when disabled', () => {
  const perfMeasure = (_, run) => run();
  const getFieldNameByField = field => vm.showFieldAlias ? getFieldDisplayName(field, vm.names) : field.field_name;
  const file = new URL('../views/retrieve-v2/components/result-cell-element/expand-view.vue', import.meta.url);
  const script = readScriptBlock(file, 'script');
  const body = script.replace(/^ *import .*;/gm, '').replace('export default', 'return');
  const component = new Function('KvList', 'tableRowDeepViewMixin', 'perfMeasure', 'getFieldNameByField', body)(
    {}, {}, perfMeasure, getFieldNameByField,
  );
  const vm = {
    ...component.data(),
    showFieldAlias: true,
    kvListData: [
      { field_name: 'a', field_alias: '同名' },
      { field_name: 'obj.b', query_alias: '同名' },
      { field_name: 'obj', field_alias: '时间' },
      { field_name: 'created', field_type: 'date', field_alias: '时间' },
      { field_name: 'plain' },
    ],
    jsonList: { a: 1, obj: { b: 2 }, created: 3, plain: 4 },
    shouldHideExpandableObjectParent: field => field.field_name === 'obj',
    tableRowDeepView: (row, key) => key === 'obj.b' ? row.obj.b : row[key],
  };
  const render = () => component.computed.jsonShowData.call(vm);
  assert.deepEqual(render(), { '同名(a)': 1, '同名(obj.b)': 2, 时间: 3, plain: 4 });
  vm.showFieldAlias = false;
  assert.deepEqual(render(), { a: 1, 'obj.b': 2, created: 3, plain: 4 });

  vm.kvListData.push({ field_name: 'extra', field_alias: '同名(a)' });
  vm.jsonList.extra = 5;
  vm.showFieldAlias = true;
  assert.deepEqual(render(), { '同名(a) #2': 1, '同名(obj.b)': 2, 时间: 3, plain: 4, '同名(a)': 5 });

  vm.kvListData = [{ field_name: 'a', field_alias: 'ip' }, { field_name: 'ip(a)' }];
  vm.names = buildDisplayFieldAliasMap([...vm.kvListData, { field_name: 'hidden', field_alias: 'ip' }]);
  vm.jsonList = { a: 1, 'ip(a)': 2 };
  component.watch.displayFieldAliasMap.call(vm);
  assert.deepEqual(render(), { 'ip(a) #2': 1, 'ip(a)': 2 });

  vm.names = buildDisplayFieldAliasMap(vm.kvListData);
  component.watch.displayFieldAliasMap.call(vm);
  assert.deepEqual(render(), { ip: 1, 'ip(a)': 2 });
});
