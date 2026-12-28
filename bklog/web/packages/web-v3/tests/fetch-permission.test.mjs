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
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = path => new URL(`../src/${path}`, import.meta.url);

function setup(t, responses) {
  for (const [name, value] of Object.entries({ window: {}, document: { cookie: '' } })) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, name);
    globalThis[name] = value;
    t.after(() => previous ? Object.defineProperty(globalThis, name, previous) : delete globalThis[name]);
  }
  const fetch = t.mock.method(globalThis, 'fetch', async () => responses.shift());
  const permission = loadTypeScript(source('platform/http/permission.ts'));
  const failures = [];
  permission.installPermissionReporter(failure => failures.push(failure));
  const request = loadTypeScript(source('platform/request/index.ts'), {
    '@/platform/http/permission': permission,
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/platform/i18n/i18n': { getLocale: () => 'en' },
    '@/shared/global/utils/path': { join: (base, path) => base + path },
    '@/shared/lib/util': { random: () => 'a' },
  });
  const args = { url: '/example', onPermissionFailure: permission.reportPermissionFailure };
  return { args, failures, fetch, permission, request };
}

test('Fetch preserves resolved JSON and reports only opted-in failures once', async t => {
  const denied = { result: false, code: 4003 };
  const { args, failures, request } = setup(t, [
    Response.json(denied), Response.json(denied, { status: 403 }), Response.json({ result: true }),
    Response.json(denied, { status: 401 }), Response.json(denied),
  ]);
  assert.deepEqual(await request.requestJson({ url: args.url }), denied);
  assert.equal(failures.length, 0);
  assert.deepEqual(await request.requestJson(args), denied);
  assert.equal(failures[0].code, '4003');
  assert.equal(failures[0].status, 403);
  assert.equal((await request.requestJson(args)).result, true);
  await request.requestJson(args);
  await request.requestJson({ ...args, signal: AbortSignal.abort() });
  assert.equal(failures.length, 1);
});

test('Fetch leaves downloads unread and preserves text and invalid JSON behavior', async t => {
  const download = new Response('file');
  const restricted = new Response('restricted', { status: 403 });
  const { args, failures, request } = setup(t, [
    download, restricted, Response.json({ code: '4005' }), new Response('invalid', { status: 403 }),
  ]);
  assert.equal(await request.requestBlob(args), download);
  assert.equal(download.bodyUsed, false);
  assert.equal(await (await download.blob()).text(), 'file');
  assert.equal(await request.requestBlob(args), restricted);
  assert.equal(restricted.bodyUsed, false);
  assert.equal(failures[0].status, 403);
  assert.equal(await request.requestText(args), '{"code":"4005"}');
  assert.equal(failures[1].code, '4005');
  await assert.rejects(request.requestJson(args), SyntaxError);
  assert.equal(failures.length, 3);
});

test('A failed permission notification does not replace the response or its parse error', async t => {
  const { args, request } = setup(t, [Response.json({ code: 4003 }), new Response('invalid', { status: 403 })]);
  const warning = t.mock.method(console, 'warn', () => {});
  args.onPermissionFailure = () => { throw new Error('notification failed'); };
  assert.equal((await request.requestJson(args)).code, 4003);
  await assert.rejects(request.requestJson(args), SyntaxError);
  assert.equal(warning.mock.callCount(), 2);
});

test('diagnostic 403 keeps the Fetch body and stops the AI chain without an application prompt', async t => {
  const body = { message: 'request validation failed' };
  const { args, failures, fetch, permission, request } = setup(t, [
    Response.json(body, { status: 403 }), Response.json(body, { status: 403 }),
  ]);
  assert.deepEqual(await request.requestJson(args), body);
  const { requestAIResult } = loadTypeScript(source('shared/global/ai-assitant/ai-request.tsx'), {
    '@/platform/i18n/i18n': { t: key => key },
    '@/platform/http/permission': permission,
    '@/platform/request/index': request,
  });
  await assert.rejects(requestAIResult({}), error => error.message === body.message && !error.permissionFailure);
  assert.equal(fetch.mock.callCount(), 2);
  assert.deepEqual(failures, []);
});

test('AI stops at the denied step, including HTTP failures without a result field', async t => {
  const { failures, fetch, permission, request } = setup(t, [
    Response.json({ result: true, data: { session_code: 'test' } }),
    Response.json({}, { status: 403 }),
    Response.json({ result: false, code: '9900403', message: 'denied' }),
  ]);
  const { requestAIResult } = loadTypeScript(source('shared/global/ai-assitant/ai-request.tsx'), {
    '@/platform/i18n/i18n': { t: key => key },
    '@/platform/http/permission': permission,
    '@/platform/request/index': request,
  });
  await assert.rejects(requestAIResult({}), error => error.permissionFailure.status === 403);
  assert.equal(fetch.mock.callCount(), 2);
  await assert.rejects(requestAIResult({}), error => error.message === 'permission_unknown_subject' && error.permissionFailure.code === '9900403');
  assert.equal(failures.length, 2);
  assert.equal(fetch.mock.callCount(), 3);
});
