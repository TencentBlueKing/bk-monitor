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

import db from '../core/db';
import {
  classifyIndexedDBError,
  collectRuntimeEnvironmentSnapshot,
  type IndexedDBDiagnosticInfo,
  type IndexedDBFailureStage,
} from '../utils/indexeddb-diagnostic';
import { PAGE_INSTANCE_ID } from '../utils/page-instance';

const SUPPORT_NOTICE_KEY = '__bklog_storage_support_notice__';
const ACTIVE_QUERY_TTL = 5 * 60 * 1000;
const ACTIVE_QUERY_HEARTBEAT = 60 * 1000;

const getMessageInstance = () => {
  const mainComponent = (window as any).mainComponent;
  return mainComponent?.$bkMessage || mainComponent?.$bkNotify || null;
};

const showWarning = (message: string) => {
  const messageInstance = getMessageInstance();
  if (typeof messageInstance === 'function') {
    messageInstance({
      theme: 'warning',
      message,
    });
    return;
  }

  console.warn(message);
};

class StorageHealthService {
  private indexedDBUsable: boolean | null = null;
  private indexedDBDiagnostic: IndexedDBDiagnosticInfo | null = null;
  private readonly pageInstanceId = PAGE_INSTANCE_ID;
  private workerFallbackNotified = false;
  private indexedDBFallbackNotified = false;
  private compatibilityNotified = false;
  private activeQueryKey = '';
  private heartbeatTimer: ReturnType<typeof setInterval> | null = null;
  private activeMutation = Promise.resolve();

  constructor() {
    if (typeof window !== 'undefined') {
      window.addEventListener('pagehide', () => {
        this.stopHeartbeat();
        void this.enqueueActiveMutation(() => this.deleteActiveOwner());
      });
      window.addEventListener('pageshow', event => {
        if ((event as PageTransitionEvent).persisted && this.activeQueryKey) {
          this.startHeartbeat();
          void this.enqueueActiveMutation(() => this.persistActiveQuery(this.activeQueryKey));
        }
      });
    }
  }

  isIndexedDBSupported() {
    return typeof window !== 'undefined' && typeof window.indexedDB !== 'undefined';
  }

  isWorkerSupported() {
    return typeof Worker !== 'undefined' && typeof URL !== 'undefined';
  }

  async ensureIndexedDBUsable() {
    if (this.indexedDBUsable !== null) return this.indexedDBUsable;

    if (!this.isIndexedDBSupported()) {
      this.recordIndexedDBFailure(new Error('window.indexedDB is undefined'), 'support-check');
      return false;
    }

    try {
      await db.open();
      this.indexedDBUsable = true;
      this.indexedDBDiagnostic = {
        ...collectRuntimeEnvironmentSnapshot(),
        usable: true,
        supported: true,
        category: 'none',
        errorName: '',
        errorMessage: '',
        stage: 'none',
        timestamp: Date.now(),
      };
      return true;
    } catch (error) {
      console.warn('[bklog-storage] IndexedDB open failed', error);
      this.recordIndexedDBFailure(error, 'open');
      return false;
    }
  }

  recordIndexedDBFailure(
    error: unknown,
    stage: IndexedDBFailureStage = 'open',
    explicit?: { errorMessage?: string; errorName?: string },
  ) {
    const env = collectRuntimeEnvironmentSnapshot();
    const classified = classifyIndexedDBError(error, {
      supported: env.supported,
      errorName: explicit?.errorName,
      errorMessage: explicit?.errorMessage,
    });
    this.indexedDBUsable = false;
    this.indexedDBDiagnostic = {
      ...env,
      usable: false,
      category: classified.category,
      errorName: classified.errorName,
      errorMessage: classified.errorMessage,
      stage,
      timestamp: Date.now(),
    };
    return this.indexedDBDiagnostic;
  }

  getIndexedDBDiagnostic(): IndexedDBDiagnosticInfo {
    const env = collectRuntimeEnvironmentSnapshot();
    if (this.indexedDBDiagnostic) {
      return {
        ...this.indexedDBDiagnostic,
        ...env,
      };
    }

    return {
      ...env,
      usable: this.indexedDBUsable,
      category: this.indexedDBUsable === false ? 'unknown' : 'none',
      errorName: '',
      errorMessage: '',
      stage: 'none',
      timestamp: Date.now(),
    };
  }

  async recheckIndexedDBUsable() {
    if (this.indexedDBUsable === false && db.isOpen()) {
      try {
        db.close();
      } catch {
        // Ignore close error on broken database handle before re-probing.
      }
    }
    this.resetIndexedDBUsable();
    const usable = await this.ensureIndexedDBUsable();
    if (!usable) {
      return false;
    }

    try {
      await db.activeRetrieveQueries.limit(1).toArray();
      return true;
    } catch (error) {
      console.warn('[bklog-storage] IndexedDB probe read failed', error);
      this.recordIndexedDBFailure(error, 'open');
      return false;
    }
  }

  resetIndexedDBUsable() {
    this.indexedDBUsable = null;
    this.indexedDBDiagnostic = null;
  }

  notifyCompatibilityIssue(reason?: string) {
    if (this.compatibilityNotified || this.safeSessionGet(SUPPORT_NOTICE_KEY) === '1') return;
    this.compatibilityNotified = true;
    this.safeSessionSet(SUPPORT_NOTICE_KEY, '1');
    showWarning(
      reason ||
        '当前浏览器不支持或限制了 IndexedDB，日志检索结果暂无法写入本地缓存并展示，请按页面排查方案检查浏览器环境后重试。',
    );
  }

  notifyWorkerFallback(reason?: string) {
    if (this.workerFallbackNotified) return;
    this.workerFallbackNotified = true;
    showWarning(
      reason || 'WebWorker 解析检索结果失败，已自动降级为主线程解析；功能不受影响，但大数据检索期间页面可能短暂卡顿。',
    );
  }

  notifyIndexedDBFallback(reason?: string) {
    if (this.indexedDBFallbackNotified) return;
    this.indexedDBFallbackNotified = true;
    showWarning(
      reason ||
        'IndexedDB 写入检索结果失败，已自动降级为当前页面内存缓存；功能可继续使用，但刷新或切换页面后结果缓存不会保留。',
    );
  }

  markActiveQuery(queryKey: string) {
    if (!queryKey) return Promise.resolve();
    this.activeQueryKey = queryKey;
    this.startHeartbeat();
    return this.enqueueActiveMutation(() => this.persistActiveQuery(queryKey));
  }

  clearActiveQuery(queryKey?: string) {
    if (queryKey && this.activeQueryKey && this.activeQueryKey !== queryKey) return Promise.resolve();
    this.activeQueryKey = '';
    this.stopHeartbeat();
    return this.enqueueActiveMutation(() => this.deleteActiveOwner());
  }

  async getActiveQueryKeys() {
    await this.activeMutation;
    if (!(await this.ensureIndexedDBUsable())) {
      return this.activeQueryKey ? [this.activeQueryKey] : [];
    }
    const now = Date.now();
    try {
      await db.activeRetrieveQueries.where('expireAt').belowOrEqual(now).delete();
      const records = await db.activeRetrieveQueries.where('expireAt').above(now).toArray();
      return Array.from(new Set(records.map(record => record.queryKey).filter(Boolean)));
    } catch (error) {
      console.warn('[bklog-storage] get active query keys failed', error);
      return this.activeQueryKey ? [this.activeQueryKey] : [];
    }
  }

  getPageInstanceId() {
    return this.pageInstanceId;
  }

  private async deleteActiveOwner() {
    try {
      if (await this.ensureIndexedDBUsable()) {
        await db.activeRetrieveQueries.delete(this.pageInstanceId);
      }
    } catch (error) {
      console.warn('[bklog-storage] clear active query failed', error);
    }
  }

  private async persistActiveQuery(queryKey: string) {
    try {
      if (!(await this.ensureIndexedDBUsable()) || queryKey !== this.activeQueryKey) return;
      const now = Date.now();
      await db.activeRetrieveQueries.put({
        ownerId: this.pageInstanceId,
        queryKey,
        updatedAt: now,
        expireAt: now + ACTIVE_QUERY_TTL,
      });
    } catch (error) {
      console.warn('[bklog-storage] mark active query failed', error);
    }
  }

  private startHeartbeat() {
    if (this.heartbeatTimer) return;
    this.heartbeatTimer = setInterval(() => {
      if (this.activeQueryKey) {
        const queryKey = this.activeQueryKey;
        void this.enqueueActiveMutation(() => this.persistActiveQuery(queryKey));
      }
    }, ACTIVE_QUERY_HEARTBEAT);
  }

  private stopHeartbeat() {
    if (!this.heartbeatTimer) return;
    clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
  }

  private enqueueActiveMutation(operation: () => Promise<void>) {
    const task = this.activeMutation.then(operation, operation);
    this.activeMutation = task.catch(error => {
      console.warn('[bklog-storage] active query mutation failed', error);
    });
    return task;
  }

  private safeSessionGet(key: string) {
    try {
      return sessionStorage.getItem(key);
    } catch {
      return null;
    }
  }

  private safeSessionSet(key: string, value: string) {
    try {
      sessionStorage.setItem(key, value);
    } catch {
      // Storage access can be denied in private or hardened browser contexts.
    }
  }
}

export const storageHealthService = new StorageHealthService();
