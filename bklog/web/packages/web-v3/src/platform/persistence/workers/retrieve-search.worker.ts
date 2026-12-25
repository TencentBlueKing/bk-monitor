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

import JSONBigNumber from 'json-bignumber';

import { parsePermissionFailure } from '@/platform/http/permission';
import type { RetrieveRowStoreName } from '../core/db';
import { getRetrieveRowRepository } from '../repositories/retrieve-row.repository.ts';
import { cloneSearchMeta } from '../utils/clone-search-value';
import { diagnoseIndexedDB, IndexedDBSearchError } from '../utils/indexeddb-diagnostic';
import {
  isNDJSONContentType,
  isSearchJsonEnvelope,
  parseNDJSONByteStream,
  shouldUseNDJSONStream,
} from '../utils/ndjson-stream';
import {
  categorizeIngestError,
  // logRetrieveSearchIngest,
  type RetrieveSearchIngestStage,
} from '../utils/retrieve-search-ingest.logger.ts';
import { sanitizeBidi } from '../utils/sanitize-bidi';

interface SearchStreamMessage {
  body?: Record<string, any>;
  fieldMetadata?: Record<string, any>;
  fieldNames?: string[];
  headers?: Record<string, string>;
  id: string;
  method?: string;
  pageInstanceId?: string;
  queryKey?: string;
  /** 落盘表：主检索 retrieveRows / 上下文本地 relatedLogSearchRows */
  rowStore?: RetrieveRowStoreName;
  startSeq?: number;
  type: 'cancel' | 'ping' | 'search-stream';
  url?: string;
  writeMode?: 'append' | 'replace';
}

const resolveRowRepository = (message: SearchStreamMessage) =>
  getRetrieveRowRepository(message.rowStore || 'retrieveRows');

interface ActiveSearchTask {
  abortController: AbortController;
}

const activeTasks = new Map<string, ActiveSearchTask>();

// 与 api/index.js axios 拦截器一致：监控上层未使用 OT，自行生成 traceparent
const random = (n = 8, str = 'abcdefghijklmnopqrstuvwxyz0123456789') => {
  let result = '';
  for (let i = 0; i < n; i++) {
    result += str[Math.floor(Math.random() * str.length)];
  }
  return result;
};

const createTraceparent = () => `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`;

const taskKey = (message: Pick<SearchStreamMessage, 'id' | 'pageInstanceId'>) =>
  [message.pageInstanceId || 'legacy', message.id].join(':');

const postMessageSafe = (payload: Record<string, any>) => {
  self.postMessage(payload);
};

const postProgress = (id: string, stage: string, extra: Record<string, any> = {}) => {
  postMessageSafe({ id, ok: true, progress: true, stage, ...extra });
};

function throwWriteFailure(error: unknown): never {
  const failure = diagnoseIndexedDB(error, 'worker-write');
  if (failure.category !== 'unknown' || failure.errorName || categorizeIngestError(error) === 'indexeddb') {
    throw new IndexedDBSearchError(failure);
  }
  // 字段转换、序列化等程序错误不能当成浏览器不兼容。
  throw Object.assign(new Error(error instanceof Error ? error.message : String(error)), { stage: 'write' });
}

const postFailure = (id: string, error: any, stage: RetrieveSearchIngestStage, context: Record<string, any> = {}) => {
  const failure = error instanceof IndexedDBSearchError ? error.indexedDBFailure : undefined;
  const errorCategory = failure ? 'indexeddb' : categorizeIngestError(error);
  const message = error?.message || String(error);
  // logRetrieveSearchIngest('error', `worker search failed at ${stage}: ${message}`, {
  //   ...context,
  //   errorCategory,
  //   source: 'worker',
  //   stage,
  // });
  postMessageSafe({
    id,
    ok: false,
    error: failure ? message : `[${stage}] ${message}`,
    indexedDBFailure: failure,
    errorCategory,
    stage,
    ...context,
  });
};

const parseJsonEnvelope = async (response: Response) => {
  const text = sanitizeBidi(await response.text());
  if (!response.ok && isNDJSONContentType(response.headers.get('content-type') ?? '')) {
    return JSONBigNumber.parse(text.trim().split('\n', 1)[0]);
  }
  return JSONBigNumber.parse(text);
};

// 失败只传输结构化信息，是否展示由持有当前请求的主线程决定。
const failedSearch = (envelope: Record<string, any>, timings: Record<string, number>, status?: number) => ({
  response: {
    code: cloneSearchMeta(envelope?.code),
    data: cloneSearchMeta(envelope?.data),
    // 空 403 的本地化提示由主线程决定，不能把合成文案当成网关返回的诊断。
    message: envelope?.message || (status && !parsePermissionFailure(envelope, { status })
      ? `Search request failed with status ${status}` : undefined),
    permission: cloneSearchMeta(envelope?.permission ?? envelope?.apply_data),
    apply_url: envelope?.apply_url,
    status: status ?? cloneSearchMeta(envelope?.status),
    result: false,
  },
  rowKeys: [] as string[],
  size: 0,
  timings,
});

const ingestJsonEnvelopeRows = async (
  message: SearchStreamMessage,
  envelope: Record<string, any>,
  timings: Record<string, number>,
) => {
  const data = envelope?.data;
  if (!envelope?.result || !data) {
    return failedSearch(envelope, timings);
  }

  const renderRows = data.list;
  const originRows = data.origin_log_list;
  if (!Array.isArray(renderRows) || !Array.isArray(originRows)) {
    throw Object.assign(new Error('Invalid search response: list and origin_log_list are required'), {
      stage: 'parse',
    });
  }

  const writeStartedAt = Date.now();
  const rowRepository = resolveRowRepository(message);
  const write = message.writeMode === 'append' ? 'appendRows' : 'replaceRows';
  const rowKeys = await rowRepository[write](message.queryKey!, originRows, message.startSeq || 0, {
    fieldMetadata: message.fieldMetadata || {},
    fieldNames: message.fieldNames || [],
    renderRows,
  }).catch(throwWriteFailure);
  timings.write = Date.now() - writeStartedAt;

  const meta = { ...data };
  delete meta.list;
  delete meta.origin_log_list;

  return {
    response: {
      code: cloneSearchMeta(envelope.code),
      data: cloneSearchMeta(meta),
      message: envelope.message,
      permission: cloneSearchMeta(envelope.permission),
      result: true,
    },
    rowKeys,
    size: originRows.length,
    timings,
  };
};

const ingestNDJSONStream = async (
  message: SearchStreamMessage,
  response: Response,
  timings: Record<string, number>,
) => {
  if (!response.body) {
    throw Object.assign(new Error('Search stream response body is empty'), { stage: 'fetch' });
  }

  let metaPayload: Record<string, any> | null = null;
  let rowCount = 0;
  let lastProgressRowCount = 0;
  const streamStartedAt = Date.now();

  const postRowProgress = (keys: string[], count: number) => {
    if (count <= lastProgressRowCount) return;
    lastProgressRowCount = count;
    postProgress(message.id, 'row', {
      queryKey: message.queryKey,
      rowCount: count,
      rowKeys: keys,
    });
  };

  const writer = resolveRowRepository(message).createStreamWriter(message.queryKey!, message.startSeq || 0, {
    fieldMetadata: message.fieldMetadata || {},
    fieldNames: message.fieldNames || [],
    writeMode: message.writeMode || 'replace',
    onFlush: ({ rowCount: flushedCount, rowKeys }) => {
      postRowProgress(rowKeys, flushedCount);
    },
  });

  for await (const event of parseNDJSONByteStream(response.body)) {
    if (!event || typeof event !== 'object') continue;

    // 兜底：响应实际不是 NDJSON（后端未流式返回或 content-type 丢失），
    // 在尚未处理任何 meta/row 事件时探测到 JSON envelope，则按整包解析，避免数据被静默丢弃。
    if (
      metaPayload === null && rowCount === 0 &&
      (isSearchJsonEnvelope(event) || (!event.event && parsePermissionFailure(event)))
    ) {
      // logRetrieveSearchIngest('warn', 'search response is JSON envelope, fallback from NDJSON parsing', {
      //   queryKey: message.queryKey,
      //   source: 'worker',
      //   stage: 'parse',
      // });
      timings.stream = Date.now() - streamStartedAt;
      return ingestJsonEnvelopeRows(message, event, timings);
    }

    if (event.event === 'meta') {
      const { event: _event, ...meta } = event;
      metaPayload = meta;
      const failed = meta.result === false || !!parsePermissionFailure(meta);
      if (!failed) await writer.init().catch(throwWriteFailure);
      postProgress(message.id, 'meta', {
        meta: cloneSearchMeta(metaPayload),
        queryKey: message.queryKey,
        rowCount: 0,
        rowKeys: [],
      });
      if (failed) return failedSearch(meta, timings);
      continue;
    }

    if (event.event === 'row') {
      const pageIndex = Number(event.index);
      const originRow = event.origin_data ?? event.data;
      const renderRow = event.data;
      if (!Number.isFinite(pageIndex) || !originRow) {
        continue;
      }
      try {
        await writer.appendRow(pageIndex, originRow, renderRow);
      } catch (error) {
        throwWriteFailure(error);
      }
      rowCount += 1;
      // 首行尽快反馈用于列宽布局；后续批次由 onFlush 推进逐步渲染。
      if (rowCount === 1) {
        postRowProgress(writer.getPartialRowKeys(), rowCount);
      }
      continue;
    }

    if (event.event === 'done') {
      break;
    }
  }

  timings.stream = Date.now() - streamStartedAt;
  const writeStartedAt = Date.now();
  const rowKeys = await writer.finish().catch(throwWriteFailure);
  timings.write = Date.now() - writeStartedAt;

  return {
    response: {
      code: undefined,
      data: cloneSearchMeta(metaPayload || {}),
      message: undefined,
      permission: undefined,
      result: true,
    },
    rowKeys,
    size: rowKeys.length,
    timings,
  };
};

const runSearchStream = async (message: SearchStreamMessage) => {
  const startedAt = Date.now();
  const timings: Record<string, number> = {};
  const abortController = new AbortController();
  activeTasks.set(taskKey(message), { abortController });

  // logRetrieveSearchIngest('info', 'worker search stream started', {
  //   queryKey: message.queryKey,
  //   source: 'worker',
  //   stage: 'start',
  //   writeMode: message.writeMode,
  // });

  try {
    if (!message.url || !message.queryKey) {
      throw Object.assign(new Error('Invalid search-stream message: missing url or queryKey'), { stage: 'prepare' });
    }

    postProgress(message.id, 'fetching', { queryKey: message.queryKey });
    const fetchStartedAt = Date.now();
    const response = await fetch(message.url, {
      body: JSON.stringify(message.body || {}),
      credentials: 'include',
      headers: {
        'Content-Type': 'application/json',
        ...message.headers,
        Traceparent: createTraceparent(),
      },
      method: message.method || 'POST',
      signal: abortController.signal,
    });
    timings.fetch = Date.now() - fetchStartedAt;

    const contentType = response.headers.get('content-type') || '';
    if (!response.ok) {
      // 网关可能只返回状态码、空响应或 HTML；解析失败不能覆盖原始 HTTP 状态。
      const envelope = await parseJsonEnvelope(response).catch(error => {
        if (error?.name === 'AbortError') throw error;
        return {};
      });
      postMessageSafe({
        id: message.id,
        ok: true,
        ...failedSearch(envelope, timings, response.status),
        timings: { ...timings, total: Date.now() - startedAt },
      });
      return;
    }

    let resultPayload;
    if (shouldUseNDJSONStream(message.url, contentType)) {
      resultPayload = await ingestNDJSONStream(message, response, timings);
    } else {
      const envelope = await parseJsonEnvelope(response);
      resultPayload = await ingestJsonEnvelopeRows(message, envelope, timings);
    }

    postMessageSafe({
      id: message.id,
      ok: true,
      ...resultPayload,
      timings: {
        ...resultPayload.timings,
        total: Date.now() - startedAt,
      },
    });

    // logRetrieveSearchIngest('info', 'worker search stream completed', {
    //   durationMs: Date.now() - startedAt,
    //   queryKey: message.queryKey,
    //   rowCount: resultPayload.size,
    //   source: 'worker',
    //   stage: 'complete',
    //   timings: resultPayload.timings,
    //   writeMode: message.writeMode,
    // });
  } catch (error) {
    if (abortController.signal.aborted || (error as Error)?.name === 'AbortError') {
      postFailure(message.id, new Error('Search request canceled'), 'fetch', {
        durationMs: Date.now() - startedAt,
        queryKey: message.queryKey,
        timings,
      });
      return;
    }
    const stage = error instanceof IndexedDBSearchError ? 'write' : (error as { stage?: RetrieveSearchIngestStage })?.stage || 'fetch';
    postFailure(message.id, error, stage, {
      durationMs: Date.now() - startedAt,
      queryKey: message.queryKey,
      timings,
    });
  } finally {
    activeTasks.delete(taskKey(message));
  }
};

self.onmessage = (event: MessageEvent<SearchStreamMessage>) => {
  const message = event.data;
  if (!message?.type) return;

  if (message.type === 'ping') {
    postMessageSafe({
      id: message.id,
      ok: true,
      type: 'pong',
      workerLocation: self.location?.href,
    });
    return;
  }

  if (message.type === 'cancel') {
    activeTasks.get(taskKey(message))?.abortController.abort();
    activeTasks.delete(taskKey(message));
    return;
  }

  if (message.type === 'search-stream') {
    runSearchStream(message);
  }
};
