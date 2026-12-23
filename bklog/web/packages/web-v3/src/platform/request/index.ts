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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { parsePermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import i18n from '@/platform/i18n/i18n';
import { random } from '@/shared/lib/util';
import { join } from '@/shared/global/utils/path';

import { FetchResponse } from './types';

const baseURL = window.AJAX_URL_PREFIX || '/api/v1';
const xsrfCookieName = 'bklog_csrftoken';
const xsrfHeaderName = 'X-CSRFToken';

/**
 * 获取Cookie
 * @param {String} name
 */
const getCookie = (name: string): string | null => {
  const reg = new RegExp(`(^|)${name}=([^;]*)(;|$)`);
  const data = document.cookie.match(reg);
  if (data) {
    return decodeURIComponent(data[2]);
  }
  return null;
};

/**
 * 构建请求配置（模拟 axios 拦截器逻辑）
 */
const buildRequestConfig = (
  url: string,
  params?: any,
  method: 'POST' | 'GET' | 'PUT' = 'POST',
  appendHeaders?: Record<string, string>,
  signal?: AbortSignal,
  skipTraceparent?: boolean,
  skipSpaceUid?: boolean,
) => {
  // URL 处理（对应 axios 拦截器中的 URL 检查）
  // 如果URL是外部API（如 /api/bk-user-web），直接使用，不拼接 baseURL
  // 如果URL是相对路径，拼接 baseURL
  let fullUrl: string;
  let isInternalApi = false;
  if (url.startsWith('/api/bk-user-web')) {
    // 外部API，直接使用完整路径
    fullUrl = url;
  } else if (/^(https|http)?:\/\//.test(url)) {
    // 绝对URL，直接使用
    fullUrl = url;
  } else {
    // 相对路径，拼接 baseURL
    fullUrl = join(baseURL, url);
    isInternalApi = true;
  }

  // 构建 headers（对应 axios 配置）
  const headers: Record<string, string> = {
    'X-Requested-With': 'XMLHttpRequest',
    'Content-Type': 'application/json',
  };

  if (isInternalApi) {
    headers['X-Bk-Language-Code'] = i18n.getLocale();
  }

  if (useApplicationStore().userMeta?.bk_tenant_id) {
    headers['X-Bk-Tenant-Id'] = useApplicationStore().userMeta?.bk_tenant_id;
  }

  // CSRF Token（对应 axios xsrfCookieName 和 xsrfHeaderName）
  const csrfToken = getCookie(xsrfCookieName);
  if (csrfToken) {
    headers[xsrfHeaderName] = csrfToken;
  }

  // 平台级索引集的所有检索子接口都需要请求空间，统一通过 header 传递
  if (useApplicationStore().spaceUid && !skipSpaceUid) {
    headers['X-Bk-Space-Uid'] = useApplicationStore().spaceUid;
  }

  // 监控上层并没有使用 OT 这里直接自己生成traceparent id（对应 axios 拦截器）
  if (!skipTraceparent) {
    const traceparent = `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`;
    headers.Traceparent = traceparent;
  }

  // 构建 fetch 配置（对应 axios withCredentials: true）
  const fetchConfig: RequestInit = {
    method,
    headers: { ...headers, ...appendHeaders },
    credentials: 'include', // 对应 axios withCredentials: true
    body: ['GET', 'HEAD'].includes(method) ? undefined : params ? JSON.stringify(params) : undefined,
    signal, // 支持 AbortController
  };

  return { url: fullUrl, config: fetchConfig };
};

interface RequestOptions {
  url: string;
  params?: any;
  method?: 'POST' | 'GET' | 'PUT';
  headers?: Record<string, string>;
  signal?: AbortSignal;
  skipTraceparent?: boolean;
  skipSpaceUid?: boolean;
  /** 仅主动操作按需订阅；租户信息等后台请求默认静默。 */
  onPermissionFailure?: (failure: PermissionFailure) => void;
}

const fetchResponse = (args: RequestOptions) => {
  const { url, params = {}, method = 'POST', headers = {}, signal, skipTraceparent, skipSpaceUid = false } = args;
  const { url: fullUrl, config } = buildRequestConfig(
    url,
    params,
    method,
    headers,
    signal,
    skipTraceparent,
    skipSpaceUid,
  );
  return fetch(fullUrl, config);
};

const notifyPermission = (args: RequestOptions, status: number, body?: unknown) => {
  if (!args.onPermissionFailure || args.signal?.aborted) return;
  const failure = parsePermissionFailure(body, { status, source: args.url });
  if (!failure) return;
  try {
    args.onPermissionFailure(failure);
  } catch {
    // 提示层异常不能替换原响应或解析错误。
    console.warn('[bklog] Permission notification failed');
  }
  return failure;
};

/** 原始响应（含下载流）只检查状态码，响应体交给调用方读取。 */
export const request = (args: RequestOptions): Promise<Response> =>
  fetchResponse(args).then(response => {
    notifyPermission(args, response.status);
    return response;
  });

/**
 * @description 请求 API
 * @param url string
 * @param params any
 * @param method 'POST' | 'GET' | 'PUT'
 * @returns {Promise<FetchResponse<T>>}
 */
export const requestJson = async <T = any>(args: RequestOptions & {
  /** 串行请求不能把未被权限回调接管、缺少 result 的 HTTP 错误当作下一步的成功输入。 */
  rejectHttpErrors?: boolean;
}): Promise<FetchResponse<T>> => {
  const response = await fetchResponse(args);
  let data: FetchResponse<T>;
  try {
    data = await response.json();
  } catch (error) {
    // 网关可能返回非 JSON 的 403，仍将原始解析异常交给调用方。
    notifyPermission(args, response.status, error);
    throw error;
  }
  const failure = notifyPermission(args, response.status, data);
  if (args.rejectHttpErrors && !response.ok && !failure) {
    throw Object.assign(new Error(data?.message || response.statusText || `HTTP ${response.status}`), {
      status: response.status, code: data?.code,
    });
  }
  return data;
};

/**
 * @description 请求 API
 * @param url string
 * @param params any
 * @param method 'POST' | 'GET' | 'PUT'
 * @returns {Promise<string>}
 */
export const requestText = async (args: RequestOptions): Promise<string> => {
  const response = await fetchResponse(args);
  const text = await response.text();
  let data: unknown;
  if (args.onPermissionFailure && response.headers.get('content-type')?.includes('json')) {
    try {
      data = JSON.parse(text);
    } catch {
      // 文本接口允许非 JSON 内容。
    }
  }
  notifyPermission(args, response.status, data);
  return text;
};

/**
 * @description 请求 API，返回 Blob 响应（用于处理长整型精度问题）
 * @param args 请求参数
 * @returns {Promise<Response>} 返回 Response 对象，可以通过 response.blob() 获取 Blob
 */
export const requestBlob = (args: RequestOptions): Promise<Response> => {
  const { headers = {} } = args;
  // 确保 Accept header 包含 application/json，以便后端返回正确的 Content-Type
  const blobHeaders = {
    Accept: 'application/json',
    ...headers,
  };
  return request({ ...args, headers: blobHeaders });
};
