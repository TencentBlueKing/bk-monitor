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
import { computed, shallowRef } from 'vue';

import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import { formatUnixTime, getTimezone, parseDateTimeToUnix } from '../../utils/time';

/** 预期解决时间选项 */
export type ExpectedResolveTimeMode = '1d' | '1h' | '3h' | '7d' | '12h' | '30m' | 'custom' | 'nextDay';

/** 预期解决时间选项配置 */
export interface ExpectedResolveTimeModeOption {
  label: string;
  minutes?: number;
  value: ExpectedResolveTimeMode;
}

/** 快捷期限时长（分钟） */
const QUICK_DURATION_MINUTES: Partial<Record<ExpectedResolveTimeMode, number>> = {
  '30m': 30,
  '1h': 60,
  '3h': 180,
  '12h': 720,
  '1d': 1440,
  '7d': 10080,
};

/** 默认选项：1 天 */
const DEFAULT_MODE: ExpectedResolveTimeMode = '1d';

/** 次日默认小时 */
const DEFAULT_NEXT_DAY_HOUR = 10;

interface UseExpectedResolveTimeOptions {
  /** 默认选中的期限选项 */
  defaultMode?: ExpectedResolveTimeMode;
  /** 预期解决时间变化回调（Unix 秒，无效时为 null） */
  onChange?: (timestamp: null | number) => void;
}

/**
 * 预期解决时间选择器逻辑
 * - 快捷期限：0.5/1/3/12 小时、1/7 天，默认 1 天
 * - 至次日：次日指定小时（默认 10 点）
 * - 自定义：选择晚于当前时间的日期时间
 * - timestamp 统一输出 Unix 秒，供 create_from_alert 的 expected_resolve_time 使用
 */
export function useExpectedResolveTime(options: UseExpectedResolveTimeOptions = {}) {
  const { t } = useI18n();
  const defaultMode = options.defaultMode || DEFAULT_MODE;

  /** 选项配置 */
  const modeOptions = computed<ExpectedResolveTimeModeOption[]>(() => [
    { value: '30m', label: `0.5${t('小时')}`, minutes: 30 },
    { value: '1h', label: `1${t('小时')}`, minutes: 60 },
    { value: '3h', label: `3${t('小时')}`, minutes: 180 },
    { value: '12h', label: `12${t('小时')}`, minutes: 720 },
    { value: '1d', label: `1${t('天')}`, minutes: 1440 },
    { value: '7d', label: `7${t('天')}`, minutes: 10080 },
    { value: 'nextDay', label: t('至次日') },
    { value: 'custom', label: t('自定义') },
  ]);

  /** 当前选中模式 */
  const mode = shallowRef<ExpectedResolveTimeMode>(defaultMode);
  /** 至次日小时（默认 10 点） */
  const nextDayHour = shallowRef<number | string>(DEFAULT_NEXT_DAY_HOUR);
  /** 自定义时间输入值（已确认） */
  const customDateTime = shallowRef('');
  /** 当前预期解决时间（Unix 秒） */
  const timestamp = shallowRef<null | number>(null);
  /** 校验错误信息 */
  const errorMessage = shallowRef('');

  /** 当前时间 Unix 秒 */
  function getNowUnix() {
    return Math.floor(Date.now() / 1000);
  }

  /** 计算当前模式对应的 Unix 秒 */
  function computeTimestamp(): null | number {
    if (isQuickMode(mode.value)) {
      const minutes = QUICK_DURATION_MINUTES[mode.value];
      return minutes ? getNowUnix() + minutes * 60 : null;
    }

    if (mode.value === 'nextDay') {
      const hour = parseNextDayHour(nextDayHour.value);
      if (hour === null) return null;
      return dayjs
        .tz(Date.now(), getTimezone())
        .add(1, 'day')
        .hour(hour)
        .minute(0)
        .second(0)
        .millisecond(0)
        .unix();
    }

    if (mode.value === 'custom') {
      return parseDateTimeToUnix(customDateTime.value);
    }

    return null;
  }

  /** 更新 timestamp，并在变化或强制时向外通知 */
  function syncTimestamp(forceEmit = false) {
    const next = computeTimestamp();
    const changed = next !== timestamp.value;
    timestamp.value = next;
    if (changed || forceEmit) {
      options.onChange?.(next);
    }
  }

  /** 清空校验错误 */
  function clearError() {
    errorMessage.value = '';
  }

  /** 切换期限选项（自定义选项由日历确认后再切换） */
  function handleSelectMode(nextMode: ExpectedResolveTimeMode) {
    if (nextMode === 'custom') return;
    mode.value = nextMode;
    clearError();
    syncTimestamp(true);
  }

  /** 确认自定义时间后才切换到自定义并更新预期解决时间 */
  function handleCustomDateTimeConfirm(value: string) {
    const text = value.trim();
    if (!text || parseDateTimeToUnix(text) === null) return false;
    customDateTime.value = text;
    mode.value = 'custom';
    clearError();
    syncTimestamp(true);
    return true;
  }

  /** 更新至次日小时 */
  function handleNextDayHourChange(value: unknown) {
    nextDayHour.value =
      value === null || value === undefined || value === '' ? '' : typeof value === 'number' ? value : String(value);
    clearError();
    syncTimestamp();
  }

  /** 校验当前选择，并同步最新结果 */
  function validate(): boolean {
    if (isQuickMode(mode.value)) {
      syncTimestamp(true);
      if (timestamp.value === null || timestamp.value <= getNowUnix()) {
        timestamp.value = null;
        options.onChange?.(null);
        errorMessage.value = t('预期解决时间需晚于当前时间');
        return false;
      }
      clearError();
      return true;
    }

    if (mode.value === 'nextDay') {
      const hour = parseNextDayHour(nextDayHour.value);
      if (hour === null) {
        syncTimestamp();
        errorMessage.value = t('请输入正确预期解决时间');
        return false;
      }
      syncTimestamp();
      clearError();
      return timestamp.value !== null;
    }

    if (!customDateTime.value.trim()) {
      syncTimestamp();
      errorMessage.value = t('请输入正确预期解决时间');
      return false;
    }

    const customTimestamp = computeTimestamp();
    if (customTimestamp === null) {
      syncTimestamp();
      errorMessage.value = t('请输入正确预期解决时间');
      return false;
    }

    if (customTimestamp <= getNowUnix()) {
      timestamp.value = null;
      options.onChange?.(null);
      errorMessage.value = t('预期解决时间需晚于当前时间');
      return false;
    }

    syncTimestamp();
    clearError();
    return true;
  }

  /** 重置为默认状态（1 天） */
  function reset() {
    mode.value = defaultMode;
    nextDayHour.value = DEFAULT_NEXT_DAY_HOUR;
    customDateTime.value = '';
    clearError();
    syncTimestamp(true);
  }

  /** 格式化后的预期解决时间 */
  const formattedTimestamp = computed(() => {
    if (!timestamp.value) return '--';
    return formatUnixTime(timestamp.value);
  });

  /** 提示文案 */
  const hintText = computed(() => t('预期解决时间：{time}；到期前 15 分钟提醒。', { time: formattedTimestamp.value }));

  // 初始化默认时间（组件挂载后由组件触发向外 emit）
  timestamp.value = computeTimestamp();

  return {
    mode,
    modeOptions,
    nextDayHour,
    customDateTime,
    timestamp,
    errorMessage,
    formattedTimestamp,
    hintText,
    handleSelectMode,
    handleNextDayHourChange,
    handleCustomDateTimeConfirm,
    validate,
    reset,
    syncTimestamp,
  };
}

/** 判断是否快捷期限选项 */
function isQuickMode(mode: ExpectedResolveTimeMode): boolean {
  return typeof QUICK_DURATION_MINUTES[mode] === 'number';
}

/** 解析次日小时 */
function parseNextDayHour(value: number | string): null | number {
  if (value === '' || value === null || value === undefined) return null;
  const hour = Number(value);
  if (!Number.isInteger(hour) || hour < 0 || hour > 23) return null;
  return hour;
}
