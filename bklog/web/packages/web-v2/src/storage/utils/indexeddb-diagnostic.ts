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

export const INDEXEDDB_UNUSABLE = 'IndexedDB is not usable in WebWorker search';

export interface IndexedDBFailure {
  stage: 'support-check' | 'open' | 'worker-write' | 'read' | 'write' | 'recheck';
  category: 'unsupported' | 'restricted' | 'quota' | 'blocked' | 'open-failed' | 'unknown';
  errorName: string;
}

// Dexie 会把 DOMException 包在 inner / BulkError.failures 中。仅传递已知异常名，
// 原始 message 可能包含行内容或查询条件，不进入检索状态和埋点。
export function diagnoseIndexedDB(error: unknown, stage: IndexedDBFailure['stage']): IndexedDBFailure {
  const cause = error as { name?: string; message?: string; inner?: Error; failures?: Error[] } | null;
  const inner = cause?.inner || cause?.failures?.[0];
  const text = `${inner?.name || ''} ${inner?.message || ''} ${cause?.name || ''} ${cause?.message || (typeof error === 'string' ? error : '')}`;
  const errorName =
    text.match(
      /\b(?:QuotaExceeded|Security|NotAllowed|NotSupported|MissingAPI|Blocked|Version|Upgrade|OpenFailed|DatabaseClosed|InvalidState|Unknown|Abort|Bulk|ReadOnly|TransactionInactive)Error\b/i,
    )?.[0] || '';
  let category: IndexedDBFailure['category'] = 'unknown';
  if (/QuotaExceededError|disk.*full|insufficient.*space|storage limit|quota exceeded/i.test(text)) {
    category = 'quota';
  } else if (
    /SecurityError|NotAllowedError|access.*denied|permission.*denied|storage.*disabled|incognito|private browsing|third-party/i.test(
      text,
    )
  ) {
    category = 'restricted';
  } else if (
    /MissingAPIError|NotSupportedError|indexeddb.*(?:undefined|not supported|disabled)|does not support indexeddb/i.test(
      text,
    )
  ) {
    category = 'unsupported';
  } else if (/blocked|VersionError|version.*change|UpgradeError/i.test(text)) {
    category = 'blocked';
  } else if (
    /OpenFailedError|open failed|DatabaseClosedError|InvalidStateError|UnknownError|backing store|corrupt|IDBFactory|IDBDatabase|leveldb|sqlite/i.test(
      text,
    )
  ) {
    category = 'open-failed';
  }
  return { stage, category, errorName };
}

export class IndexedDBSearchError extends Error {
  constructor(readonly indexedDBFailure: IndexedDBFailure) {
    super(INDEXEDDB_UNUSABLE);
  }
}

// 兼容已加载旧 Worker 的页面，只识别明确的存储错误，不拦截业务配额、网络和解析异常。
export function isIndexedDBUnavailableMessage(message?: string | null) {
  if (!message) return false;
  return (
    /^IndexedDB (?:is not usable\b|open failed|(?:is )?(?:not supported|unsupported|disabled|unavailable)|不可用|不支持)/i.test(
      message,
    ) ||
    /^\[(?:write|indexeddb)\].*(?:IndexedDB|QuotaExceededError|SecurityError|OpenFailedError|DatabaseClosedError|VersionError|BlockedError|IDBFactory|IDBDatabase)/i.test(
      message,
    )
  );
}

export function inspectIndexedDB() {
  try {
    if (typeof window !== 'undefined' && typeof window.indexedDB?.open === 'function') return;
    return diagnoseIndexedDB('MissingAPIError', 'support-check');
  } catch (error) {
    // 沙箱或站点策略可能在读取属性时即抛出 SecurityError。
    return diagnoseIndexedDB(error, 'support-check');
  }
}

// 仅在检索失败后的诊断面板中读取环境信息，不根据 UA 或无痕模式猜测存储权限。
export function inspectStorageEnvironment() {
  const api = inspectIndexedDB();
  return {
    supported: typeof window.IDBFactory === 'function' || 'indexedDB' in window,
    api: api?.category === 'restricted' ? 'denied' : api ? 'unavailable' : 'available',
    secure: window.isSecureContext,
    embedded: window.self !== window.top,
  } as const;
}

export async function estimateStorageUsage(): Promise<number | undefined> {
  // 站点配额是估算值，不能据此判定系统磁盘已满，也不能阻塞读写检测。
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    const storage = window.navigator.storage;
    if (!storage?.estimate) return;
    const estimate = await Promise.race([
      storage.estimate(),
      new Promise<undefined>(resolve => {
        timeout = setTimeout(() => resolve(undefined), 1200);
      }),
    ]);
    const { usage, quota } = estimate ?? {};
    if (typeof usage !== 'number' || !quota || quota <= 0 || usage < 0 || !Number.isFinite(usage / quota)) return;
    return Math.floor((usage / quota) * 100);
  } catch {
    // 受限页面可能连 navigator.storage 属性也不能访问。
    return undefined;
  } finally {
    clearTimeout(timeout);
  }
}

export function getStorageChecks(
  environment: ReturnType<typeof inspectStorageEnvironment>,
  result?: { failure?: IndexedDBFailure; usage?: number },
) {
  const { supported, api, secure, embedded } = environment;
  const { failure, usage } = result ?? {};
  const skipped = api !== 'available' || failure?.stage === 'support-check';
  const failedOpen = failure?.stage === 'open';
  return {
    browser: supported ? 'supported' : 'missing',
    api,
    secure: typeof secure !== 'boolean' ? 'unknown' : secure ? 'secure' : 'insecure',
    page: embedded ? 'embedded' : 'standalone',
    open: skipped ? 'skipped' : !result ? 'checking' : failedOpen ? 'failed' : 'passed',
    transaction: skipped || failedOpen ? 'skipped' : !result ? 'checking' : failure ? 'failed' : 'passed',
    usage: !result ? 'checking' : usage === undefined ? 'unknown' : `${usage}%`,
  };
}

export function getStorageSteps(
  environment: ReturnType<typeof inspectStorageEnvironment>,
  category: IndexedDBFailure['category'],
  usage?: number,
) {
  const steps = new Set<string>();
  // Dexie 在页面初始化时获取 API。恢复站点权限后，旧实例仍可能报 MissingAPIError。
  if (category === 'unsupported' && environment.api === 'available') steps.add('reload');
  if (category === 'quota') steps.add('space');
  if (category === 'blocked' || category === 'open-failed') steps.add('tabs');
  if (environment.embedded) steps.add('frame');
  if (environment.secure === false) steps.add('https');
  if (category === 'restricted' || environment.api !== 'available') steps.add('permissions');
  if (usage !== undefined && usage >= 95) steps.add('space');
  if (category === 'unknown') {
    steps.add('permissions');
    steps.add('space');
    steps.add('tabs');
  }
  steps.add('policy');
  return [...steps];
}
