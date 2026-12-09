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

export const RETRIEVE_SEARCH_INGEST_LOG_PREFIX = '[retrieve-search-ingest]';

export type RetrieveSearchIngestStage =
  | 'decode'
  | 'fallback'
  | 'fetch'
  | 'parse'
  | 'post-message'
  | 'prepare'
  | 'start'
  | 'write'
  | 'complete';

export type RetrieveSearchIngestErrorCategory =
  | 'indexeddb'
  | 'invalid-response'
  | 'parse'
  | 'post-message'
  | 'timeout'
  | 'unknown'
  | 'unsupported'
  | 'worker-load'
  | 'worker-message';

export interface RetrieveSearchIngestLogContext {
  blobBytes?: number;
  durationMs?: number;
  errorCategory?: RetrieveSearchIngestErrorCategory;
  listLength?: number;
  originLogListLength?: number;
  queryKey?: string;
  rowCount?: number;
  source?: 'main-thread' | 'worker';
  stage?: RetrieveSearchIngestStage;
  textBytes?: number;
  timings?: Record<string, number>;
  writeMode?: string;
}

const MIN_INGEST_TIMEOUT = 120000;
const MAX_INGEST_TIMEOUT = 600000;
const TIMEOUT_BYTES_PER_MS = 64 * 1024;

export function formatBytes(bytes?: number) {
  if (typeof bytes !== 'number' || Number.isNaN(bytes)) return 'unknown';
  if (bytes < 1024) return `${bytes}B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)}KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)}MB`;
}

export function computeIngestTimeout(blobBytes = 0) {
  const sizeBasedTimeout = Math.ceil(blobBytes / TIMEOUT_BYTES_PER_MS);
  return Math.min(MAX_INGEST_TIMEOUT, Math.max(MIN_INGEST_TIMEOUT, sizeBasedTimeout));
}

export function categorizeIngestError(error: unknown): RetrieveSearchIngestErrorCategory {
  const message = error instanceof Error ? error.message : String(error);
  const normalized = message.toLowerCase();

  if (normalized.includes('timeout')) return 'timeout';
  if (
    normalized.includes('indexeddb') ||
    normalized.includes('quotaexceedederror') ||
    normalized.includes('openfailederror') ||
    normalized.includes('databaseclosederror') ||
    normalized.includes('blockederror') ||
    normalized.includes('versionerror') ||
    normalized.includes('idbfactory') ||
    normalized.includes('idbdatabase') ||
    normalized.includes('backing store') ||
    normalized.includes('object store') ||
    normalized.includes('quota')
  ) {
    return 'indexeddb';
  }
  if (normalized.includes('not supported') || normalized.includes('notsupportederror')) return 'unsupported';
  if (normalized.includes('script load failed') || normalized.includes('importscripts')) return 'worker-load';
  if (normalized.includes('message error') || normalized.includes('messageerror')) return 'post-message';
  if (normalized.includes('invalid search response')) return 'invalid-response';
  if (
    normalized.includes('json') ||
    normalized.includes('unexpected token') ||
    normalized.includes('parse') ||
    normalized.includes('decode')
  ) {
    return 'parse';
  }
  if (normalized.includes('webworker')) return 'worker-message';
  return 'unknown';
}

export function logRetrieveSearchIngest(
  level: 'info' | 'warn' | 'error',
  message: string,
  context: RetrieveSearchIngestLogContext = {},
) {
  const payload = {
    ...context,
    blobSize: formatBytes(context.blobBytes),
    textSize: formatBytes(context.textBytes),
  };
  const logger = level === 'error' ? console.error : level === 'warn' ? console.warn : console.info;
  logger(`${RETRIEVE_SEARCH_INGEST_LOG_PREFIX} ${message}`, payload);
}
