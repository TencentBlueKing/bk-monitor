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

/**
 * @file 请求队列
 * @author  <>
 */

export interface QueuedRequest {
  requestId: string;
  cancelWhenRouteChange?: boolean;
  cancelPrevious?: boolean;
  fromCache?: boolean;
  cancelExcutor?: () => void;
}

export default class RequestQueue<Request extends QueuedRequest = QueuedRequest> {
  queue: Request[];
  constructor() {
    this.queue = [];
  }

  /**
   * 根据 id 获取请求对象，如果不传入 id，则获取整个地列
   *
   * @param {string?} id id
   *
   * @return {Array|Object} 队列集合或队列对象
   */
  get(id?: string) {
    if (typeof id === 'undefined') {
      return this.queue;
    }
    return this.queue.filter(request => request.requestId === id);
  }

  /**
   * 设置新的请求对象到请求队列中
   *
   * @param {Object} newRequest 请求对象
   */
  set(newRequest: Request) {
    this.queue.push(newRequest);
  }

  // 请求结束时传实例；按 ID 批量移除仅用于显式操作。
  delete(target: Request | string) {
    this.queue = this.queue.filter(request =>
      typeof target === 'string' ? request.requestId !== target : request !== target,
    );
  }

  private cancelWhere(matches: (request: Request) => boolean) {
    // 先摘除本次快照，再触发 abort，避免同步回调新建的同 ID 请求被误删。
    const selected = new Set(this.queue.filter(matches));
    this.queue = this.queue.filter(request => !selected.has(request));
    selected.forEach(request => request.cancelExcutor?.());
    return Array.from(selected, request => request.requestId);
  }

  cancelOnRouteChange(departing?: ReadonlySet<Request>) {
    return this.cancelWhere(request =>
      request.cancelWhenRouteChange === true && !request.fromCache && (!departing || departing.has(request)),
    ).length;
  }

  cancelPrevious(id: string) {
    this.cancelWhere(request => request.requestId === id && !!request.cancelPrevious && !request.fromCache);
  }

  async cancel(requestIds?: string | string[]) {
    const ids = requestIds === undefined ? undefined : new Set([requestIds].flat());
    const cancelled = this.cancelWhere(request => !ids || ids.has(request.requestId));
    return requestIds ?? cancelled;
  }
}
