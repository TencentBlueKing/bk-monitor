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
import { computed, shallowRef, watch } from 'vue';

import type { AiWhaleChatHelper } from './chat-client';
import type { createChatEvents } from './chat-events';
import type { useChatModels } from './use-chat-models';
import type { IRequestError, IUserMessage } from '@blueking/chat-helper';
import type { SteerPendingItem } from '@blueking/chat-x';
import type { useI18n } from 'vue-i18n';

type ReceiptRequest = {
  input: string;
  message_id: string;
  session_code: string;
};

/**
 * 交给 helper 等待 RUN_STARTED、匹配原流和处理 STEER_RUN_ENDED。
 * 仅在投递结果未知时保留原请求，避免高层 steer 生成新 ID 导致同一指令执行两次。
 */
export const useChatSteering = (
  { agent, http, message }: AiWhaleChatHelper,
  events: ReturnType<typeof createChatEvents>,
  modelSelection: ReturnType<typeof useChatModels>,
  options: {
    currentCode: () => string;
    disable: () => void;
    enabled: () => boolean;
    t: ReturnType<typeof useI18n>['t'];
  }
) => {
  const { t } = options;
  const enabled = computed(() => options.enabled() && !!options.currentCode() && agent.isChatting.value);
  const retries = shallowRef<SteerPendingItem[]>([]);
  const rejected = shallowRef<SteerPendingItem[]>([]);
  let failureId = 0;
  const confirmed = new Set<string>();
  // helper 在回调用户帧前已移除对应的 pending 项。只保留本轮需要还原诊断卡片的属性。
  const diagnosisByInput = new Map<string, IUserMessage['property']>();
  watch(agent.pendingSteers, items => {
    for (const item of items) {
      if (item.sessionCode === options.currentCode() && item.property?.extra?.diagnosisDraft)
        diagnosisByInput.set(item.messageId, item.property);
    }
  }, { flush: 'sync' });
  let revision = 0;
  const reset = () => {
    revision++;
    retries.value = [];
    rejected.value = [];
    confirmed.clear();
    diagnosisByInput.clear();
  };
  const pending = computed<SteerPendingItem[]>(() => [
    ...agent.pendingSteers.value
      .filter(item => item.sessionCode === options.currentCode())
      .map(item => ({ messageId: item.messageId, content: item.content as string })),
    ...retries.value,
    ...rejected.value,
  ]);
  const remove = (id: string) => {
    retries.value = retries.value.filter(item => item.messageId !== id);
  };
  const unconfirmed = () => events.report(new Error(t('补充指令尚未确认，请查看会话记录后再决定是否重发')), 'steer');
  const finish = () => {
    // 原流结束后，未确认的请求不能投递给下一轮，也不能一直显示为发送中。
    if (retries.value.length) unconfirmed();
    retries.value = [];
    diagnosisByInput.clear();
  };
  const confirm = (event: { messageId?: string; rawEvent?: unknown }) => {
    const raw = event.rawEvent as { data?: { input_id?: string } };
    const { messageId } = event;
    const inputId = raw?.data?.input_id || messageId;
    const property = inputId && diagnosisByInput.get(inputId);
    if (inputId && messageId && property) {
      diagnosisByInput.delete(inputId);
      const version = revision;
      // AGUIProtocol 在此回调返回后才插入纯文本 user 行。快照已提供属性时以服务端为准。
      queueMicrotask(() => {
        if (version !== revision) return;
        const row = message.getMessageByMessageId(messageId);
        if (row?.role === 'user' && !row.property) row.property = property;
      });
    }
    // SSE 可能比 503 回执更早到达，已在原流里看到的输入不能再暴露重试操作。
    for (const id of [event.messageId, raw?.data?.input_id]) {
      if (!id) continue;
      confirmed.add(id);
      remove(id);
    }
  };

  // 明确拒绝的请求可以修正后重发。若用户已经输入下一条，不能用旧内容覆盖新草稿。
  const keepRejected = (content: string, resend: () => Promise<boolean>) => {
    const messageId = `rejected-${++failureId}`;
    const dismiss = () => {
      rejected.value = rejected.value.filter(row => row.messageId !== messageId);
    };
    let sending = false;
    const retry = async () => {
      if (sending || !rejected.value.some(row => row.messageId === messageId)) return;
      sending = true;
      try {
        if (await resend()) dismiss();
      } finally {
        sending = false;
      }
    };
    rejected.value = [...rejected.value, { content, messageId, retry, dismiss }];
  };

  const keepForRetry = (request: ReceiptRequest, version: number) => {
    if (!agent.isChatting.value) return unconfirmed();
    const { message_id: messageId, input: content, session_code: code } = request;
    const current = () => version === revision && options.currentCode() === code && !confirmed.has(messageId);
    if (!current()) return;
    const item: SteerPendingItem = { messageId, content };
    const dismiss = () => remove(messageId);
    const retry = async () => {
      if (!current() || !enabled.value || !retries.value.some(row => row === failed)) return;
      retries.value = retries.value.map(row => (row === failed ? item : row));
      try {
        await http.agent.steer(request, undefined, { skipGlobalErrorHandler: true });
        // accepted 和 duplicate 都只表示已投递，等待原流的 user 帧再移除。
      } catch (error) {
        if (!current()) return;
        const code = (error as IRequestError).code;
        if (code === 'STEER_UNSUPPORTED') options.disable();
        if (code === 'STEER_RUN_ENDED' || code === 'STEER_MESSAGE_CONFLICT' || !enabled.value) dismiss();
        else retries.value = retries.value.map(row => (row === item ? failed : row));
        events.report(error, 'steer', 'http');
      }
    };
    const failed = { ...item, dismiss, retry };
    retries.value = [...retries.value, failed];
  };
  const send = async (content: string, property?: IUserMessage['property']) => {
    if (!enabled.value || !content.trim()) return false;
    if (Array.from(content).length > 16000) {
      events.report(new Error(t('补充指令不能超过 16000 个字符')), 'steer');
      return false;
    }
    const sessionCode = options.currentCode();
    const version = revision;
    events.emit('send-message', sessionCode);
    try {
      await agent.steer({
        sessionCode,
        content,
        property,
        ...modelSelection.current(),
        config: { skipGlobalErrorHandler: true },
      });
      return true;
    } catch (error) {
      if (version !== revision || sessionCode !== options.currentCode()) return true;
      const { config, response, code } = error as IRequestError;
      const request = config?.data as ReceiptRequest;
      if (request?.message_id && confirmed.has(request.message_id)) return true;
      if (code === 'STEER_UNSUPPORTED') options.disable();
      if (config?.url === 'chat_steer/' && request?.message_id && (!response || response.status === 503)) {
        keepForRetry(request, version);
        events.report(error, 'steer', 'http', false);
        return true;
      }
      events.report(error, 'steer', response ? 'http' : undefined);
      return false;
    }
  };
  return { confirm, enabled, finish, keepRejected, pending, reset, send };
};
