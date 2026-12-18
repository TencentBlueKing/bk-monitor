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
import { describe, it } from 'node:test';

import { join } from '../src/shared/global/utils/path.ts';
import { resolveUserWebApiRoot } from '../src/platform/http/user-api-root.ts';

const USERS_PATH = '/api/v3/open-web/tenant/users';
const GATEWAY_ROOT = 'https://paas.example.test/api/bk-user-web/prod';

describe('user-api-root', () => {
  it('uses the local proxy root in development', () => {
    assert.equal(resolveUserWebApiRoot({ nodeEnv: 'development' }), '/api/bk-user-web/prod');
  });

  it('normalizes protocol and trailing slash of the configured gateway root', () => {
    const root = resolveUserWebApiRoot({
      nodeEnv: 'production',
      bkUserWebApiUrl: 'http://paas.example.test/api/bk-user-web/prod/',
      bkPaasApiHost: 'https://unused.example.test',
      pageProtocol: 'https:',
    });
    assert.equal(root, GATEWAY_ROOT);
  });

  it('keeps a relative gateway root unchanged', () => {
    const root = resolveUserWebApiRoot({
      nodeEnv: 'production',
      bkUserWebApiUrl: '/api/bk-user-web/prod/',
      pageProtocol: 'https:',
    });
    assert.equal(root, '/api/bk-user-web/prod');
  });

  it('builds the gateway root from the PaaS host when it is not injected', () => {
    const root = resolveUserWebApiRoot({
      nodeEnv: 'production',
      bkPaasApiHost: 'http://paas.example.test/',
      pageProtocol: 'https:',
    });
    assert.equal(root, GATEWAY_ROOT);
  });

  it('builds the exact batch and single user info URLs', () => {
    const base = join(
      resolveUserWebApiRoot({
        nodeEnv: 'production',
        bkUserWebApiUrl: 'https://paas.example.test/api/bk-user-web/prod/',
        pageProtocol: 'https:',
      }),
      USERS_PATH,
    );
    assert.equal(base, `${GATEWAY_ROOT}${USERS_PATH}`);
    assert.equal(
      `${base}/-/display_info/?bk_usernames=alice,bob`,
      `${GATEWAY_ROOT}/api/v3/open-web/tenant/users/-/display_info/?bk_usernames=alice,bob`,
    );
    assert.equal(
      `${base}/alice/display_info/`,
      `${GATEWAY_ROOT}/api/v3/open-web/tenant/users/alice/display_info/`,
    );
  });

  it('shows why a selector endpoint cannot be used as a gateway root', () => {
    const legacyBase = join('/api/v1/list_users/', USERS_PATH);
    assert.equal(legacyBase, '/api/v1/list_users/api/v3/open-web/tenant/users');
    assert.equal(
      `${legacyBase}/alice/display_info/`,
      '/api/v1/list_users/api/v3/open-web/tenant/users/alice/display_info/',
    );
  });

  it('rejects missing gateway configuration', () => {
    assert.throws(
      () => resolveUserWebApiRoot({ nodeEnv: 'production' }),
      /bk-user-web gateway root is not configured/,
    );
  });
});
