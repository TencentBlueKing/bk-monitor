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

import { toWorkerMessage } from '@/shared/lib/worker-message';
import { storageHealthService } from './storage-health.service.ts';
import { workerManagerService } from './worker-manager.service.ts';
import { createRetrieveSearchWorker, getRetrieveSearchWorkerUrl } from '../workers/create-retrieve-search-worker';
import { createRequestId, PAGE_INSTANCE_ID } from '../utils/page-instance';
import { diagnoseIndexedDB, IndexedDBSearchError, isIndexedDBUnavailableMessage } from '../utils/indexeddb-diagnostic';
import {
  categorizeIngestError,
  computeIngestTimeout,
  // logRetrieveSearchIngest,
  type RetrieveSearchIngestErrorCategory,
} from '../utils/retrieve-search-ingest.logger.ts';

import type { RetrieveRowStoreName } from '../core/db';

export interface SearchStreamRequest {
  baseURL: string;
  body: Record<string, any>;
  fieldMetadata?: Record<string, any>;
  fieldNames?: string[];
  headers?: Record<string, string>;
  /** 请求 id 分配后立刻回调，便于调用方按 id 精确取消 */
  onRequestId?: (_requestId: string) => void;
  onProgress?: (_progress: SearchStreamProgress) => void;
  queryKey: string;
  /** IndexedDB 落盘表，默认主检索 retrieveRows */
  rowStore?: RetrieveRowStoreName;
  searchPath: string;
  startSeq?: number;
  timeout?: number;
  writeMode?: 'append' | 'replace';
}

export interface SearchStreamProgress {
  meta?: Record<string, any>;
  queryKey?: string;
  rowCount?: number;
  rowKeys?: string[];
  stage: string;
}

export interface SearchStreamResult {
  apply_url?: string;
  code?: string | number;
  data: Record<string, any>;
  length: number;
  message?: string;
  permission?: any;
  result: boolean;
  rowKeys: string[];
  size: number;
  source: 'worker';
  status?: number;
  timings?: Record<string, number>;
}

interface PendingSearchRequest {
  onProgress?: (_progress: SearchStreamProgress) => void;
  reject: (_error: Error) => void;
  resolve: (_value: SearchStreamResult) => void;
  startedAt: number;
  timer: ReturnType<typeof setTimeout> | null;
}

const DEFAULT_DIAGNOSTIC_TIMEOUT = 8000;
const WORK_ID = 'retrieve-search-ingest';

const buildSearchUrl = (baseURL: string, searchPath: string) => {
  const normalizedBase = baseURL.startsWith('http')
    ? baseURL.replace(/\/$/, '')
    : `${window.location.origin}${baseURL.startsWith('/') ? '' : '/'}${baseURL}`.replace(/\/$/, '');
  const normalizedPath = searchPath.startsWith('/') ? searchPath : `/${searchPath}`;
  const url = new URL(`${normalizedBase}${normalizedPath}`);
  url.searchParams.set('stream', 'true');
  return url.toString();
};

class RetrieveSearchWorkerService {
  private workerSupported = typeof Worker !== 'undefined' && typeof URL !== 'undefined';
  private activeWorker: Worker | null = null;
  private searchQueue: Promise<void> = Promise.resolve();
  private pendingRequests = new Map<string, PendingSearchRequest>();
  private activeRequestId: string | null = null;
  /** 排队尚未执行或主动取消的 requestId */
  private canceledRequestIds = new Set<string>();

  constructor() {
    workerManagerService.register({
      description: '检索 /search NDJSON 流式请求、解析并写入 IndexedDB 的 WebWorker',
      getRuntimeStatus: () => this.getRuntimeStatus(),
      id: WORK_ID,
      kind: 'web-worker',
      name: 'Retrieve Search Worker',
      ping: () => this.testConnection(),
    });
  }

  getRuntimeStatus() {
    return {
      activeRequestId: this.activeRequestId,
      activeWorker: !!this.activeWorker,
      baseURI: typeof document !== 'undefined' ? document.baseURI : '',
      indexedDBSupported: storageHealthService.isIndexedDBSupported(),
      pendingRequests: this.pendingRequests.size,
      staticUrl: typeof window !== 'undefined' ? String((window as any).BK_STATIC_URL || '') : '',
      userAgent: typeof navigator !== 'undefined' ? navigator.userAgent : '',
      workerSupported: this.workerSupported,
      workerUrl: this.getWorkerUrl(),
    };
  }

  getWorkerUrl() {
    return getRetrieveSearchWorkerUrl();
  }

  /**
   * 按 requestId 取消检索。未传 id 时取消当前 active（兼容旧调用）。
   * 排队中尚未 dispatch 的请求也会被标记取消，避免误跑。
   */
  cancelSearch(requestId?: string | null) {
    const id = requestId || this.activeRequestId;
    if (!id) return;

    this.canceledRequestIds.add(id);
    this.activeWorker?.postMessage({ id, pageInstanceId: PAGE_INSTANCE_ID, type: 'cancel' });

    const pending = this.pendingRequests.get(id);
    if (pending) {
      if (pending.timer) clearTimeout(pending.timer);
      this.pendingRequests.delete(id);
      pending.reject(new Error('Search request canceled'));
    }
    if (this.activeRequestId === id) {
      this.activeRequestId = null;
    }
  }

  cancelActiveSearch() {
    this.cancelSearch(this.activeRequestId);
  }

  async testConnection(timeout = DEFAULT_DIAGNOSTIC_TIMEOUT) {
    const status = this.getRuntimeStatus();
    if (!this.workerSupported) {
      return { ...status, ok: false, error: 'WebWorker is not supported' };
    }

    let worker: Worker | null = null;
    let timer: ReturnType<typeof setTimeout> | null = null;
    const id = `worker-diagnostic:${Date.now()}`;

    try {
      worker = this.createWorker();
      return await new Promise<any>(resolve => {
        const cleanup = () => {
          if (timer) clearTimeout(timer);
          if (worker) {
            worker.onmessage = null;
            worker.onerror = null;
            worker.terminate();
            worker = null;
          }
        };

        timer = setTimeout(() => {
          cleanup();
          resolve({ ...status, ok: false, error: `WebWorker diagnostic timeout after ${timeout}ms` });
        }, timeout);

        worker!.onmessage = event => {
          if (event.data?.id !== id) return;
          cleanup();
          resolve({ ...status, ok: !!event.data?.ok, message: event.data });
        };

        worker!.onerror = error => {
          cleanup();
          resolve({ ...status, ok: false, error: error.message || 'WebWorker script load failed' });
        };

        worker!.postMessage({ id, type: 'ping' });
      });
    } catch (error) {
      if (timer) clearTimeout(timer);
      worker?.terminate();
      return { ...status, ok: false, error: error instanceof Error ? error.message : String(error) };
    }
  }

  async searchStream(request: SearchStreamRequest): Promise<SearchStreamResult> {
    const id = createRequestId('search-stream');
    request.onRequestId?.(id);

    const run = () => this.searchStreamInternal(request, id);
    const task = this.searchQueue.then(run, run);
    this.searchQueue = task.then(
      () => undefined,
      () => undefined,
    );
    return task;
  }

  private async searchStreamInternal(request: SearchStreamRequest, id: string): Promise<SearchStreamResult> {
    const startedAt = Date.now();
    const timeout = request.timeout ?? computeIngestTimeout(8 * 1024 * 1024);

    if (this.canceledRequestIds.has(id)) {
      this.canceledRequestIds.delete(id);
      throw new Error('Search request canceled');
    }

    workerManagerService.incrementMetric(WORK_ID, 'searchStart');
    workerManagerService.update(WORK_ID, {
      metrics: {
        lastQueryKey: request.queryKey,
        lastSearchTimeout: timeout,
        lastWriteMode: request.writeMode || 'replace',
      },
      state: 'running',
      url: this.getWorkerUrl(),
    });

    // logRetrieveSearchIngest('info', 'dispatch search stream to worker', {
    //   queryKey: request.queryKey,
    //   source: 'worker',
    //   stage: 'prepare',
    //   writeMode: request.writeMode,
    // });

    if (!this.workerSupported) {
      throw new Error('WebWorker is not supported');
    }

    const failure = await storageHealthService.checkIndexedDB();
    if (this.canceledRequestIds.has(id)) {
      this.canceledRequestIds.delete(id);
      throw new Error('Search request canceled');
    }
    if (failure) {
      const error = new IndexedDBSearchError(failure);
      this.recordFailure(error.message, 'indexeddb', Date.now() - startedAt, request.queryKey);
      throw error;
    }

    const worker = this.ensureWorker();
    this.activeRequestId = id;
    const url = buildSearchUrl(request.baseURL, request.searchPath);

    return await new Promise<SearchStreamResult>((resolve, reject) => {
      const cleanupRequest = (shouldResetWorker: boolean) => {
        const pending = this.pendingRequests.get(id);
        if (!pending) return;
        if (pending.timer) clearTimeout(pending.timer);
        this.pendingRequests.delete(id);
        this.canceledRequestIds.delete(id);
        if (this.activeRequestId === id) {
          this.activeRequestId = null;
        }
        if (shouldResetWorker) {
          this.resetWorker('request-failed');
        }
      };

      const timer = setTimeout(() => {
        worker.postMessage({ id, pageInstanceId: PAGE_INSTANCE_ID, type: 'cancel' });
        cleanupRequest(true);
        const message = `WebWorker search stream timeout after ${timeout}ms`;
        this.recordFailure(message, 'timeout', Date.now() - startedAt, request.queryKey);
        reject(new Error(message));
      }, timeout);

      this.pendingRequests.set(id, { onProgress: request.onProgress, reject, resolve, startedAt, timer });

      try {
        worker.postMessage(toWorkerMessage({
          id,
          pageInstanceId: PAGE_INSTANCE_ID,
          body: request.body,
          fieldMetadata: request.fieldMetadata || {},
          fieldNames: request.fieldNames || [],
          headers: request.headers || {},
          method: 'POST',
          queryKey: request.queryKey,
          rowStore: request.rowStore || 'retrieveRows',
          startSeq: request.startSeq || 0,
          type: 'search-stream',
          url,
          writeMode: request.writeMode || 'replace',
        }));
      } catch (error) {
        cleanupRequest(true);
        const detail = error instanceof Error ? error.message : String(error);
        this.recordFailure(detail, 'post-message', Date.now() - startedAt, request.queryKey);
        reject(new Error(`Failed to dispatch search stream to WebWorker: ${detail}`));
      }
    });
  }

  private ensureWorker() {
    if (this.activeWorker) return this.activeWorker;
    const worker = this.createWorker();
    worker.onmessage = event => this.handleWorkerMessage(event);
    worker.onerror = error => this.handleWorkerRuntimeError(error);
    worker.onmessageerror = error => this.handleWorkerMessageError(error);
    this.activeWorker = worker;
    return worker;
  }

  private handleWorkerMessage(event: MessageEvent<any>) {
    const message = event.data;
    const id = message?.id;
    if (!id) return;

    if (message.progress) {
      const pending = this.pendingRequests.get(id);
      // logRetrieveSearchIngest('info', `worker search progress: ${message.stage}`, {
      //   queryKey: message.queryKey,
      //   rowCount: message.rowCount,
      //   source: 'worker',
      //   stage: message.stage,
      // });
      pending?.onProgress?.({
        meta: message.meta,
        queryKey: message.queryKey,
        rowCount: message.rowCount,
        rowKeys: message.rowKeys,
        stage: message.stage,
      });
      return;
    }

    const pending = this.pendingRequests.get(id);
    if (!pending) return;

    if (pending.timer) clearTimeout(pending.timer);
    this.pendingRequests.delete(id);
    this.canceledRequestIds.delete(id);
    if (this.activeRequestId === id) {
      this.activeRequestId = null;
    }

    if (!message.ok) {
      const failure = message.indexedDBFailure ??
        (isIndexedDBUnavailableMessage(message.error) ? diagnoseIndexedDB(message.error, 'worker-write') : undefined);
      if (failure) {
        // Worker 串行执行。丢弃失败的独立 Dexie 连接，不禁用主线程读取已缓存的分页。
        this.resetWorker('indexeddb');
        const error = new IndexedDBSearchError(failure);
        this.recordFailure(error.message, 'indexeddb', Date.now() - pending.startedAt, message.queryKey, message.timings);
        pending.reject(error);
        return;
      }
      const errorCategory = (message.errorCategory ||
        categorizeIngestError(message.error)) as RetrieveSearchIngestErrorCategory;
      this.recordFailure(
        message.error || 'WebWorker search stream failed',
        errorCategory,
        Date.now() - pending.startedAt,
        message.queryKey,
        message.timings,
      );
      pending.reject(new Error(message.error || 'WebWorker search stream failed'));
      return;
    }

    workerManagerService.incrementMetric(WORK_ID, 'searchSuccess');
    workerManagerService.update(WORK_ID, {
      lastError: undefined,
      lastOkAt: Date.now(),
      metrics: {
        lastSearchDuration: Date.now() - pending.startedAt,
        lastSearchRows: message.size || 0,
        lastSearchTimings: message.timings || {},
      },
      state: 'idle',
    });

    // logRetrieveSearchIngest('info', 'search stream completed in worker', {
    //   durationMs: Date.now() - pending.startedAt,
    //   rowCount: message.size || 0,
    //   source: 'worker',
    //   stage: 'complete',
    //   timings: message.timings,
    // });

    pending.resolve({
      apply_url: message.response?.apply_url,
      code: message.response?.code,
      data: message.response?.data ?? {},
      length: message.size || 0,
      message: message.response?.message,
      permission: message.response?.permission,
      result: !!message.response?.result,
      rowKeys: message.rowKeys || [],
      size: message.size || 0,
      source: 'worker',
      status: message.response?.status,
      timings: message.timings,
    });
  }

  private handleWorkerRuntimeError(error: ErrorEvent | string) {
    const detail =
      error instanceof ErrorEvent
        ? `${error.message || 'WebWorker script load failed'}${error.filename ? ` (${error.filename}:${error.lineno}:${error.colno})` : ''}`
        : String(error);
    this.rejectAllPending(new Error(detail), 'worker-load');
    this.resetWorker('runtime-error');
  }

  private handleWorkerMessageError(error: MessageEvent) {
    const detail = `WebWorker message error: ${String(error?.data || error)}`;
    this.rejectAllPending(new Error(detail), 'post-message');
    this.resetWorker('message-error');
  }

  private rejectAllPending(error: Error, category: RetrieveSearchIngestErrorCategory) {
    Array.from(this.pendingRequests.entries()).forEach(([, pending]) => {
      if (pending.timer) clearTimeout(pending.timer);
      this.recordFailure(error.message, category, Date.now() - pending.startedAt);
      pending.reject(error);
    });
    this.pendingRequests.clear();
    this.canceledRequestIds.clear();
    this.activeRequestId = null;
  }

  private resetWorker(_reason: string) {
    if (!this.activeWorker) return;
    // logRetrieveSearchIngest('warn', `reset retrieve-search worker: ${_reason}`, {
    //   pendingRequests: this.pendingRequests.size,
    //   source: 'worker',
    //   stage: 'prepare',
    // });
    this.activeWorker.onmessage = null;
    this.activeWorker.onerror = null;
    this.activeWorker.onmessageerror = null;
    this.activeWorker.terminate();
    this.activeWorker = null;
  }

  private recordFailure(
    message: string,
    errorCategory: RetrieveSearchIngestErrorCategory,
    durationMs: number,
    queryKey?: string,
    timings?: Record<string, number>,
  ) {
    workerManagerService.incrementMetric(WORK_ID, errorCategory === 'timeout' ? 'searchTimeout' : 'searchFailed');
    workerManagerService.update(WORK_ID, {
      lastError: message,
      metrics: {
        lastFailureCategory: errorCategory,
        lastFailureDuration: durationMs,
        lastFailureTimings: timings,
      },
      state: 'error',
    });
    // logRetrieveSearchIngest('warn', message, {
    //   durationMs,
    //   errorCategory,
    //   queryKey,
    //   source: 'worker',
    //   timings,
    // });
  }

  private createWorker() {
    return createRetrieveSearchWorker();
  }
}

export const retrieveSearchWorkerService = new RetrieveSearchWorkerService();

// 兼容旧引用
export const retrieveSearchWorkerIngestService = retrieveSearchWorkerService;
