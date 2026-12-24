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

// 仅登记运行时注入的布尔开关。未下发时沿用各自的产品默认值。
const defaults = {
  IS_EXTERNAL: false,
  ENABLE_CHECK_COLLECTOR: false,
  ESB_DISABLED: false,
  SHOW_PERSONAL_SETTINGS: true,
  BKLOG_RUM_ENABLED: false,
};

type RuntimeFlag = keyof typeof defaults;

export const isRuntimeFlag = (key: string): key is RuntimeFlag =>
  Object.prototype.hasOwnProperty.call(defaults, key);

/** Dev 接口可能下发字符串，HTML 模板和嵌入宿主也可直接传布尔值。 */
export function parseRuntimeBoolean(value: unknown, fallback = false): boolean {
  if (typeof value === 'boolean') return value;
  if (typeof value === 'string') {
    const normalized = value.trim().toLowerCase();
    if (normalized === 'true') return true;
    if (normalized === 'false') return false;
  }
  return fallback;
}

/** 按需读取，避免在异步注入之前缓存模块级快照。 */
export function readRuntimeFlag(key: RuntimeFlag, source: Partial<Record<RuntimeFlag, unknown>> = window): boolean {
  const value = source[key];
  if (value === undefined) return defaults[key];
  // 外部身份标记异常时保守限制入口；未注入、空值仍沿用内部版的默认行为。
  return parseRuntimeBoolean(value, key === 'IS_EXTERNAL' && value !== null && value !== '');
}
