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
import dayjs from 'dayjs';

/** 日期时间选择器默认可选最大天数 */
export const DATE_TIME_PICKER_MAX_DAYS = 181;

/** 格式化当前时间为指定格式 */
export function formatCurrentTime(format = 'YYYY-MM-DD HH:mm:ss'): string {
  return dayjs().tz(getTimezone()).format(format);
}

/** 格式化本地时区时间文本为指定格式 */
export function formatDateTimeText(text: string, format = 'YYYY-MM-DD HH:mm Z'): string {
  if (!text) return '';
  return dayjs.tz(text, getTimezone()).format(format);
}

/** 格式化 Unix 秒为指定格式 */
export function formatUnixTime(timestamp: number, format = 'YYYY-MM-DD HH:mm Z'): string {
  return dayjs.tz(timestamp * 1000, getTimezone()).format(format);
}

/** 获取当前时区 */
export function getTimezone(): string {
  const context = window as Window & { timezone?: string };
  return context.timezone || dayjs.tz.guess();
}

/** 判断日期是否超出可选范围（今天起指定天数内） */
export function isDateTimeDisabled(value: Date | number, maxDays = DATE_TIME_PICKER_MAX_DAYS): boolean {
  const today = dayjs().startOf('day');
  const target = dayjs(value);
  return target.isBefore(today) || target.isAfter(today.add(maxDays, 'day'));
}

/** 规范化 DatePicker 返回值为展示字符串 */
export function normalizePickerValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '';
  if (typeof value === 'string') return value;
  if (value instanceof Date) return dayjs(value).format('YYYY-MM-DD HH:mm');
  if (typeof value === 'number') return dayjs(value).format('YYYY-MM-DD HH:mm');
  if (Array.isArray(value)) return normalizePickerValue(value[0]);
  return '';
}

/** 解析本地时区时间文本为 Unix 秒 */
export function parseDateTimeToUnix(text: string): null | number {
  const trimmed = text.trim();
  if (!trimmed) return null;
  const parsed = dayjs.tz(trimmed, getTimezone());
  return parsed.isValid() ? parsed.unix() : null;
}
