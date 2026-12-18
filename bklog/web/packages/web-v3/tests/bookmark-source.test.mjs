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
import { setImmediate } from 'node:timers/promises';
import { nextTick } from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const nativeFile = new URL(
  '../src/features/retrieval/workbench/search-bar/components/bookmark-pop.vue',
  import.meta.url,
);
const { ConditionOperator } = loadTypeScript(new URL('../src/app/state/condition-operator.ts', import.meta.url), {
  '@/shared/utils/typed-record': loadTypeScript(new URL('../src/shared/utils/typed-record.ts', import.meta.url)),
});

function mountScript({
  scene = false,
  union = false,
  apm = false,
  searchMode = 'ui',
  addition = [],
  commonFilterAddition = [],
  extendParams = {},
  response = { result: false },
} = {}) {
  const calls = [];
  const events = [];
  const messages = [];
  let refreshes = 0;
  const store = {
    spaceUid: 'test-space',
    indexId: '3',
    indexItem: { ids: ['3', '4'], pid: ['p1', 'p2'], isUnionIndex: union, scene_active: 'host' },
    favoriteList: [
      { group_id: 1, name: 'private' },
      { group_id: 2, name: 'unfiled' },
    ],
    isSceneMode: scene,
    retrieveParams: {
      table_id_conditions: [[{ field_name: 'app', op: '=', value: ['demo'] }]],
      scene_filter_values: [{ field: 'host', operator: '=', value: ['h1'] }],
    },
    async requestFavoriteList() {
      refreshes++;
    },
  };
  const component = loadScriptSetup(nativeFile, {
    ConditionOperator,
    useLocale: () => ({ $t: text => text }),
    useApplicationStore: () => store,
    ServicesInstance: createServiceFixture(async (...args) => {
      calls.push(args);
      return response;
    }),
    window: {
      __IS_MONITOR_APM__: apm,
      MONITOR_APM_APP_NAME: 'test-app',
      MONITOR_APM_SERVICE_NAME: 'test-service',
      mainComponent: { messageSuccess: message => messages.push(message) },
    },
  });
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
  return { vm, calls, events, messages, refreshCount: () => refreshes };
}

const singleIndex = { index_set_type: 'single', index_set_id: '3' };
const uiSearch = { search_mode: 'ui', keyword: '*', addition: [] };
for (const [name, options, expected] of [
  [
    'ordinary conditions and IP chooser',
    {
      addition: [
        { field: 'level', operator: '=', value: ['ERROR'] },
        { field: 'ignored', disabled: true, value: [] },
        { field: '_ip-select_', value: [{ ips: [{ ip: '192.0.2.1' }] }] },
      ],
      commonFilterAddition: [{ field: 'service', operator: '=', value: ['api'] }],
    },
    {
      ...singleIndex,
      ...uiSearch,
      addition: [
        { field: 'level', operator: '=', value: ['ERROR'], hidden_values: [], disabled: false },
        { field: 'service', operator: '=', value: ['api'] },
      ],
      ip_chooser: { ips: [{ ip: '192.0.2.1' }] },
    },
  ],
  ['union index', { union: true }, { ...uiSearch, index_set_type: 'union', index_set_ids: ['3', '4'] }],
  [
    'scene and APM scope',
    { scene: true, apm: true },
    {
      ...uiSearch,
      source_type: 'scene',
      scene_id: 'host',
      table_id_conditions: [[{ field_name: 'app', op: '=', value: ['demo'] }]],
      scene_filter_values: [{ field: 'host', operator: '=', value: ['h1'] }],
      scope: { app_name: 'test-app', service_name: 'test-service' },
    },
  ],
  [
    'SQL with common conditions',
    { searchMode: 'sql', commonFilterAddition: [{ field: 'service', operator: '=', value: ['api'] }] },
    { ...singleIndex, search_mode: 'sql', keyword: "level:ERROR AND (service = ['api'])", addition: [] },
  ],
  [
    'chart extension parameters',
    {
      searchMode: 'sqlChart',
      extendParams: { chart_params: { sql: 'SELECT count(*) FROM logs' }, aggregation: 'count' },
    },
    {
      ...singleIndex,
      search_mode: 'sqlChart',
      keyword: 'SELECT count(*) FROM logs',
      addition: [],
      chart_params: { sql: 'SELECT count(*) FROM logs' },
      aggregation: 'count',
    },
  ],
]) {
  test(`bookmark submits the expected request and keeps the draft on failure: ${name}`, async () => {
    const { vm, calls, events, messages, refreshCount } = mountScript(options);
    vm.popoverShow.value = true;
    Object.assign(vm.favoriteData.value, {
      name: 'test-favorite',
      group_id: 2,
      id: 17,
      display_fields: ['log'],
      is_enable_display_fields: true,
    });
    await vm.handleCreateRequest();
    assert.deepEqual(calls, [
      [
        'favorite/createFavorite',
        {
          params: { id: 17 },
          data: {
            name: 'test-favorite',
            group_id: 2,
            visible_type: 'public',
            display_fields: ['log'],
            is_enable_display_fields: true,
            space_uid: 'test-space',
            pid: ['p1', 'p2'],
            index_set_ids: [],
            index_set_names: [],
            ip_chooser: {},
            ...expected,
          },
        },
      ],
    ]);
    assert.equal(vm.popoverShow.value, true);
    assert.equal(vm.favoriteData.value.name, 'test-favorite');
    assert.equal(vm.favoriteData.value.group_id, 2);
    assert.equal(refreshCount(), 0);
    assert.deepEqual(events, []);
    assert.deepEqual(messages, []);
  });
}
test('TDesign validation error lists do not submit either favorite or group', async () => {
  const { vm, calls } = mountScript();
  vm.popoverFormRef.value = { validate: async () => ({ name: [{ result: false }] }) };
  vm.checkInputFormRef.value = { validate: async () => ({ groupName: [{ result: false }] }) };
  vm.handleSubmitFormData();
  vm.handleCreateGroup();
  await setImmediate();
  assert.deepEqual(calls, []);
});
test('valid form falls back to unfiled, closes and refreshes favorites after saving', async () => {
  const { vm, calls, events, messages, refreshCount } = mountScript({ response: { result: true } });
  vm.popoverFormRef.value = { validate: async () => true, clearValidate() {} };
  vm.popoverShow.value = true;
  vm.favoriteData.value.name = 'draft';
  vm.favoriteData.value.group_id = undefined;
  vm.handleSubmitFormData();
  await setImmediate();
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'favorite/createFavorite');
  assert.equal(calls[0][1].data.group_id, 2);
  assert.equal(calls[0][1].data.visible_type, 'public');
  assert.equal(vm.popoverShow.value, false);
  assert.equal(vm.favoriteData.value.name, '');
  assert.equal(vm.favoriteData.value.group_id, undefined);
  assert.equal(refreshCount(), 1);
  assert.deepEqual(messages, ['收藏成功']);
  assert.deepEqual(events, [
    ['instanceShow', false],
    ['refresh', true],
  ]);
});
test('creating a scene group refreshes favorites and selects the new group without saving a bookmark', async () => {
  const { vm, calls, events, messages, refreshCount } = mountScript({
    scene: true,
    apm: true,
    response: { result: true, data: { id: 5 } },
  });
  vm.checkInputFormRef.value = { validate: async () => true };
  vm.verifyData.value.groupName = 'new-group';
  vm.groupPopupVisible.value = true;
  vm.isShowAddGroup.value = false;
  vm.handleCreateGroup();
  await setImmediate();
  assert.deepEqual(calls, [
    [
      'favorite/createGroup',
      {
        data: {
          name: 'new-group',
          space_uid: 'test-space',
          source_type: 'scene',
          scope: { app_name: 'test-app', service_name: 'test-service' },
        },
      },
    ],
  ]);
  assert.equal(refreshCount(), 1);
  assert.equal(vm.favoriteData.value.group_id, 5);
  assert.equal(vm.groupPopupVisible.value, false);
  assert.equal(vm.isShowAddGroup.value, true);
  assert.equal(vm.verifyData.value.groupName, '');
  assert.deepEqual(messages, ['操作成功']);
  assert.deepEqual(events, []);
});
test('explicit cancel resets both drafts and validations and notifies the parent without saving', async () => {
  const { vm, events, calls, refreshCount } = mountScript();
  const cleared = [];
  vm.popoverFormRef.value = { clearValidate: () => cleared.push('favorite') };
  vm.checkInputFormRef.value = { clearValidate: () => cleared.push('group') };
  vm.favoriteData.value.name = 'draft';
  vm.verifyData.value.groupName = 'draft-group';
  vm.popoverShow.value = true;
  vm.handleCancelRequest();
  await nextTick();
  assert.equal(vm.popoverShow.value, false);
  assert.equal(vm.favoriteData.value.name, '');
  assert.equal(vm.favoriteData.value.group_id, undefined);
  assert.equal(vm.verifyData.value.groupName, '');
  assert.deepEqual(cleared, ['favorite', 'group']);
  assert.deepEqual(calls, []);
  assert.equal(refreshCount(), 0);
  assert.deepEqual(events, [['instanceShow', false]]);
});
