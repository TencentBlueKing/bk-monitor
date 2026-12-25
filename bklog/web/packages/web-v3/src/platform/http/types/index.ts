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

import type HttpRequest from '../_httpRequest';
import type CachedPromise from '../cached-promise';
import type RequestQueue from '../request-queue';
import type { AxiosRequestConfig } from 'axios';

export interface RequestOptions {
  params?: Record<string, unknown>;
  query?: Record<string, unknown>;
  data?: unknown;
  [option: string]: unknown;
}
export interface RequestConfig extends AxiosRequestConfig {
  requestId?: string;
  globalError?: boolean;
  fromCache?: boolean;
  clearCache?: boolean;
  originalResponse?: boolean;
  cancelWhenRouteChange?: boolean;
  cancelPrevious?: boolean;
  catchIsShowMessage?: boolean;
  /** Local owners render the rejection in the current pane instead of the application dialog. */
  permissionMode?: 'local' | 'global' | 'silent';
}
/** The getter is installed with Object.defineProperty in the source client.
 * Response inference stays identical to the existing JS request implementation;
 * callers can supply T where an endpoint response contract is available. */
export type HttpClientResponse = Awaited<ReturnType<HttpRequest['request']>>;

export interface HttpClient {
  request<T = HttpClientResponse>(
    service: string,
    options?: RequestOptions,
    config?: RequestConfig,
  ): Promise<T>;
  $request: HttpRequest;
  queue: RequestQueue;
  cache: CachedPromise;
  cancelRequest(requestId: string): Promise<unknown>;
  cancelCache(requestId: string): void;
  cancel(requestId: string): Promise<unknown[]>;
}
