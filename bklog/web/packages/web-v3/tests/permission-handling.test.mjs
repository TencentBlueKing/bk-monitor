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

import test from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const root = new URL('../src/', import.meta.url);
const load = (path, deps) => loadTypeScript(new URL(path, root), deps);
const { parsePermissionFailure: parse, permissionEvent } = load('platform/http/permission.ts');
const { checkPermission, checkPermissionList, loadPermission, permissionScope, permissionTarget, permissionRows, requestPermission, presentPermission } = load('shared/lib/permission-actions.ts');
const settings = { BK_IAM_URL: 'https://iam.example.invalid/', BK_IAM_APPLY_URL: '/center', location: { origin: 'https://example.invalid' } };
const context = { source: 'extract/getExplorerList' };
const permission = { actions: [{ name: 'read' }] };

test('a shared denial code cannot establish the system, the subject or an application link', () => {
  for (const code of ['9900403', 9900403]) {
    const body = { code, result: false, data: { apply_url: '/apply' } };
    const unknown = parse(body);
    assert.equal(unknown.subject, 'unknown');
    assert.equal(unknown.system, 'unknown');
    assert.deepEqual(permissionTarget(unknown, settings), { url: 'https://example.invalid/center', exact: false });
    assert.equal(permissionTarget(unknown, {}), undefined);
    const job = parse({ ...body, message: '[JOB-API] denied' });
    assert.equal(job.system, 'job');
    assert.equal(job.subject, 'unknown');
    const operator = parse({ ...body, message: '策略中的执行人缺少权限' }, context);
    assert.equal(operator.subject, 'operator');
    assert.equal(permissionTarget(operator, settings), undefined);
    assert.equal('message' in operator, false);
    const iam = parse({ ...body, permission }, context);
    assert.equal(iam.system, 'iam');
    assert.equal(iam.subject, 'current');
    assert.deepEqual(permissionTarget(iam, settings), { url: '/apply', exact: true });
  }
  assert.equal(permissionEvent(4003), 'show-apply-perm');
  assert.equal(permissionEvent('4005'), 'show-apply-perm-modal');
});

test('IAM envelopes preserve the legacy action and resource chains, including nested permission data', () => {
  const actions = [{ id: 'read', name: 'Read', related_resource_types: [
    { instances: [[{ type_name: 'Group', name: 'A', id: 'a' }], [{ type_name: 'Group', name: 'B', id: 'b' }]] },
  ] }];
  const detail = { system_name: 'Example', actions };
  for (const input of [
    { permission: detail, data: { apply_url: '/apply' } },
    { data: { permission: detail, apply_url: '/apply' } },
    { permission: {}, data: { apply_data: detail, apply_url: '/apply' } },
    { apply_data: detail, apply_url: '/apply' },
  ]) {
    const failure = parse({ code: '9900403', ...input }, context);
    assert.equal(failure.system, 'iam');
    assert.deepEqual(permissionTarget(failure, settings), { url: '/apply', exact: true });
    assert.deepEqual(permissionRows(failure, true), [
      { rowKey: 0, system: 'Example', permission: 'Read', sources: ['Group：[a] A', 'Group：[b] B'] },
    ]);
  }
  const idOnly = parse({ code: 9900403, permission: { actions: [{ id: 'read' }] } });
  assert.equal(permissionRows(idOnly)[0].permission, 'read');
  const operator = parse({ code: 9900403, message: '策略中的执行人缺少权限', data: { permission: detail, apply_url: '/apply' } }, context);
  assert.equal(permissionTarget(operator, settings), undefined);
  const marker = { system_id: 'bk_job' };
  for (const [outer, inner] of [[marker, detail], [detail, marker]]) {
    const job = parse({ code: '9900403', permission: outer, data: { permission: inner, apply_url: '/apply' } }, context);
    assert.equal(job.system, 'job');
    assert.equal(job.subject, 'unknown');
    assert.equal(job.apply_url, undefined);
  }
});

test('the denied page preserves legacy group application while configured IAM entries take precedence', () => {
  const center = { BK_IAM_URL: 'https://iam.example.invalid/base/' };
  assert.equal(permissionTarget(undefined, center).url, 'https://iam.example.invalid/base/apply-join-user-group');
  assert.equal(permissionTarget(undefined, { ...center, BK_IAM_APPLY_URL: '/permission/apply', location: settings.location }).url,
    'https://example.invalid/permission/apply');
  assert.equal(permissionTarget(undefined, {}), undefined);
  assert.equal(permissionTarget(parse({ code: 9900403 }), center).url, center.BK_IAM_URL);
});

test('success, cancellation, login, tenant mismatch and ordinary errors never trigger applications', () => {
  for (const input of [
    { result: true, code: 4003 }, { code: 0, permission }, { code: 500, message: '9900403 无权限' },
    { status: 401, code: 4005 }, { response: { status: 403, data: { code: '3641001' } } },
    { code: 9900403, name: 'AbortError' }, { __CANCEL__: true, status: 403 },
    { code: 'ERR_CANCELED', response: { status: 403 } }, { result: false, permission: { actions: [null] } },
  ]) assert.equal(parse(input), undefined);
  const restricted = parse(null, { status: 403 });
  assert.equal(restricted.kind, 'restricted');
  assert.equal(permissionTarget(restricted, settings), undefined);
  const data = { apply_url: 'https://iam.example.invalid/apply', apply_data: permission };
  assert.equal(permissionTarget(parse({ result: false, data }), settings).exact, true);
  for (const apply_url of ['//other.invalid', 'javascript:alert(0)', 'https://other.invalid', '/\\other.invalid', '${URL}']) {
    assert.equal(permissionTarget({ apply_url }, settings).exact, false);
    assert.equal(permissionTarget({ apply_url }, {}), undefined);
  }
  assert.deepEqual(permissionRows({ apply_data: { actions: [null, { name: 'read' }] } })[0].sources, []);
});

test('preflight survives query normalization but not resource, route or tenant changes', async t => {
  const previous = globalThis.window;
  const location = { hash: '#/list?collectorId=A&indexId=B&page=1' };
  globalThis.window = { location };
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  const store = {
    spaceUid: 'space', userMeta: { bk_tenant_id: 'first' },
    async checkAllowed() {
      location.hash = '#/list?spaceUid=space&indexId=B&collectorId=A&page=2&keyword=x';
      return { isAllowed: true };
    },
  };
  const current = permissionScope(store);
  assert.equal((await checkPermission(store, {})).isAllowed, true);
  assert.equal(current(), true);
  const normalized = location.hash;
  for (const hash of [
    normalized.replace('indexId=B', 'indexId=C'), normalized.replace('collectorId=A', 'collectorId=C'),
    normalized.replace('spaceUid=space', 'spaceUid=other'), normalized.replace('/list', '/detail'),
    `${normalized}&unionList=other`, `${normalized}&hl=1`, `${normalized}&unknownResource=C`,
  ]) {
    location.hash = hash;
    assert.equal(current(), false, hash);
  }
  location.hash = normalized;
  const pending = checkPermission(store, {});
  store.userMeta.bk_tenant_id = 'second';
  await assert.rejects(pending, { name: 'AbortError' });
  assert.equal(current(), false);
});

test('a diagnostic 403 is not an application; codes and IAM actions still take precedence', () => {
  const context = { status: 403 };
  const ordinary = { result: false, message: 'request validation failed' };
  assert.equal(parse(ordinary, context), undefined);
  assert.equal(parse({ response: { status: 403, data: ordinary } }), undefined);
  assert.equal(parse({ code: 'OTHER' }, context), undefined);
  assert.equal(parse({ ...ordinary, code: 9900403 }, context).kind, 'permission');
  assert.equal(parse({ ...ordinary, permission }, context).subject, 'current');
  assert.equal(parse(new SyntaxError('invalid'), context).kind, 'restricted');
});

test('batch decisions cover the requested actions once each and may arrive out of order', async () => {
  const read = { action_id: 'read', is_allowed: true };
  const write = { action_id: 'write', is_allowed: false };
  const check = data => checkPermissionList({ checkAllowed: async () => ({ data }) }, { data: { action_ids: ['read', 'write'] } });
  assert.deepEqual((await check([write, read])).data, [write, read]);
  for (const data of [[read], [read, read], [read, { ...write, action_id: 'other' }], [{ is_allowed: true }, { is_allowed: true }]]) {
    await assert.rejects(check(data), /Invalid permission/);
  }
});

test('preflight fetches only a denied action, reuses data, and never turns request failure into approval', async t => {
  const getApplyData = t.mock.fn(async () => ({ data: { apply_url: '/apply' } }));
  const auth = { getApplyData, checkAllowed: async () => ({ data: [{ is_allowed: true }] }) };
  const actions = load('app/state/actions/app-actions.js', {
    '@/platform/services': { ServicesInstance: { auth } },
    '@/platform/persistence/index': { storeCacheService: { setApiCache: async () => {} } },
    '@/shared/global/utils/time': {}, '../helper.ts': {}, '../menu-config.ts': {},
  });
  const store = {
    updateState: t.mock.fn(),
    checkAndGetData: params => actions.checkAndGetDataAction(store, params),
    getApplyData: params => actions.getApplyDataAction(store, params),
  };
  const params = { action_ids: ['read'] };
  assert.equal((await checkPermission(store, params, true)).isAllowed, true);
  assert.equal(getApplyData.mock.callCount(), 0);
  auth.checkAllowed = async () => ({ data: [] });
  await assert.rejects(checkPermission(store, params, true), /Invalid permission/);
  auth.checkAllowed = async () => ({ data: [{ action_id: 'read', is_allowed: true }] });
  await assert.rejects(checkPermission(store, { action_ids: ['read', 'write'] }, true), /Invalid permission/);
  await assert.rejects(checkPermission(store, { action_ids: ['write'] }, true), /Invalid permission/);
  assert.equal(getApplyData.mock.callCount(), 0);
  auth.checkAllowed = async () => ({ data: [{ is_allowed: false }] });
  const result = await checkPermission(store, params, true);
  assert.equal(result.isAllowed, false);
  presentPermission(store, result.data);
  assert.equal(getApplyData.mock.callCount(), 1);
  assert.equal(store.updateState.mock.calls[0].arguments[0].authDialogData, result.data);
  auth.getApplyData = async () => ({ data: null });
  assert.deepEqual(await checkPermission(store, params, true), { isAllowed: false, data: {} });
  assert.deepEqual((await loadPermission(store, params)).data, {});
  auth.getApplyData = t.mock.fn(async () => { throw new Error('unavailable'); });
  await assert.rejects(requestPermission(store, params), /unavailable/);
  assert.equal(auth.getApplyData.mock.callCount(), 1);
  auth.getApplyData = async () => { store.spaceUid = 'changed'; return { data: {} }; };
  await requestPermission(store, params);
  assert.equal(store.updateState.mock.callCount(), 1);
});

test('client downloads deduplicate applications and file rejections without saving the error as a file', async t => {
  const store = { updateState: t.mock.fn(), getApplyData: t.mock.fn(async () => ({ data: {} })), storage: {} };
  const get = t.mock.fn(async () => ({ data: new Blob(['{"code":9900403}']) }));
  const { useDownloadFile } = load('features/client-logs/management/hooks/use-download-file.ts', {
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: {} },
    '@/platform/http/index': { axiosInstance: { get } },
    '@/shared/composables/use-locale': { t: key => key },
    '../../../../shared/lib/authority-map': { DOWNLOAD_FILE_AUTH: 'download' },
    '@/shared/lib/util': { blobDownload: assert.fail, readBlobRespToJson: async blob => JSON.parse(await blob.text()) },
    '../download-message': { showDownloadFailure: assert.fail, showBatchDownloadFailures: items => assert.deepEqual(items, []) },
  });
  const { downloadFiles } = useDownloadFile();
  await downloadFiles(['a', 'a', 'b'], false);
  assert.equal(store.getApplyData.mock.callCount(), 1);
  assert.equal(get.mock.callCount(), 0);
  await downloadFiles(['a', 'a', 'b'], true);
  assert.equal(get.mock.callCount(), 2);
  assert.equal(store.updateState.mock.callCount(), 2);
  assert.equal(store.updateState.mock.calls[1].arguments[0].authDialogData.subject, 'unknown');
});

test('business modules cannot reintroduce permission codes, hand-built IAM URLs or dialog writes', () => {
  const violations = [];
  for (const file of readdirSync(root, { recursive: true })) {
    if (!/\.(?:[jt]sx?|vue)$/.test(file)) continue;
    const source = readFileSync(new URL(file, root), 'utf8');
    if (file !== 'platform/http/permission.ts' && /\b(?:9900403|4003|4005)\b|show-apply-perm/.test(source)) violations.push(file);
    if (file === 'shared/lib/permission-actions.ts') continue;
    if (/BK_IAM_(?:APPLY_)?URL|apply-join-user-group|window\.open\([^)]*apply_url/.test(source)) violations.push(file);
    if (file !== 'app/state/actions/app-actions.js' && /\.(?:checkAllowed|checkAndGetData|getApplyData)\s*\(/.test(source)) violations.push(file);
    if (!['app/state/state.ts', 'shared/ui/common/auth-dialog.vue'].includes(file) && /\bauthDialogData\b/.test(source)) violations.push(file);
  }
  assert.deepEqual(violations, []);
});
