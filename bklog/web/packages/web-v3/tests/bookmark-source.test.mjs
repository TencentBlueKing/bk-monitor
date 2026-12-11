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

import { nativeStateFixture } from './helpers/native-state-fixture.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { computed, ref, nextTick } from 'vue';
const require = createRequire(import.meta.url);
const { parse, compileScript } = require('@vue/compiler-sfc');
const parser = require('@babel/parser');
const sourceFile = new URL('../../web-v2/src/views/retrieve-v2/search-bar/components/bookmark-pop.vue', import.meta.url);
const nativeFile = new URL('../src/features/retrieval/workbench/search-bar/components/bookmark-pop.vue', import.meta.url);
const clone = value => JSON.parse(JSON.stringify(value));
function mountScript(
  file,
  {
    scene = false,
    union = false,
    apm = false,
    searchMode = 'ui',
    addition = [],
    commonFilterAddition = [],
    extendParams = {},
  } = {},
) {
  const calls = [];
  const events = [];
  const dispatches = [];
  const store = {
    state: {
      spaceUid: 'test-space',
      indexId: '900103',
      indexItem: { ids: ['900103', '900104'], pid: ['p1', 'p2'], isUnionIndex: union, scene_active: 'host' },
      favoriteList: [
        { group_id: 1, name: 'private' },
        { group_id: 2, name: 'unfiled' },
      ],
      retrieve: { flatIndexSetList: [] },
    },
    getters: {
      isSceneMode: scene,
      'retrieve/sceneConfigList': [],
      retrieveParams: {
        table_id_conditions: [[{ field_name: 'app', op: '=', value: ['demo'] }]],
        scene_filter_values: [{ field: 'host', operator: '=', value: ['h1'] }],
      },
    },
    dispatch: (...args) => {
      dispatches.push(args);
      return Promise.resolve();
    },
  };
  const window = {
    __IS_MONITOR_APM__: apm,
    MONITOR_APM_APP_NAME: 'test-app',
    MONITOR_APM_SERVICE_NAME: 'test-service',
    mainComponent: { messageSuccess() {} },
  };
  const dependencies = {
    computed,
    ref,
    nextTick,
    useLocale: () => ({ $t: text => text }),
    useApplicationStore: () => nativeStateFixture(store),
    useStore: () => store,
    $http: {
      request: async (...args) => {
        calls.push(clone(args));
        return { result: false };
      },
    },
    ConditionOperator: class {
      constructor(item) {
        this.item = item;
      }
      getRequestParam() {
        return this.item;
      }
    },
  };
  dependencies.ServicesInstance = createServiceFixture(dependencies.$http.request);
  const { descriptor } = parse(readFileSync(file, 'utf8'), { filename: fileURLToPath(file) });
  let code = compileScript(descriptor, { id: 'bookmark-source-contract' }).content;
  const ast = parser.parse(code, { sourceType: 'module' });
  const imports = ast.program.body.filter(node => node.type === 'ImportDeclaration');
  for (const declaration of imports)
    for (const specifier of declaration.specifiers) {
      if (!(specifier.local.name in dependencies)) dependencies[specifier.local.name] = () => null;
    }
  for (const declaration of imports.reverse()) code = code.slice(0, declaration.start) + code.slice(declaration.end);
  code = code.replace('export default', 'return');
  const component = new Function(...Object.keys(dependencies), 'window', code)(...Object.values(dependencies), window);
  const props = {
    sql: 'level:ERROR',
    addition,
    commonFilterAddition,
    searchMode,
    extendParams,
    activeFavorite: true,
    matchSQLStr: false,
  };
  const vm = component.setup(props, { expose() {}, emit: (...args) => events.push(args) });
  return { vm, calls, events, dispatches, store };
}
for (const [name, options] of [
  [
    'ordinary conditions and IP chooser',
    {
      addition: [
        { field: 'level', operator: '=', value: ['ERROR'] },
        { field: 'ignored', disabled: true, value: [] },
        { field: '_ip-select_', value: [{ ips: ['127.0.0.1'] }] },
      ],
      commonFilterAddition: [{ field: 'service', operator: '=', value: ['api'] }],
    },
  ],
  ['union index', { union: true }],
  ['scene and APM scope', { scene: true, apm: true }],
  [
    'SQL with common conditions',
    { searchMode: 'sql', commonFilterAddition: [{ field: 'service', operator: '=', value: ['api'] }] },
  ],
  [
    'chart extension parameters',
    {
      searchMode: 'sqlChart',
      extendParams: { chart_params: { sql: 'SELECT count(*) FROM logs' }, aggregation: 'count' },
    },
  ],
]) {
  test(`bookmark migration retains actual V2 request: ${name}`, async () => {
    const source = mountScript(sourceFile, options);
    const target = mountScript(nativeFile, options);
    for (const current of [source, target]) {
      Object.assign(current.vm.favoriteData.value, {
        name: 'test-favorite',
        group_id: 2,
        id: 17,
        display_fields: ['log'],
        is_enable_display_fields: true,
      });
      await current.vm.handleCreateRequest();
    }
    assert.deepEqual(target.calls, source.calls);
    assert.equal(target.calls[0][0], 'favorite/createFavorite');
  });
}
test('TDesign validation error lists do not submit either favorite or group', async () => {
  const { vm, calls } = mountScript(nativeFile);
  vm.popoverFormRef.value = { validate: async () => ({ name: [{ result: false }] }) };
  vm.checkInputFormRef.value = { validate: async () => ({ groupName: [{ result: false }] }) };
  vm.handleSubmitFormData();
  vm.handleCreateGroup();
  await nextTick();
  await nextTick();
  assert.deepEqual(calls, []);
});
test('valid native form retains default unfiled group and source save route', async () => {
  const { vm, calls } = mountScript(nativeFile);
  vm.popoverFormRef.value = { validate: async () => true };
  vm.favoriteData.value.group_id = undefined;
  vm.handleSubmitFormData();
  await nextTick();
  await nextTick();
  assert.equal(calls[0][1].data.group_id, 2);
});
test('explicit cancel resets the same source draft and notifies the parent', async () => {
  const { vm, events } = mountScript(nativeFile);
  vm.popoverFormRef.value = { clearValidate() {} };
  vm.checkInputFormRef.value = { clearValidate() {} };
  vm.favoriteData.value.name = 'draft';
  vm.verifyData.value.groupName = 'draft-group';
  vm.popoverShow.value = true;
  vm.handleCancelRequest();
  await nextTick();
  assert.equal(vm.popoverShow.value, false);
  assert.equal(vm.favoriteData.value.name, '');
  assert.equal(vm.favoriteData.value.group_id, undefined);
  assert.equal(vm.verifyData.value.groupName, '');
  assert.deepEqual(events, [['instanceShow', false]]);
});
