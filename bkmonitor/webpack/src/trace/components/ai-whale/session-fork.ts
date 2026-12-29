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
import type { Message, MessageForkInfo } from '@blueking/chat-x';

type HistoryRow = { id?: RecordId; messageId?: RecordId; role: string; status?: string };
type RecordId = number | string;

const persisted = (id?: RecordId) => {
  if (typeof id === 'number') return Number.isSafeInteger(id) && id > 0;
  return !!id?.trim() && !id.startsWith('temp_') && !/^(?:0+|-\d+)$/.test(id);
};

const completed = (row: HistoryRow) => row.role === 'assistant' && row.status === 'complete';

/** SSE 的 messageId 只能关联回读结果，不能代替数据库记录 ID。不能退回到问题行做分支。 */
export const resolveForkContentId = async (
  assistant: HistoryRow,
  user: HistoryRow,
  loadHistory: () => Promise<HistoryRow[]>
): Promise<RecordId | undefined> => {
  if (!completed(assistant)) return;
  if (persisted(assistant.id)) return assistant.id;
  const history = await loadHistory();
  const start = history.findIndex(
    row =>
      row.role === 'user' &&
      ((persisted(user.id) && row.id === user.id) || (user.messageId && row.messageId === user.messageId))
  );
  if (start < 0) return;
  const replies: HistoryRow[] = [];
  for (const row of history.slice(start + 1)) {
    if (row.role === 'user') break;
    if (row.role === 'assistant') replies.push(row);
  }
  const last = replies.at(-1);
  if (!last || !completed(last) || !persisted(last.id)) return;
  if (assistant.messageId && last.messageId && last.messageId !== assistant.messageId) return;
  return last.id;
};

/** 新分支回读时优先用后台的 info 行。缺失时只在已确认的复制边界展示本地来源，不改历史。 */
export const withForkSource = (rows: Message[], source?: MessageForkInfo) => {
  if (
    !source ||
    rows.some(row => row.role === 'info' && row.property?.fork_info?.source_session_code === source.source_session_code)
  )
    return rows;
  const index = rows.findIndex(row => row.id === source.last_copied_content_id);
  if (index < 0) return rows;
  const id = `fork-source-${source.source_session_code}-${source.source_content_id}`;
  const separator = {
    id,
    messageId: id,
    uid: id,
    content: '',
    role: 'info',
    status: 'complete',
    property: { fork_info: source },
  } as Message;
  return [...rows.slice(0, index + 1), separator, ...rows.slice(index + 1)];
};
