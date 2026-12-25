/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = path => new URL(`../src/${path}`, import.meta.url);
const authority = loadTypeScript(source('shared/lib/authority-map.ts'));
const previousWindow = globalThis.window;
let utils;
try {
  const translate = value => value;
  globalThis.window = { $t: translate, mainComponent: { $t: translate } };
  utils = loadTypeScript(source('features/collection/current/utils.ts'), {
    '@/shared/utils/typed-record': loadTypeScript(source('shared/utils/typed-record.ts')),
    '@/shared/lib/util': {},
    './save-failure': {},
    'tdesign-vue-next': {},
  });
} finally {
  globalThis.window = previousWindow;
}

function createHarness() {
  const routes = [], applications = [];
  const { getCollectionNameOperation, useCollectList } = loadTypeScript(
    source('features/collection/current/hook/useCollectList.ts'),
    {
      '../utils': utils,
      '@/shared/lib/authority-map': authority,
      '@/shared/lib/util': {},
      '@/app/state/domains/application-store': {
        useApplicationStore: () => ({
          spaceUid: 'unit-space',
          async getApplyData(data) { applications.push(data); return {}; },
          updateState() {},
        }),
      },
      '@/app/state/domains/globals-store': {},
      '@/app/state/domains/collection-store': { useCollectionStore: () => ({ setCurCollect() {} }) },
      'vue-router': {
        useRoute: () => ({ name: 'collection-item-list' }),
        useRouter: () => ({ resolve: route => { routes.push(route); return { href: '/unit-route' }; } }),
      },
    },
  );
  return { getCollectionNameOperation, routes, applications, ...useCollectList() };
}

const existing = {
  log_access_type: 'linux', collector_config_id: 1, index_set_id: 2, storage_cluster_id: 3,
  table_id: 'unit.logs', status: 'success', is_editable: true,
  permission: {
    [authority.VIEW_COLLECTION_AUTH]: true,
    [authority.MANAGE_COLLECTION_AUTH]: true,
    [authority.MANAGE_INDICES_AUTH]: true,
  },
};
const draft = { ...existing, log_access_type: 'custom_report', storage_cluster_id: -1, table_id: '' };

test('only name actions with a viable detail or edit destination are enabled', () => {
  const { getCollectionNameOperation } = createHarness();
  for (const [row, expected] of [
    [existing, 'view'],
    [{ ...existing, status: 'TERMINATED', is_editable: false }, 'view'],
    [draft, 'edit'],
    [{ ...draft, is_editable: false }, null],
    [{ ...draft, status: 'TERMINATED' }, null],
    [{ ...draft, collector_config_id: '' }, null],
    [{ ...existing, table_id: '', is_editable: false }, null],
    [{ ...existing, table_id: '', is_editable: true }, 'view'],
    [{ ...draft, log_access_type: 'es', collector_config_id: '', is_editable: false }, 'view'],
    [{ ...draft, log_access_type: 'bkdata', index_set_id: '' }, null],
  ]) {
    assert.equal(getCollectionNameOperation(row), expected, JSON.stringify(row));
  }
});

test('enabled name actions preserve detail, edit fallback, index source, and permission requests', async () => {
  const { getCollectionNameOperation, operateHandler, routes, applications } = createHarness();
  const priorWindow = globalThis.window;
  const opened = [];
  globalThis.window = { open: (...args) => opened.push(args) };
  try {
    const activate = row => operateHandler(row, getCollectionNameOperation(row), row.log_access_type, 4);
    await activate(existing);
    await activate(draft);
    await activate({ ...existing, table_id: '' });
    await activate({ ...draft, log_access_type: 'bkdata', collector_config_id: '' });
    await activate({ ...existing, permission: {} });

    assert.deepEqual(routes.map(route => [route.name, route.params.collectorId, route.query.indexSetId]), [
      ['manage-collection', '1', '4'],
      ['collectEdit', '1', '4'],
      ['collectEdit', '1', undefined],
      ['manage-collection', '2', '4'],
    ]);
    assert.equal(opened.length, routes.length);
    assert.deepEqual(opened[0], ['/unit-route', '_blank', 'noopener,noreferrer']);
    assert.deepEqual(applications, [{
      action_ids: [authority.VIEW_COLLECTION_AUTH],
      resources: [{ type: 'collection', id: 1 }],
    }]);
  } finally {
    globalThis.window = priorWindow;
  }
});
