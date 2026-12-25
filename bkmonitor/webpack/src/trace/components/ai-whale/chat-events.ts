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
import type { IRequestError } from '@blueking/chat-helper';
import type {
  AiWhaleErrorAction,
  AiWhaleEvent,
  AiWhaleEventListener,
  AiWhaleLifecycle,
  AiWhaleSettings,
} from 'monitor-pc/components/ai-whale/types';

type ErrorSource = Extract<AiWhaleEvent, { type: 'sdk-error' }>['source'];

export const createChatEvents = (options: {
  bizId: null | number;
  currentCode: () => string;
  fallback: string;
  isActive: () => boolean;
  onError: (message: string) => void;
  onEvent?: AiWhaleEventListener;
  settings?: AiWhaleSettings;
}) => {
  const reported = new WeakSet<object>();
  const pending = new Map<Error, ReturnType<typeof setTimeout>>();
  const emit = (type: AiWhaleLifecycle, sessionCode = options.currentCode()) => {
    if (options.isActive()) options.onEvent?.({ type, bizId: options.bizId, sessionCode });
  };
  const dismiss = (error: unknown) => {
    if (error instanceof Error) {
      clearTimeout(pending.get(error));
      pending.delete(error);
    }
    if (typeof error === 'object' && error) reported.add(error);
  };

  // 同一异常可能先触发 fetch 的全局钩子，再被业务方法捕获。等业务层补上动作名后只通知一次。
  const report = (error: unknown, action: AiWhaleErrorAction, source?: ErrorSource, toast = true) => {
    if (!options.isActive()) return;
    if (typeof error === 'object' && error && reported.has(error)) return;
    if (error instanceof Error && pending.has(error)) source ??= 'http';
    dismiss(error);
    if (options.settings?.ignoreErrors?.includes(action) || (error instanceof Error && error.name === 'AbortError'))
      return;
    // HTTP 钩子和业务 catch 走同一规则，避免已被过滤的请求在另一处重复提示。
    const url = (error as IRequestError)?.config?.url;
    if (
      url &&
      options.settings?.ignoreRequestErrors?.some(rule =>
        typeof rule === 'string' ? url.includes(rule) : new RegExp(rule).test(url)
      )
    )
      return;
    options.onEvent?.({
      type: 'sdk-error',
      action,
      source: source ?? 'business',
      sessionCode: options.currentCode(),
      bizId: options.bizId,
    });
    if (toast && options.settings?.errorToast !== false) {
      options.onError((error instanceof Error && error.message) || options.fallback);
    }
  };
  const httpError = (error: IRequestError) => {
    if (!options.isActive() || reported.has(error) || pending.has(error)) return;
    const url = error.config?.url || '';
    if (url.includes('chat_completion/')) return;
    const action = url.includes('agent/info/') ? 'init' : url.includes('session_content/') ? 'send' : 'loadHistory';
    pending.set(
      error,
      setTimeout(() => report(error, action, 'http'), 0)
    );
  };

  return {
    dismiss,
    emit,
    httpError,
    report,
    dispose() {
      for (const timer of pending.values()) clearTimeout(timer);
      pending.clear();
    },
  };
};
