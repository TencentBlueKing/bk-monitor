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
import { effectScope, nextTick, reactive } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const root = new URL('../src/features/collection/composables/', import.meta.url);
const shared = {
  '@/shared/lib/authority-map': loadTypeScript(new URL('../src/shared/lib/authority-map.ts', import.meta.url)),
  '@/shared/composables/use-locale': () => ({ t: text => text }),
};
const row = {
  collector_config_id: 1, index_set_id: 2, table_id: 'fixture.table', bkdata_index_set_ids: [],
  status: 'success', is_active: true,
};
const createAccess = { action_ids: ['create_collection_v2'], resources: [{ type: 'space', id: 'fixture-space' }] };
const manageAccess = { action_ids: ['manage_collection_v2'], resources: [{ type: 'collection', id: 1 }] };

function collectedHarness({ count = 1, page = 2, routeName = 'collection-item', deleted = true } = {}) {
  const calls = [];
  const store = {
    async getApplyData(payload) {
      calls.push(['apply', payload]);
      return { data: { apply_url: '/apply' } };
    },
    updateState: data => calls.push(['update', data]),
    async checkAllowed(payload) {
      calls.push(['check', payload]);
      return { isAllowed: true };
    },
  };
  const request = async (...args) => {
    calls.push(args);
    return { result: deleted };
  };
  const model = reactive({
    spaceUid: 'fixture-space', isAllowedCreate: true, isTableLoading: false, collectProject: {},
    collectList: Array.from({ length: count }, () => ({})), pagination: { current: page, limit: 10 },
    leaveCurrentPage: (item, op) => calls.push(['navigate', structuredClone(item), op]),
    requestData: () => calls.push(['reload']),
    stopStatusPolling: () => calls.push(['stop-polling']),
  });
  const { useCollectedItems } = loadTypeScript(new URL('use-collected-items.ts', root), {
    ...shared,
    'vue-router': { useRoute: () => ({ name: routeName }) },
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/platform/services': { ServicesInstance: createServiceFixture(request) },
  });
  return { model, calls, store, hook: useCollectedItems(() => model) };
}

// Expected click results for active, terminated, inactive and missing-table rows, respectively.
// Storage and clone expose the table ID itself when enabled.
const enabled = [true, true, true, true];
const needsTable = ['fixture.table', 'fixture.table', 'fixture.table', undefined];
const incomplete = '请先完成采集接入';
const operations = [
  ['add', createAccess, enabled],
  ['view', { action_ids: ['view_collection_v2'], resources: [{ type: 'collection', id: 1 }] }, enabled],
  ['status', manageAccess, enabled],
  ['search', { action_ids: ['search_log_v2'], resources: [{ type: 'indices', id: 2 }] }, [true, true, false, true], incomplete],
  ['edit', manageAccess, enabled],
  ['field', manageAccess, enabled],
  ['start', manageAccess, enabled],
  ['stop', manageAccess, enabled],
  ['delete', manageAccess, [false, false, true, false]],
  ['clone', manageAccess, needsTable, incomplete],
  ['storage', manageAccess, needsTable, incomplete],
  ['clean', manageAccess, [true, true, true, false], incomplete],
  ['masking', manageAccess, enabled],
  ['report', manageAccess, enabled],
];

for (const [operation, access, [active, terminated, inactive, missing], terminatedTip = '--'] of operations) {
  test(`collection ${operation}: disabled actions, navigation and permission requests`, async () => {
    const { hook, calls, model } = collectedHarness();
    const tip = operation === 'delete' ? '删除前请先停用' : '--';
    const { table_id, ...withoutTable } = row;
    for (const [variant, data, clickable, message, allowed] of [
      ['allowed', row, active, tip, true],
      ['denied', row, active, tip, false],
      ['terminated', { ...row, status: 'terminated' }, terminated, operation === 'delete' ? tip : terminatedTip, true],
      ['inactive', { ...row, is_active: false }, inactive, tip, true],
      ['no-table', withoutTable, missing, operation === 'clean' ? incomplete : tip, true],
      ['inactive denied', { ...row, is_active: false }, inactive, tip, false],
    ]) {
      model.isAllowedCreate = allowed;
      const item = { ...data, permission: allowed ? { [access.action_ids[0]]: true } : {} };
      const expected = !clickable ? [] : allowed
        ? [['navigate', structuredClone(item), operation]]
        : [['apply', access], ['update', { authDialogData: { apply_url: '/apply' } }]];
      assert.equal(hook.getOperatorCanClick(item, operation), clickable, variant);
      assert.equal(hook.getDisabledTipsMessage(item, operation), message, variant);
      const pending = hook.operateHandler(item, operation);
      assert.equal(model.isTableLoading, Boolean(clickable && !allowed), variant);
      await pending;
      assert.deepEqual(calls.splice(0), expected, variant);
      assert.equal(model.isTableLoading, false, variant);
    }
  });
}

test('deletion corrects the last page before reloading and stops polling only on collection page changes', async () => {
  for (const [options, current, effects] of [
    [{ count: 1, page: 2 }, 1, [['stop-polling'], ['reload']]],
    [{ count: 1, page: 1 }, 1, [['reload']]],
    [{ count: 2, page: 2 }, 2, [['reload']]],
    [{ routeName: 'other' }, 1, [['reload']]],
    [{ deleted: false }, 2, []],
  ]) {
    const { model, hook, calls } = collectedHarness(options);
    hook.requestDeleteCollect(row);
    await nextTick();
    assert.deepEqual(calls.splice(0), [['collect/deleteCollect', { params: { collector_config_id: 1 } }], ...effects]);
    assert.deepEqual(model.pagination, { current, limit: 10 });
    hook.handleLimitChange(20);
    hook.handleLimitChange(20);
    assert.deepEqual(model.pagination, { current: 1, limit: 20 });
    model.isAllowedCreate = false;
    await hook.checkCreateAuth();
    assert.deepEqual(calls, [['reload'], ['check', createAccess]]);
    assert.equal(model.isAllowedCreate, true);
  }
});

test('permission failures deny creation and dismiss loading without navigating or opening a dialog', async t => {
  const { model, hook, store, calls } = collectedHarness();
  const failure = new Error('permission unavailable');
  const warn = t.mock.method(console, 'warn', () => {});
  store.checkAllowed = store.getApplyData = async () => { throw failure; };
  await hook.checkCreateAuth();
  assert.equal(model.isAllowedCreate, false);
  await hook.operateHandler({}, 'add');
  assert.equal(model.isTableLoading, false);
  assert.deepEqual(calls, []);
  assert.deepEqual(warn.mock.calls.map(call => call.arguments), [[failure], [failure]]);
});

const exclusive = {
  storage_cluster_id: 1, is_platform: false, permission: {},
  setup_config: { retention_days_default: 7, retention_days_max: 30 },
};
const platform = {
  storage_cluster_id: 2, is_platform: true, enable_hot_warm: true, permission: { manage_es_source_v2: true },
  setup_config: {
    retention_days_default: 14, retention_days_max: 30, number_of_replicas_default: 2,
    number_of_replicas_max: 5, es_shards_default: 3, es_shards_max: 10,
  },
};
const day = id => ({ id, name: `${id}天` });
const storageRequest = [
  'collect/getStorage', { query: { bk_biz_id: 1, data_link_id: 3, cluster_type: 'es' } }, { catchIsShowMessage: false, permissionMode: 'local' },
];

function storageHarness(t, edit, failure) {
  const calls = [];
  const scope = effectScope();
  t.after(() => scope.stop());
  const store = {
    async getApplyData(payload) {
      calls.push(['apply', payload]);
      return { data: { apply_url: '/apply' } };
    },
  };
  const request = async (...args) => {
    calls.push(args);
    if (failure) throw failure;
    return { data: structuredClone([exclusive, platform]) };
  };
  const model = reactive({
    bkBizId: 1, curCollect: { data_link_id: 3 }, clusterType: 'es',
    formData: { storage_cluster_id: '', allocation_min_days: '0', retention: '42', storage_replies: 4, es_shards: 6 },
    storageList: [], clusterList: [], exclusiveList: [], selectedStorageCluster: { setup_config: {} },
    editStorageClusterID: edit ? 2 : '', replicasMax: 0, shardsMax: 1,
    customRetentionDay: '', customHotDataDay: '', retentionDaysList: [], hotDataDaysList: [],
    globalsData: { storage_duration_time: [1, 7, 14, 30, 60].map(day) }, basicLoading: false,
    $el: { click: () => calls.push(['close-dropdown']) },
    messageWarn: message => calls.push(['warn', message]),
    messageError: message => calls.push(['error', message]),
  });
  const { useStorageClusterForm } = loadTypeScript(new URL('use-storage-cluster-form.ts', root), {
    ...shared,
    'vue-router': { useRouter: () => ({}) },
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/platform/services': { ServicesInstance: createServiceFixture(request) },
    '@/shared/lib/collector-api-error': { showClusterSelectError: error => calls.push(['storage-error', error]) },
  });
  const hook = scope.run(() => useStorageClusterForm(() => model));
  hook.startStorageWatching();
  return { model, hook, calls };
}

test('storage request errors use the cluster-specific feedback without populating lists', async t => {
  const failure = new Error('storage unavailable');
  const { hook, model, calls } = storageHarness(t, false, failure);
  await hook.getStorage();
  assert.deepEqual(calls, [storageRequest, ['storage-error', failure]]);
  assert.deepEqual([model.storageList, model.clusterList, model.exclusiveList], [[], [], []]);
});

for (const edit of [false, true]) {
  test(`storage permissions, defaults, custom expiry and hot-data limits: edit=${edit}`, async t => {
    const { model, hook, calls } = storageHarness(t, edit);
    const { window, document } = globalThis;
    t.after(() => Object.assign(globalThis, { window, document }));
    globalThis.window = { open: (...args) => calls.push(['open', ...args]) };
    globalThis.document = { body: { click: () => calls.push(['close-days']) } };
    await hook.getStorage();
    model.formData.storage_cluster_id = 2;
    await nextTick();
    await nextTick();
    const days = [1, 7, 14, 30].map(day);
    const expected = {
      storageList: [platform, exclusive], clusterList: [platform], exclusiveList: [exclusive],
      selectedStorageCluster: platform, replicasMax: 5, shardsMax: 10, basicLoading: false,
      customRetentionDay: '', customHotDataDay: '', retentionDaysList: [...days], hotDataDaysList: days,
      formData: {
        storage_cluster_id: 2, allocation_min_days: '14', retention: edit ? '42' : 14,
        storage_replies: edit ? 4 : 2, es_shards: edit ? 6 : 3,
      },
    };
    function checkState(...effects) {
      assert.deepEqual(calls.splice(0), effects);
      for (const [key, value] of Object.entries(expected)) assert.deepEqual(model[key], value, key);
    }
    checkState(storageRequest);
    for (const [input, effect] of [
      ['15', ['close-days']],
      ['60', ['error', '最大自定义天数为30']],
      ['0', ['error', '请输入有效数值']],
      ['invalid', ['error', '请输入有效数值']],
      ['-1', ['close-days']],
    ]) {
      model.customRetentionDay = input;
      hook.enterCustomDay(input, 'retention');
      await nextTick();
      // The current form accepts nonzero negative values; preserve that observable behavior.
      if (input === '15' || input === '-1') {
        expected.formData.retention = input;
        expected.retentionDaysList.push(day(input));
      }
      checkState(effect);
    }
    model.formData.allocation_min_days = '100';
    await nextTick();
    await nextTick();
    expected.formData.allocation_min_days = '-1';
    checkState(['warn', '过期时间不能大于存储天数']);
    hook.changeCopyNumber('');
    hook.changeShardsNumber('');
    expected.formData.storage_replies = 2;
    expected.formData.es_shards = 3;
    const pending = hook.applySearchAccess(platform);
    assert.equal(model.basicLoading, true);
    await pending;
    checkState(
      ['close-dropdown'],
      ['apply', { action_ids: ['manage_es_source_v2'], resources: [{ type: 'es_source', id: 2 }] }],
      ['open', '/apply', '_blank', 'noopener,noreferrer'],
    );
  });
}
