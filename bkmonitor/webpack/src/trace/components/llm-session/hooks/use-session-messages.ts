/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { onScopeDispose, shallowRef, watch } from 'vue';

import { fetchProcess, fetchSession } from '../services/messages';

import type { SessionContext } from '../mount-options';

const PROCESS_BATCH_SIZE = 10;

export function useSessionMessages({ context }: { context: SessionContext }) {
  const request = useMessageRequest(signal => fetchSession(context, signal));
  request.load();
  return request;
}

export function useTurnProcess({ context, traceId }: { context: SessionContext; traceId: string }) {
  const expanded = shallowRef(false);
  const request = useMessageRequest(signal => fetchProcess(context, traceId, signal));
  const limit = shallowRef(0);

  // chat-x 在工具折叠时仍会解析参数和结果。长过程分帧挂载，收起暂停，重开保留工具的展开状态。
  watch([expanded, request.data], ([visible, messages], _, onCleanup) => {
    if (!visible || !messages?.length || limit.value === messages.length) return;
    let frame: number | undefined;
    const append = () => {
      limit.value = Math.min(messages.length, limit.value + PROCESS_BATCH_SIZE);
      if (limit.value < messages.length) frame = requestAnimationFrame(append);
    };
    append();
    onCleanup(() => {
      if (frame !== undefined) cancelAnimationFrame(frame);
    });
  });

  function toggle() {
    expanded.value = !expanded.value;
    // 收起时保留正在进行的请求，返回后只更新数据，不改变用户最后选择的展开状态。
    if (expanded.value) request.load();
  }

  return { ...request, expanded, limit, toggle };
}

/** 每次打开和每个轮次各持有独立的请求与结果。空数组也是已加载，只有失败才允许再次加载。 */
function useMessageRequest<T>(request: (signal: AbortSignal) => Promise<{ data: null | T[]; isAborted: boolean }>) {
  const data = shallowRef<T[]>();
  const loading = shallowRef(false);
  const failed = shallowRef(false);
  let controller: AbortController | undefined;

  async function load() {
    if (loading.value || data.value) return;
    controller = new AbortController();
    loading.value = true;
    failed.value = false;
    const { data: result, isAborted } = await request(controller.signal);
    if (isAborted || controller.signal.aborted) return;
    loading.value = false;
    if (result) data.value = result;
    else failed.value = true;
  }

  onScopeDispose(() => controller?.abort());
  return { data, failed, loading, load };
}
