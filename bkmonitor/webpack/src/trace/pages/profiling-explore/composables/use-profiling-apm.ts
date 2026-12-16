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
import { computed, onScopeDispose, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { type ProfilingServiceStatus, enableProfiling, getProfilingServiceStatus } from '../services/profiling-apm';
import { getApplicationSnapshot, restoreApmQuery } from '../utils/apm-query';
import { useProfilingApplication, useProfilingRefresh } from './use-profiling-application';

import type { ProfilingApplicationSnapshot, ProfilingExploreBridgeProps } from '../types/apm';

export type ApmStatus = 'disabled' | 'failed' | 'pending' | 'ready' | 'unreported';

export function useProfilingApm(
  context: ProfilingExploreBridgeProps,
  onQueryChange: (snapshot: ProfilingApplicationSnapshot) => void
) {
  const { t } = useI18n();
  const state = shallowRef(restoreApmQuery(context, context.exploreQuery));
  const query = useProfilingApplication({ state, bizId: computed(() => context.bizId) });
  const status = shallowRef<ApmStatus>('pending');
  const serviceStatus = shallowRef<null | ProfilingServiceStatus>(null);
  const enabling = shallowRef(false);
  const enableError = shallowRef('');
  let request: AbortController;
  let lastSnapshot: string | undefined;
  let receivedService = false;
  const pendingWrites = new Set<string>();

  async function checkStatus() {
    request?.abort();
    request = new AbortController();
    const { signal } = request;
    query.reset();
    status.value = 'pending';
    serviceStatus.value = null;
    enabling.value = false;
    enableError.value = '';
    if (!context.bizId || !context.appName || !context.serviceName) return;
    receivedService = true;
    try {
      const result = await getProfilingServiceStatus(context, signal);
      if (signal.aborted) return;
      serviceStatus.value = result;
      status.value = !result.enabled ? 'disabled' : result.reported ? 'ready' : 'unreported';
      if (status.value === 'ready') await query.loadService();
    } catch {
      if (!signal.aborted) status.value = 'failed';
    }
  }

  async function enable() {
    const info = serviceStatus.value;
    if (context.readonly || !info?.canManage || enabling.value || status.value !== 'disabled') return;
    const { signal } = request;
    enabling.value = true;
    enableError.value = '';
    try {
      await enableProfiling(info.applicationId, signal);
      if (!signal.aborted) await checkStatus();
    } catch {
      if (!signal.aborted) enableError.value = t('开启失败，请重试');
    } finally {
      if (!signal.aborted) enabling.value = false;
    }
  }

  function refresh() {
    if (status.value === 'pending' || enabling.value) return;
    if (status.value !== 'ready') return checkStatus();
    if (!query.detail.value?.data_types.length) return query.loadService();
    query.executeQuery(true);
  }

  const identity = computed(() => JSON.stringify([context.bizId, context.appName, context.serviceName]));
  const time = computed(() => JSON.stringify([context.timeRange, context.timezone]));
  const route = computed(() => JSON.stringify(context.exploreQuery));

  // 宿主一次更新可能同时切换服务、时间和地址栏，优先处理服务切换，避免用旧条件发起中间请求。
  watch(
    [identity, time, route, () => context.refreshImmediate, () => context.refreshInterval],
    ([key, range, snapshot, immediate], [oldKey, oldRange, oldSnapshot, oldImmediate]) => {
      if (key !== oldKey) {
        // 宿主可能先挂载再补齐服务。仅在已经进入过具体服务后才丢弃其旧快照。
        const initial = !receivedService;
        pendingWrites.clear();
        lastSnapshot = initial ? snapshot : undefined;
        state.value = restoreApmQuery(context, initial ? context.exploreQuery : undefined);
        checkStatus();
        return;
      }
      if (snapshot !== oldSnapshot) {
        // 连续编辑时宿主的 replace 可能分多次回传，较早的一次不能覆盖正在输入的条件。
        const echo = pendingWrites.delete(snapshot);
        if (!echo || snapshot === lastSnapshot) pendingWrites.clear();
        if (!echo && snapshot !== lastSnapshot) {
          lastSnapshot = snapshot;
          state.value = restoreApmQuery(context, context.exploreQuery);
          if (status.value === 'ready') query.loadService();
          return;
        }
      }
      if (context.refreshInterval !== state.value.refreshInterval)
        query.patch({ refreshInterval: context.refreshInterval });
      if (range !== oldRange) {
        query.patch({
          timeRange: [...context.timeRange],
          timezone: context.timezone,
          baselineRange: null,
          comparisonRange: null,
        });
        if (status.value === 'ready') refresh();
      } else if (immediate !== oldImmediate) {
        refresh();
      }
    },
    { immediate: true }
  );

  watch(
    [state, query.submitted],
    () => {
      if (status.value !== 'ready' || !query.submitted.value) return;
      const snapshot = getApplicationSnapshot(state.value);
      const serialized = JSON.stringify(snapshot);
      if (serialized === lastSnapshot) return;
      lastSnapshot = serialized;
      pendingWrites.add(serialized);
      onQueryChange(snapshot);
    },
    { flush: 'post' }
  );

  useProfilingRefresh({
    interval: () => context.refreshInterval,
    busy: () => status.value !== 'ready' || query.loading.value || query.refreshBusy.value,
    refresh,
  });
  onScopeDispose(() => request?.abort());

  return { query, status, serviceStatus, enabling, enableError, enable, checkStatus };
}
