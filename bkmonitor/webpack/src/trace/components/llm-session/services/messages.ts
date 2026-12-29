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
import { listSessionMessages } from 'monitor-api/modules/llm_web';

import { toProcessMessages, toSessionTurns } from '../utils/transform';

import type { SessionContext } from '../mount-options';
import type { ProcessMessages, SessionMessages } from '../typings';

type SessionQuery = { mode: 'process'; trace_id: string } | { mode: 'session'; session_id: string };

export function fetchProcess(context: SessionContext, traceId: string, signal: AbortSignal) {
  return queryMessages(context, { mode: 'process', trace_id: traceId }, signal, response =>
    toProcessMessages(response.messages)
  );
}

export function fetchSession(context: SessionContext, signal: AbortSignal) {
  return queryMessages(context, { mode: 'session', session_id: context.sessionId }, signal, toSessionTurns);
}

async function queryMessages<Q extends SessionQuery, T>(
  { appName, bizId }: SessionContext,
  query: Q,
  signal: AbortSignal,
  transform: (response: Q['mode'] extends 'session' ? SessionMessages : ProcessMessages) => T
) {
  try {
    const response = await listSessionMessages(
      { bk_biz_id: bizId, app_name: appName, ...query },
      { signal, needMessage: false }
    );
    if (signal.aborted) return { data: null, isAborted: true };
    return { data: transform(response), isAborted: false };
  } catch {
    return { data: null, isAborted: signal.aborted };
  }
}
