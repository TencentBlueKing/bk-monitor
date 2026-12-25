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
import test from 'node:test';
import { setImmediate } from 'node:timers/promises';
import ts from 'typescript';
import * as vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

const source = path => new URL(`../src/${path}`, import.meta.url);
const permission = loadTypeScript(source('platform/http/permission.ts'));
const jsx = { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' };
const shared = {
  '@/app/state/domains/application-store': { useApplicationStore: () => ({ storage: {} }) },
  '@/app/state/store.type.ts': { BK_LOG_STORAGE: {} },
  '@/platform/http/permission': permission,
  '@/shared/ui/common/permission-notice.vue': 'PermissionNotice',
};

for (const feature of ['sharing', 'data-id']) {
  test(`${feature}: denied links stay local and only explicit retry reads again`, async () => {
    const calls = [];
    const targets = [];
    const component = loadTypeScript(source(`features/${feature}/index.tsx`), {
      ...shared,
      vue: { ...vue, onMounted: hook => hook() },
      'vue-router': {
        useRoute: () => ({ params: { linkId: 'example', id: 'example' } }),
        useRouter: () => ({ push: target => targets.push(target) }),
      },
      '@/app/state/domains/retrieve-store': {},
      '@/platform/services': { ServicesInstance: createServiceFixture(async (operation, params, config) => {
        calls.push(config);
        if (calls.length > 1) return { result: false, message: 'other' };
        if (feature === 'sharing') throw { response: { status: 403 } };
        return { result: false, code: '4003' };
      }) },
    }, jsx).default;
    const render = component.setup();
    await setImmediate();
    assert.deepEqual(calls, [{ catchIsShowMessage: false, permissionMode: 'local' }]);
    const notice = render().children[0];
    assert.equal(notice.type, 'PermissionNotice');
    assert.ok(notice.props.failure);
    notice.props.onRetry();
    await setImmediate();
    assert.equal(calls.length, 2);
    assert.equal(render().children[0].type, 'log-illustrated-exception');
    assert.deepEqual(targets, []);
  });
}

test('Grok reports a denied updater filter only when the list has no permission notice of its own', async t => {
  const report = t.mock.fn();
  permission.installPermissionReporter(report);
  t.after(() => permission.installPermissionReporter(undefined));
  for (const scenario of ['list-denied', 'unmounted', 'filter-only']) {
    let mount, dispose;
    const component = loadTypeScript(source('features/grok/current/index.tsx'), {
      ...shared,
      vue: { ...vue, onMounted: fn => { mount = fn; }, onBeforeUnmount: fn => { dispose = fn; } },
      'lodash-es': { debounce: fn => Object.assign(fn, { cancel() {} }) },
      'tdesign-vue-next': {},
      '@/shared/ui/dialog/show-confirmation': {},
      '@/shared/composables/use-locale': { t: key => key },
      '@/shared/composables/use-utils': () => ({ formatResponseListTimeZoneString: rows => rows }),
      '@/features/retrieval/core/tenant-manager': { tenantManager: { on() {}, off() {} } },
      '@/features/management/manage-v2/hooks/use-adaptive-pagination': () => ({ limit: vue.ref(10) }),
      './grok-slider': {}, './grok-table': {},
      '@/platform/services': { ServicesInstance: { grok: {
        getGrokList: async () => {
          if (scenario === 'list-denied') throw { code: 4003 };
          return { data: { list: [], total: 0 } };
        },
        getUpdatedByList: async () => { throw { code: 4005 }; },
      } } },
    }, jsx).default;
    component.setup();
    mount();
    if (scenario === 'unmounted') dispose();
    await setImmediate();
    assert.equal(report.mock.callCount(), scenario === 'filter-only' ? 1 : 0);
    if (scenario !== 'unmounted') dispose();
  }
  assert.equal(report.mock.calls[0].arguments[0].code, '4005');
});

test('Grok suggestions ignore stale denials and clear permission state on retry', async t => {
  const requests = [];
  const component = loadTypeScript(source('features/grok/current/components/grok-popover-list.tsx'), {
    ...shared,
    '@/shared/ui/empty-status/index.vue': 'EmptyStatus',
    '@/shared/composables/use-locale': { t: value => value },
    '@/shared/lib/util': { getOsCommandLabel: () => 'key' },
    '@/app/skeleton/item-skeleton': 'Skeleton',
    'tdesign-vue-next': { Button: 'Button' },
    '@/platform/services': { ServicesInstance: createServiceFixture((operation, params, config) => {
      const request = Promise.withResolvers();
      requests.push({ ...request, config });
      return request.promise;
    }) },
  }, jsx).default;
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const api = {};
  const render = scope.run(() => component.setup({ visible: true }, { expose: methods => Object.assign(api, methods) }));
  const empty = () => render().children[0].children[1].children.find(node => node?.props?.class === 'bklog-table-empty-region').children[0];
  const latest = api.fetchGrokList();
  requests[1].resolve({ data: { list: [] } });
  await latest;
  requests[0].reject({ status: 403 });
  await setImmediate();
  assert.equal(empty().props.permissionFailure, undefined);
  const denied = api.fetchGrokList();
  requests[2].reject({ code: '4005' });
  await denied;
  assert.equal(empty().props.permissionFailure.code, '4005');
  const retry = empty().props.onOperation('refresh');
  requests[3].resolve({ data: { list: [] } });
  await retry;
  assert.equal(empty().props.permissionFailure, undefined);
  assert.ok(requests.every(request => request.config.permissionMode === 'local'));
});
