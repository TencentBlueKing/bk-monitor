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
  diagnoseIndexedDB,
  estimateStorageUsage,
  inspectIndexedDB,
  type IndexedDBFailure,
} from '../utils/indexeddb-diagnostic';
import { createRequestId, PAGE_INSTANCE_ID } from '../utils/page-instance';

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
  private indexedDBCheck?: Promise<IndexedDBFailure | undefined>;
  private readonly pageInstanceId = PAGE_INSTANCE_ID;
  private lastWarning = 0;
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
    return !inspectIndexedDB();
  }

  isWorkerSupported() {
    return typeof Worker !== 'undefined' && typeof URL !== 'undefined';
  }

  async ensureIndexedDBUsable() {
    return !(await this.checkIndexedDB());
  }

  checkIndexedDB() {
    return (this.indexedDBCheck ??= this.probeIndexedDB(false));
  }

  recheckIndexedDB() {
    this.indexedDBCheck = this.probeIndexedDB(true);
    return this.indexedDBCheck;
  }

  // 自动诊断只展示结果，不改变共享连接的可用性，也不发起检索。
  async diagnoseSearchStorage(retry = false) {
    const [failure, usage] = await Promise.all([
      retry ? this.recheckIndexedDB() : this.probeIndexedDB(true),
      estimateStorageUsage(),
    ]);
    return { failure, usage };
  }

  private async verifyReadWrite() {
    const key = createRequestId('indexeddb-check');
    // 同一事务内创建、读取并删除探测记录；任一步异常均回滚，不覆盖业务数据。
    await db.transaction('rw', db.keyValues, async () => {
      await db.keyValues.add({ key, value: true, updatedAt: Date.now(), expireAt: 0 });
      if (!(await db.keyValues.get(key))?.value) throw new Error('InvalidStateError');
      await db.keyValues.delete(key);
    });
  }

  private async probeIndexedDB(recheck: boolean): Promise<IndexedDBFailure | undefined> {
    const unsupported = inspectIndexedDB();
    if (unsupported) return unsupported;

    // 其他标签占用旧版本时 open() 会一直等待，而不是 reject。
    let rejectProbe!: (error: Error) => void;
    const interruption = new Promise<never>((_, reject) => {
      rejectProbe = reject;
    });
    let stage: IndexedDBFailure['stage'] = 'open';
    const onBlocked = () => rejectProbe(new Error('BlockedError'));
    // 同一连接再次 open 时 Dexie 可能复用之前仍在等待的请求，不会再次触发 blocked。
    const timeout = setTimeout(() => rejectProbe(new Error('OpenFailedError')), 8000);
    try {
      db.on('blocked', onBlocked);
      await Promise.race([db.open(), interruption]);
      if (recheck) {
        stage = 'recheck';
        await Promise.race([this.verifyReadWrite(), interruption]);
      }
      return undefined;
    } catch (error) {
      return diagnoseIndexedDB(error, stage);
    } finally {
      clearTimeout(timeout);
      db.on('blocked').unsubscribe(onBlocked);
    }
  }

  resetIndexedDBUsable() {
    this.indexedDBCheck = undefined;
  }

  notifyCompatibilityIssue() {
    // 合并同一次渲染的并发失败，不能让后续分页失败在整个会话中静默。
    if (Date.now() - this.lastWarning < 3000) return;
    this.lastWarning = Date.now();
    const message = 'IndexedDB 读写失败，请检查站点存储权限和可用空间后重试。';
    showWarning((window as any).mainComponent?.$t?.(message) || message);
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
}

export const storageHealthService = new StorageHealthService();
