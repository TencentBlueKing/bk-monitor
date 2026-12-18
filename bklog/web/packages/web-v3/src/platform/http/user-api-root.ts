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

// 解析 bk-user-web 网关根地址，供用户展示信息接口拼接使用

export interface UserApiRootEnv {
  nodeEnv?: string;
  bkUserWebApiUrl?: string;
  bkPaasApiHost?: string;
  pageProtocol?: string;
}

const DEV_GATEWAY_ROOT = '/api/bk-user-web/prod';

function normalizeRoot(root: string, pageProtocol: string): string {
  const normalized = root.trim().replace(/\/+$/, '');
  if (!normalized || !pageProtocol) {
    return normalized;
  }
  return normalized.replace(/^http:/i, pageProtocol);
}

export function resolveUserWebApiRoot(env: UserApiRootEnv): string {
  if (env.nodeEnv === 'development') {
    return DEV_GATEWAY_ROOT;
  }

  const pageProtocol = env.pageProtocol || '';
  const configuredRoot = normalizeRoot(env.bkUserWebApiUrl || '', pageProtocol);
  if (configuredRoot) {
    return configuredRoot;
  }

  const paasHost = normalizeRoot(env.bkPaasApiHost || '', pageProtocol);
  if (paasHost) {
    return `${paasHost}${DEV_GATEWAY_ROOT}`;
  }

  throw new Error('bk-user-web gateway root is not configured');
}
