import { computed, onMounted, onScopeDispose, shallowRef, watch } from 'vue';

import { random } from 'monitor-common/utils';

import { type MetricMap, buildRumAppRows } from '../rum-controller';
import { getApplicationMetric, getApplications } from '../services/application-list';
import { type TimeRangeType, handleTransformToTimestamp } from '@/components/time-range/utils';
import { getDefaultTimezone, updateTimezone } from '@/i18n/dayjs';

import type { RumTableItem } from '../typings/home';

export function useRumList() {
  const timeRange = shallowRef<TimeRangeType>(['now-15m', 'now']);
  const timezone = shallowRef(getDefaultTimezone());
  const refreshImmediate = shallowRef('');
  const refreshInterval = shallowRef(-1);
  const appListResource = shallowRef<RumTableItem[]>([]);
  const appAsyncResource = shallowRef<MetricMap>({});
  const loading = shallowRef(true);
  const listError = shallowRef(false);
  const metricLoading = shallowRef<Record<string, boolean>>({});
  const metricError = shallowRef<Record<string, boolean>>({});
  let listController: AbortController | null = null;
  let metricController: AbortController | null = null;
  let refreshTimer: ReturnType<typeof setInterval> | undefined;

  const tableData = computed(() => buildRumAppRows(appListResource.value, appAsyncResource.value));
  const hasError = computed(() => listError.value || Object.values(metricError.value).some(Boolean));

  const getRumList = async () => {
    listController?.abort();
    metricController?.abort();
    metricLoading.value = {};
    metricError.value = {};
    listController = new AbortController();
    const { signal } = listController;
    loading.value = true;
    listError.value = false;
    try {
      const { data } = await getApplications(signal);
      if (signal.aborted) return;
      appListResource.value = data;
      getRumAsyncResource();
    } catch {
      if (!signal.aborted) listError.value = true;
    } finally {
      if (!signal.aborted) loading.value = false;
    }
  };

  const getRumAsyncResource = () => {
    metricController?.abort();
    metricController = new AbortController();
    const { signal } = metricController;
    appAsyncResource.value = {};
    metricError.value = {};
    metricLoading.value = {};
    if (!appListResource.value.length) return;
    const [start, end] = handleTransformToTimestamp(timeRange.value);
    const keys = ['lcp_p75', 'js_error_rate', 'api_fail_rate'] as const;
    metricLoading.value = Object.fromEntries(keys.map(key => [key, true]));
    const ids = appListResource.value.map(item => item.application_id);
    for (const key of keys) {
      getApplicationMetric(key, ids, start, end, signal)
        .then(data => {
          if (signal.aborted) return;
          // 异步指标接口可能返回字符串 ID。每列只建一次索引，避免逐行扫描全量指标。
          const byApp = new Map(data.map(item => [String(item.application_id), item]));
          appAsyncResource.value = { ...appAsyncResource.value, [key]: byApp };
        })
        .catch(() => {
          if (!signal.aborted) metricError.value = { ...metricError.value, [key]: true };
        })
        .finally(() => {
          if (!signal.aborted) metricLoading.value = { ...metricLoading.value, [key]: false };
        });
    }
  };

  onScopeDispose(() => {
    listController?.abort();
    metricController?.abort();
    clearInterval(refreshTimer);
  });

  watch(refreshInterval, interval => {
    clearInterval(refreshTimer);
    if (interval > 0) {
      refreshTimer = setInterval(() => {
        if (!loading.value && !Object.values(metricLoading.value).some(Boolean)) getRumList();
      }, interval);
    }
  });

  onMounted(() => {
    getRumList();
  });

  const handleTimeRangeChange = (value: TimeRangeType) => {
    timeRange.value = value;
    if (!loading.value) getRumAsyncResource();
  };

  const handleTimezoneChange = (value: string) => {
    timezone.value = value;
    updateTimezone(value);
  };

  const handleImmediateRefreshChange = () => {
    refreshImmediate.value = random(5).toString();
    getRumList();
  };

  const handleRefreshIntervalChange = (value: number) => {
    refreshInterval.value = value;
  };

  return {
    tableData, loading, listError, hasError, metricLoading,
    timeRange, timezone, refreshImmediate, refreshInterval,
    getRumList, handleTimeRangeChange, handleTimezoneChange, handleImmediateRefreshChange, handleRefreshIntervalChange,
  };
}
