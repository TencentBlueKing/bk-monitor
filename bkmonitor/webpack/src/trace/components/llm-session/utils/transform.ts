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
import { transferMessageApi2Message } from '@blueking/chat-helper';
import { MessageRole } from '@blueking/chat-x';

import type { SessionStatus } from '../mount-options';
import type { SessionMessageGroup, SessionMessages, SessionTurn } from '../typings';
import type { IMessageApi } from '@blueking/chat-helper';
import type { Message, ToolMessage } from '@blueking/chat-x';

export function getSessionStatus(turns: SessionTurn[]): SessionStatus {
  // 会话列表按结束时间判定末轮，消息则按开始时间排序。末轮缺终答时不沿用历史状态。
  let latest = turns.at(-1)?.answer;
  if (!latest) return '';
  let end = new Date(latest.createdAt ?? 0).getTime();
  for (const { answer } of turns) {
    if (answer?.createdAt == null) continue;
    const time = new Date(answer.createdAt).getTime();
    if (time > end) {
      latest = answer;
      end = time;
    }
  }
  if (latest.status === 'error') return 'error';
  return latest.status === 'complete' ? 'success' : '';
}

/**
 * 执行过程按轮懒加载，不进入首屏分组。
 * 将结果挂回对应调用，让 chat-x 就地展开参数与返回值，避免结果再渲染成一条消息。
 */
export function toProcessMessages(items: IMessageApi[]): Message[] {
  const messages = items.map(toMessage);
  const results = new Map<string, ToolMessage>();
  for (const message of messages) {
    if (message.role === 'tool') results.set(message.toolCallId, message);
  }
  return messages.filter(message => {
    if (message.role === 'tool') return false;
    if (message.role === 'assistant') {
      for (const call of message.toolCalls ?? []) call.toolMessage = results.get(call.id);
    }
    return true;
  });
}

/** chat-x 以提问组划分吸顶边界。缺提问时保留空组，缺终答时仍可在回复组查看执行过程。 */
export function toSessionGroups(turns: SessionTurn[]) {
  const groups: SessionMessageGroup[] = [];
  const messages: Message[] = [];
  for (const turn of turns) {
    for (const type of [MessageRole.User, MessageRole.Assistant]) {
      const message = type === MessageRole.User ? turn.question : turn.answer;
      if (message) messages.push(message);
      groups.push({
        checked: false,
        isHover: false,
        messages: message ? [message] : [],
        turn,
        type,
        uid: `llm-session-${turn.traceId}-${type}`,
      });
    }
  }
  return { groups, messages };
}

/** 按服务端的问答顺序建轮次。采集不完整时可能缺提问或终答，不能按相邻两条配对。 */
export function toSessionTurns({ messages, links }: SessionMessages): SessionTurn[] {
  const traces = new Map(links.map(link => [link.message_id, link.trace_id]));
  const turns = new Map<string, SessionTurn>();
  for (const item of messages) {
    const traceId = traces.get(item.message_id);
    if (!traceId) continue;
    const message = toMessage(item);
    const turn: SessionTurn = turns.get(traceId) ?? { traceId };
    if (message.role === 'user') turn.question = message;
    else if (message.role === 'assistant') turn.answer = message;
    else continue;
    turns.set(traceId, turn);
  }
  for (const turn of turns.values()) {
    const start = turn.question?.createdAt;
    const end = turn.answer?.createdAt;
    if (start == null || end == null) continue;
    const duration = new Date(end).getTime() - new Date(start).getTime();
    if (duration >= 0) turn.duration = duration;
  }
  return Array.from(turns.values());
}

// 两个包使用各自的枚举。只在官方转换函数的边界衔接，渲染层统一使用 chat-x 类型。
function toMessage(message: IMessageApi): Message {
  return transferMessageApi2Message(message) as unknown as Message;
}
