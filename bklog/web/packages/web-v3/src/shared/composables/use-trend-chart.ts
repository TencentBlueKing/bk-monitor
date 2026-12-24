/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import { asDictionary } from '@/shared/utils/typed-record';
import { toWorkerMessage } from '@/shared/lib/worker-message';
import { computed, nextTick, onMounted, onBeforeUnmount, type Ref, watch } from 'vue';

import { formatNumberWithRegex } from '@/shared/lib/util';

import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import type * as Echarts from 'echarts';
import { init as initTrendChart } from './trend-echarts';
import { cloneDeep, debounce, merge } from 'lodash-es';
import { addListener, removeListener } from 'resize-detector';
import { useRoute, useRouter } from "vue-router";

import RetrieveHelper, { RetrieveEvent } from '../../features/retrieval/retrieve-helper';
import { createTrendChartWorker } from './workers/create-trend-chart-worker';
import chartOption, { getSeriesData } from './trend-chart-options';
import { formatTimeStampZone } from '@/shared/global/utils/time';

// Worker 类型定义
interface HistogramBucket {
  key: number; key_as_string: string | null; doc_count: number;
  [field: string]: unknown;
}
interface Histogram { buckets?: HistogramBucket[]; }
interface TrendAggregations { group_by_histogram?: Histogram; }
type TrendPoint = [number, number | null, string | null];
interface ChartWorkerPayload {
  requestId: number;
  aggs: any;
  fieldName?: string;
  gradeOptions: any[];
  isValueMatch: boolean;
  retrieveParams: any;
  runningInterval: string;
  timezone: string;
  isInit?: boolean;
}

interface ChartWorkerResult {
  series: any[];
  xLabelMap: Record<number, string>;
  totalCount: number;
}

export type TrandChartOption = {
  target: Ref<HTMLDivElement | null>;
  handleChartDataZoom?: (_val: any) => void;
  dynamicHeight: Ref<number>;
};

export type EchartData = {
  datapoints: number[][];
  target: string;
  isFinish: boolean;
};
export default ({ target, handleChartDataZoom, dynamicHeight }: TrandChartOption) => {
  let chartInstance: ReturnType<typeof initTrendChart> | null = null;
  const options: any = cloneDeep(chartOption);
  const store = useApplicationStore();
  const router = useRouter();
  const route = useRoute();

  const retrieveParams = computed(() => store.retrieveParams);
  const gradeOptionsGroups = computed(() => {
    return (store.indexFieldInfo.custom_config?.grade_options?.settings ?? []).filter(setting => setting.enable);
  });

  const timezone = computed(() => store.indexItem.timezone);

  /**
   * 匹配规则是否为值匹配
   * 可选值：value、regex
   */
  const isGradeMatchValue = computed(() => {
    return store.indexFieldInfo.custom_config?.grade_options?.valueType === 'value';
  });

  // ======= Worker 相关 =======
  let chartWorker: Worker | null = null;
  let useWorker = false; // 是否使用 Worker
  let workerRequestId = 0;

  const initWorker = () => {
    if (typeof Worker === 'undefined' || useWorker) {
      return;
    }

    try {
      chartWorker = createTrendChartWorker();
      useWorker = true;
    } catch (e) {
      console.warn('Worker 初始化失败，降级到主线程处理:', e);
      useWorker = false;
    }
  };

  const processChartDataWithWorker = (
    aggs: any,
    fieldName: string | undefined,
    gradeOptions: any[],
    retrieveParams: any,
    runningInterval: string,
    timezone: string,
    isInit: boolean,
  ): Promise<ChartWorkerResult> => {
    return new Promise((resolve, reject) => {
      if (!chartWorker || !useWorker) {
        reject(new Error('Worker not available'));
        return;
      }

      workerRequestId += 1;
      const requestId = workerRequestId;
      const timeout = setTimeout(() => {
        chartWorker?.removeEventListener('message', handler);
        reject(new Error('Worker timeout'));
      }, 5000);

      const handler = (event: MessageEvent) => {
        if (event.data.requestId !== requestId) return;
        clearTimeout(timeout);
        chartWorker?.removeEventListener('message', handler);

        if (event.data.success) {
          resolve(event.data.data);
        } else {
          reject(new Error(event.data.error));
        }
      };

      chartWorker.addEventListener('message', handler);
      chartWorker.postMessage(toWorkerMessage({
        requestId,
        aggs,
        fieldName,
        gradeOptions: gradeOptions.filter(setting => setting.enable),
        isValueMatch: isGradeMatchValue.value,
        retrieveParams,
        runningInterval,
        timezone,
        isInit,
      } as ChartWorkerPayload));
    });
  };

  let runningInterval = '1m';
  const delegateMethod = (name: 'dispatchAction', ...args: Parameters<Echarts.ECharts['dispatchAction']>) => {
    return chartInstance?.[name](...args);
  };

  const dispatchAction = (payload: { type: string; key: string; dataZoomSelectActive: boolean; }) => {
    delegateMethod('dispatchAction', payload);
  };

  const getIntervalValue = (interval: string) => {
    const timeunit = asDictionary({
      s: 1,
      m: 60,
      h: 60 * 60,
      d: 24 * 60 * 60,
    });

    const matchs = (interval ?? '1h').match(/(\d+)(s|m|h|d)/)!;
    const num = matchs[1];
    const unit = matchs[2];

    return timeunit[unit] * Number(num);
  };

  const barCount = 60; // auto时展示的柱子数量

  const intervals: [string, number][] = [
    ['d', 86_400],
    ['h', 3600],
    ['m', 60],
    ['s', 1],
  ];

  const xLabelMap = new Map<number, string>(); // 用于存储横坐标标签

  const setRunnningInterval = () => {
    // 1. 若汇聚周期不为auto，则直接使用用户选择的汇聚周期
    if (retrieveParams.value.interval !== 'auto') {
      runningInterval = retrieveParams.value.interval;
      return;
    }

    // 2. 若汇聚周期为auto，则根据时间范围动态计算
    const { start_time: startTime, end_time: endTime } = retrieveParams.value;
    const duration = (endTime - startTime) / 1000;
    const segments = Math.floor(duration / barCount); // 按照指定的柱子数量分割
    for (const [name, seconds] of intervals) {
      if (segments >= seconds) {
        const interval = Math.floor(segments / seconds);
        runningInterval = `${interval >= 1 ? interval : 1}${name}`;
        return name;
      }
    }

    runningInterval = `1${intervals.at(-1)?.[0] ?? 's'}`;
    return runningInterval;
  };

  const initChartData = () => {
    setRunnningInterval();
    return { interval: runningInterval };
  };

  // 时间向下取整
  const getIntegerTime = (time: number) => {
    if (runningInterval === '1d') {
      // 如果周期是 天 则特殊处理
      const step = formatTimeStampZone(time * 1000, timezone.value, 'YYYY-MM-DD');
      return Date.parse(`${step} 00:00:00`) / 1000;
    }

    const intervalTimestamp = getIntervalValue(runningInterval);
    return Math.floor(time / intervalTimestamp) * intervalTimestamp;
  };

  const getDefData = (buckets?: any[]|undefined) => {
    if (buckets?.length) {
      return buckets.map((bucket: { key: any; key_as_string: any; }) => [bucket.key, null, bucket.key_as_string]);
    }

    const data: any[] = [];
    const { start_time: startTime, end_time: endTime } = retrieveParams.value;
    const startValue = getIntegerTime(startTime / 1000);
    let endValue = getIntegerTime(endTime / 1000);
    const intervalTimestamp = getIntervalValue(runningInterval);

    while (endValue > startValue) {
      data.push([endValue * 1000, null, null]);
      endValue -= intervalTimestamp;
    }

    if (endValue < startValue) {
      endValue = startValue;
      data.push([endValue * 1000, null, null]);
    }

    return data;
  };

  const dataset = new Map<string, any>();
  let sortKeys = ['level_1', 'level_2', 'level_3', 'level_4', 'level_5', 'level_6', 'others'];

  const isMatchedGroup = (group: { id?: string; color?: string|undefined; name?: string|undefined; regExp: any; enable?: boolean; fieldValue: any; }, fieldValue: string) => {
    return RetrieveHelper.isMatchedGroup(group, fieldValue, isGradeMatchValue.value);
  };

  // 计算x轴坐标点的时间显示格式
  const getXAxisFormat = (startTime: number, endTime: number, interval: string) => {
    const totalSpan = endTime - startTime; // 查询的总时间范围
    const intervalMs = getIntervalValue(interval) * 1000; // 查询的时间间隔

    // 若时间范围小于1天（<24h）
    if (totalSpan < 24 * 60 * 60 * 1000) {
      if (intervalMs <= 1000) {
        return 'HH:mm:ss.SSS';
      } // <=1s
      if (intervalMs <= 60 * 1000) {
        return 'HH:mm:ss';
      } // 1s~1min
      if (intervalMs <= 60 * 60 * 1000) {
        return 'HH:mm';
      } // 1min~1h
      return 'MM-DD HH:mm'; // >1h
    }
    // 时间范围大于等于1天（>=24h）

    if (intervalMs <= 1000) {
      return 'MM-DD HH:mm:ss.SSS';
    } // <=1s
    if (intervalMs <= 60 * 1000) {
      return 'MM-DD HH:mm:ss';
    } // 1s~1min
    if (intervalMs <= 60 * 60 * 1000) {
      return 'MM-DD HH:mm';
    } // 1min~1h
    if (intervalMs <= 24 * 60 * 60 * 1000) {
      return 'MM-DD HH:mm';
    } // 1h~1d
    return 'YYYY-MM-DD HH:mm'; // >1d
  };

  // 补齐图表数据到指定长度
  const padDataToLength = (data: TrendPoint[], targetLength: number, intervalMs: number) => {
    if (data.length >= targetLength) {
      return data;
    }

    // 按时间升序排序
    data.sort((a, b) => a[0] - b[0]);
    const result = [...data];
    const missing = targetLength - data.length;

    // 计算需要补前面和后面的数量
    const padBefore = Math.floor(missing / 2);
    const padAfter = missing - padBefore;

    // 前补
    const firstTime = data.length ? data[0][0] : Date.now();
    for (let i = 1; i <= padBefore; i++) {
      result.unshift([firstTime - i * intervalMs, null, null]);
    }
    // 后补
    const lastTime = data.length ? data.at(-1)![0] : Date.now();
    for (let i = 1; i <= padAfter; i++) {
      result.push([lastTime + i * intervalMs, null, null]);
    }

    return result;
  };

  // 监听loading, 在接口请求结束时再补充数据
  const loading = computed(() => useRetrieveStore().isTrendDataLoading);
  watch(loading, val => {
    if (val === false) {
      const intervalMs = getIntervalValue(runningInterval) * 1000;
      if (options.series && Array.isArray(options.series)) {
        let hasData = false;
        for (const series of options.series) {
          if (series.data && Array.isArray(series.data) && series.data.length > 0) {
            hasData = true;
            series.data = padDataToLength(series.data, 15, intervalMs);
          }
        }
        if (hasData) {
          updateChart();
        }
      }
    }
  });

  const setGroupData = (group: Histogram, fieldName: string|number, isInit?: boolean|undefined) => {
    const buckets = group?.buckets || [];
    let count = 0;

    const { start_time, end_time } = retrieveParams.value;
    const formatStr = getXAxisFormat(start_time, end_time, runningInterval);

    if (isInit) {
      dataset.clear();
      options.series = [];
      sortKeys = gradeOptionsGroups.value.map(g => g.id);
      const colors: any[] = [];

      for (const newGroup of gradeOptionsGroups.value) {
        if (!dataset.has(newGroup.id)) {
          const dst = getSeriesData({ name: newGroup.name, data: [], color: newGroup.color });
          options.series.push(dst);
          colors.push(newGroup.color);
          const index = options.series.length - 1;
          dataset.set(newGroup.id, {
            group: newGroup,
            dst: options.series[index],
            dataMap: new Map<string, [number, number, null | string]>(),
          });
        }
      }

      options.color = colors;
    }

    // 遍历外层
    for (const bucket of buckets) {
      const { key, key_as_string: keyAsString, doc_count: docCount } = bucket;
      const groupData = (bucket[fieldName] as { buckets?: { key: string; doc_count?: number }[] } | undefined)?.buckets ?? [];

      count += docCount;
      if (groupData.length === 0) {
        // 如果返回数据没有符合条件的分组数据
        // 这里初始化默认数据
        for (const dstKey of sortKeys) {
          const { dataMap } = dataset.get(dstKey);
          dataMap.set(key, [key, null, keyAsString]);
          xLabelMap.set(key, formatTimeStampZone(key, timezone.value, formatStr) as string);
        }
      }

      for (const d of groupData) {
        const fieldValue = d.key;
        // 用于判定是否已经命中
        let isMatched = false;

        for (const dstKey of sortKeys) {
          const { group: newGroup, dataMap } = dataset.get(dstKey);

          let newCount = dataMap.get(key)?.[1] ?? 0;

          if (!isMatched && (dstKey === 'others' || isMatchedGroup(newGroup, fieldValue))) {
            isMatched = true;
            newCount += d.doc_count ?? 0;
          }

          const finalCount = newCount === 0 ? null : newCount;
          dataMap.set(key, [key, finalCount, keyAsString]);
          xLabelMap.set(key, formatTimeStampZone(key, timezone.value, formatStr) as string);
        }
      }
    }

    for (const key of sortKeys) {
      const { dst, dataMap } = dataset.get(key);
      dst.data = Array.from(dataMap.values());
    }

    updateChart(isInit);
    return count;
  };

  const setDefaultData = (aggs?: TrendAggregations | null, isInit?: boolean|undefined) => {
    let optData: Map<number, [number, string | null]> | null = new Map();
    const buckets = aggs?.group_by_histogram?.buckets || [];
    const series: Record<string, any>[] = [];
    let count = 0;

    const { start_time, end_time } = retrieveParams.value;
    const formatStr = getXAxisFormat(start_time, end_time, runningInterval);

    if (!isInit) {
      for (const item of options.series[0]?.data ?? []) {
        optData.set(item[0], [item[1], item[2]]);
      }
    }

    for (const { key, doc_count: docCount, key_as_string: keyAsString } of buckets) {
      xLabelMap.set(key, formatTimeStampZone(key, timezone.value, formatStr) as string);
      optData.set(key, [docCount + (optData.get(key)?.[0] ?? 0), keyAsString]);
      count += docCount;
    }

    const keys = [...optData.keys()];
    keys.sort((a, b) => a - b);
    const currentData = optData;
    const data = keys.map(key => {
      const val = currentData.get(key);
      const count = val ? (val[0] === 0 ? null : val[0]) : null;
      return [key, count, val ? val[1] : null] as [number, number | null, null | string];
    });

    if (isInit) {
      series.push(getSeriesData({ name: '', data: data.length ? data : getDefData(), color: '#A4B3CD' }));
      options.series = series;
    } else {
      options.series[0].data = data;
    }
    options.color = ['#A4B3CD'];
    updateChart(isInit);
    optData.clear();
    optData = null;
    return count;
  };

  const setChartData = (eggs: TrendAggregations | undefined | null, fieldName?: string|number|null, isInit?: boolean|undefined) => {
    if (isInit) {
      xLabelMap.clear();
    }
    if (fieldName) {
      return setGroupData(eggs?.group_by_histogram ?? {}, fieldName, isInit);
    }

    return setDefaultData(eggs, isInit);
  };

  const setWorkerChartData = (result: ChartWorkerResult, fieldName: string | undefined, isInit: boolean) => {
    if (isInit) {
      xLabelMap.clear();
      dataset.clear();
      sortKeys = gradeOptionsGroups.value.map(group => group.id);
      options.series = result.series.map(series => getSeriesData({ ...series, data: [] }));
      if (fieldName) {
        gradeOptionsGroups.value.forEach((group, index) => {
          dataset.set(group.id, { group, dst: options.series[index], dataMap: new Map() });
        });
      }
    }

    Object.entries(result.xLabelMap).forEach(([key, label]) => xLabelMap.set(Number(key), label));
    result.series.forEach((series, index) => {
      const dst = options.series[index];
      const dataMap = fieldName
        ? dataset.get(sortKeys[index]).dataMap
        : new Map(dst.data.map((point: TrendPoint) => [point[0], point]));
      series.data.forEach(([time, count, label]: TrendPoint) => {
        const total = (dataMap.get(time)?.[1] ?? 0) + (count ?? 0);
        dataMap.set(time, [time, total || null, label]);
      });
      dst.data = Array.from(dataMap.values()).sort((a: any, b: any) => a[0] - b[0]);
    });
    options.color = result.series.map(series => series.color);
    updateChart(isInit);
  };

  // 渐进式更新的方法
  const appendChartData = (eggs: TrendAggregations | undefined, fieldName?: string|number) => {
    if (fieldName) {
      return setGroupData(eggs?.group_by_histogram ?? {}, fieldName, false);
    }
    return setDefaultData(eggs, false);
  };

  const clearChartData = () => {
    updateChart();
  };

  // 格式化数字（带单位）
  const abbreviateNumber = (value: number) => {
    let newValue = value;
    let suffix = '';

    if (value >= 1000 && value < 1_000_000) {
      newValue = value / 1000;
      suffix = 'K';
    } else if (value >= 1_000_000 && value < 1_000_000_000) {
      newValue = value / 1_000_000;
      suffix = ' Mil';
    } else if (value >= 1_000_000_000) {
      newValue = value / 1_000_000_000;
      suffix = 'Bil';
    }

    // 使用 Intl.NumberFormat 来格式化数字，避免不必要的小数部分
    const formatter = new Intl.NumberFormat('en-US', {
      maximumFractionDigits: 3, // 最多保留一位小数
      minimumFractionDigits: 0, // 最少保留零位小数
    });

    return `${formatter.format(newValue)}${suffix}`;
  };

  // 格式化数字（三位分隔）
  const getShowTotalNum = (num: number) => formatNumberWithRegex(num);

  const getThemeOptions = () => {
    const element = target.value;
    if (!element) return {};

    const style = getComputedStyle(element);
    const color = (token: string) => style.getPropertyValue(token).trim();
    const axisLabel = { color: color('--bk-text-caption') };
    const axisLine = { lineStyle: { color: color('--td-component-stroke') } };
    return {
      xAxis: [{ axisLabel, axisLine }],
      yAxis: [{ axisLabel, axisLine, splitLine: { lineStyle: { color: color('--td-component-stroke') } } }],
      legend: { textStyle: { color: color('--td-text-color-primary') } },
      tooltip: {
        backgroundColor: color('--td-bg-color-container'),
        borderColor: color('--td-component-stroke'),
        borderWidth: 1,
        textStyle: { color: color('--td-text-color-primary') },
      },
    };
  };

  let themeObserver: MutationObserver | undefined;

  const updateChart = (notMerge = true) => {
    if (!chartInstance) {
      return;
    }

    const { start_time, end_time } = retrieveParams.value;
    const formatStr = getXAxisFormat(start_time, end_time, runningInterval);

    options.xAxis[0].axisLabel.formatter = (v: number) => xLabelMap.get(v) || formatTimeStampZone(v, timezone.value, formatStr);

    options.xAxis[0].minInterval = getIntervalValue(runningInterval);
    options.yAxis[0].axisLabel.formatter = (v: number) => abbreviateNumber(v);
    options.yAxis[0].splitNumber = dynamicHeight.value < 120 ? 2 : 4;

    // 默认趋势的系列名为空；单个具名分组也需要保留图例空间。
    const hasLegend = options.series.some(({ name }: { name?: string }) => name?.trim());
    options.legend.show = hasLegend;
    options.grid.bottom = hasLegend ? chartOption.grid.bottom : 4;

    // 格式化tooltip
    options.tooltip.formatter = (params: { value: [number, number | null]; seriesName: string; color: string }[]) => {
      // 计算结束时间：起始时间 + runningInterval
      const startTimestamp = params[0].value[0]; // 时间戳
      const timeStart = RetrieveHelper.formatTimeZoneValue(startTimestamp, 'date', timezone.value);

      const intervalSeconds = getIntervalValue(runningInterval);
      const endTimestamp = startTimestamp + intervalSeconds * 1000; // 转换为毫秒
      const timeEnd = RetrieveHelper.formatTimeZoneValue(endTimestamp, 'date', timezone.value);

      // 多 series 展示
      const seriesHtml = params
        .map((item) => {
          const value = item.value[1] || 0;
          const seriesName = item.seriesName;
          const color = item.color;
          return `
          <div style="display: flex; align-items: center; margin-top: 4px;">
            <span style="
              display: inline-block;
              width: 10px;
              height: 10px;
              background-color: ${color};
              border-radius: 50%;
            "></span>
            <span style="flex: 1; margin-left: 6px;">${seriesName}</span>
            <span style="font-weight: bold;">${getShowTotalNum(value)}</span>
          </div>
        `;
        })
        .join('');

      return `
        <div style="min-width: 120px;">
          <div>${timeStart} <span style="font-weight:bold;margin:0 4px;">to</span> ${timeEnd}</div>
          ${seriesHtml}
        </div>
      `;
    };

    chartInstance.setOption(merge(options, getThemeOptions()), { notMerge });
    nextTick(() => {
      dispatchAction({
        type: 'takeGlobalCursor',
        key: 'dataZoomSelect',
        dataZoomSelectActive: true,
      });
    });
  };

  const cachedBatch = computed(() => store.storage[BK_LOG_STORAGE.CACHED_BATCH_LIST] || []);
  const canGoBack = computed(() => cachedBatch.value.length > 1);

  const handleDataZoom = debounce(event => {
    const [batch] = event.batch;

    // 初始化时，存入初始时间范围
    if (cachedBatch.value.length === 0 && !batch.dblclick && !batch.isBack) {
      const { start_time: startTime, end_time: endTime } = store.indexItem;
      cachedBatch.value.push({
        startValue: startTime,
        endValue: endTime,
        start: startTime,
        end: endTime,
      });
      store.updateStorage({ [BK_LOG_STORAGE.CACHED_BATCH_LIST]: cachedBatch.value });
    }

    // 每次有效选择都 push
    if (batch.startValue && batch.endValue && !batch.dblclick && !batch.isBack) {
      cachedBatch.value.push({
        startValue: batch.startValue,
        endValue: batch.endValue,
        start: batch.startValue,
        end: batch.endValue,
      });
      store.updateStorage({ [BK_LOG_STORAGE.CACHED_BATCH_LIST]: cachedBatch.value });
    }

    const formatStr = 'YYYY-MM-DD HH:mm:ss';

    if (batch.startValue && batch.endValue) {
      const timeFrom = formatTimeStampZone(batch.startValue, timezone.value, formatStr) as string;
      const timeTo = formatTimeStampZone(batch.endValue, timezone.value, formatStr) as string;

      if (window.__IS_MONITOR_COMPONENT__) {
        handleChartDataZoom?.([timeFrom, timeTo]);
      } else {
        RetrieveHelper.fire(RetrieveEvent.TREND_GRAPH_SEARCH);
        // 更新Store中的时间范围
        store.handleTrendDataZoom({ start_time: timeFrom, end_time: timeTo, format: true }).then(() => {
          store.requestIndexSetQuery();
          // 更新URL
          router.replace({
            query: {
              ...route.query,
              start_time: timeFrom,
              end_time: timeTo,
            },
          });
        });
      }
    }
  });

  // 趋势图回退到上一个时间范围
  const backToPreChart = () => {
    if (cachedBatch.value.length > 1) {
      const prev = cachedBatch.value.at(-2); // 倒数第二个
      chartInstance.dispatchAction({
        type: 'dataZoom',
        batch: [prev],
        dblclick: false,
        isBack: true, // 标记本次是回退,避免点击回退时触发handleDataZoom的push操作
      });
      cachedBatch.value.pop();
      store.updateStorage({ [BK_LOG_STORAGE.CACHED_BATCH_LIST]: cachedBatch.value });
    }
  };

  const handleCanvasResize = debounce(() => {
    chartInstance?.resize();
  });

  // 回到初始趋势图（第一个历史范围）
  const handleDblClick = () => {
    if (cachedBatch.value.length > 0) {
      const first = cachedBatch.value[0];
      chartInstance.dispatchAction({
        type: 'dataZoom',
        dblclick: true, // 标记本次是双击
        isBack: true,
        batch: [first],
      });
      cachedBatch.value.splice(0, cachedBatch.value.length); // 清空缓存时间组
      store.updateStorage({ [BK_LOG_STORAGE.CACHED_BATCH_LIST]: cachedBatch.value });
    }
  };

  let cachedOptions: any = null;
  const cacheChartOptions = () => {
    cachedOptions = cloneDeep(options);
  };

  const restoreChartOptions = () => {
    if (!cachedOptions || !chartInstance) {
      return;
    }
    setTimeout(() => {
      if (!chartInstance) {
        return;
      }
      Object.assign(options, cachedOptions);
      chartInstance.setOption(merge(options, getThemeOptions()), { notMerge: true });
      nextTick(() => {
        dispatchAction({
          type: 'takeGlobalCursor',
          key: 'dataZoomSelect',
          dataZoomSelectActive: true,
        });
      });
    });
  };

  const destroyChart = () => {
    if (target.value) {
      try {
        removeListener(target.value, handleCanvasResize);
      } catch {
        // resize-detector 在节点已解绑时可能抛错，忽略即可
      }
      target.value.removeEventListener('dblclick', handleDblClick);
    }

    if (chartInstance) {
      chartInstance.off('dataZoom', handleDataZoom);
      chartInstance.dispose();
      chartInstance = null;
    }

    options.series = [];
    xLabelMap.clear();
  };

  const initChart = () => {
    if (!target.value || chartInstance) {
      return Boolean(chartInstance);
    }

    chartInstance = initTrendChart(target.value);
    chartInstance.on('dataZoom', handleDataZoom);
    target.value.addEventListener('dblclick', handleDblClick);
    addListener(target.value, handleCanvasResize);
    return true;
  };

  /** 确保图表实例可用：DOM 重挂载后需 nextTick 再 init */
  const ensureChart = async () => {
    if (chartInstance) {
      return true;
    }
    await nextTick();
    return initChart();
  };

  onMounted(() => {
    initChart();
    themeObserver = new MutationObserver(() => {
      if (chartInstance?.getOption()) chartInstance.setOption(getThemeOptions());
    });
    themeObserver.observe(document.documentElement, { attributeFilter: ['theme-mode'] });
    // 初始化 Worker
    initWorker();
  });

  onBeforeUnmount(() => {
    themeObserver?.disconnect();
    destroyChart();

    // 销毁 Worker
    if (chartWorker) {
      chartWorker.terminate();
      chartWorker = null;
    }

    cachedOptions = null;
  });

  return {
    initChartData,
    setChartData,
    setWorkerChartData,
    appendChartData,
    clearChartData,
    destroyChart,
    initChart,
    ensureChart,
    backToPreChart,
    canGoBack,
    cacheChartOptions,
    restoreChartOptions,
    processChartDataWithWorker,
    initWorker,
  };
};
