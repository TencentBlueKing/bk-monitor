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

// 只读取表单自身的可枚举数据，支持响应式代理。特殊对象应由调用方投影为业务值。
function snapshot(value: unknown, parents = new Set<object>()): unknown {
  if (typeof value === 'function' || typeof value === 'symbol') throw new TypeError('Unsupported form value');
  if (value === null || typeof value !== 'object') return value;
  if (value instanceof Date && Number.isFinite(value.getTime())) return new Date(value.getTime());

  const proto = Object.getPrototypeOf(value);
  if (parents.has(value) || (!Array.isArray(value) && proto !== Object.prototype && proto !== null)) {
    throw new TypeError('Expected acyclic form data');
  }
  if (Object.getOwnPropertySymbols(value).some(key => Object.prototype.propertyIsEnumerable.call(value, key))) {
    throw new TypeError('Expected string keys');
  }
  parents.add(value);
  const result = Array.isArray(value)
    ? value.map(item => snapshot(item, parents))
    : Object.fromEntries(Object.entries(value).map(([key, item]) => [key, snapshot(item, parents)]));
  parents.delete(value);
  if (Array.isArray(value) && Object.keys(value).length !== Object.keys(result).length) {
    throw new TypeError('Unexpected array properties');
  }
  return result;
}

function equal(left: unknown, right: unknown): boolean {
  if (Object.is(left, right)) return true;
  if (!left || !right || typeof left !== 'object' || typeof right !== 'object') return false;
  if (left instanceof Date || right instanceof Date) {
    return left instanceof Date && right instanceof Date && left.getTime() === right.getTime();
  }
  if (Array.isArray(left) !== Array.isArray(right)) return false;
  if (Array.isArray(left) && Array.isArray(right) && left.length !== right.length) return false;
  const keys = Object.keys(left);
  return (
    keys.length === Object.keys(right).length &&
    keys.every(key => Object.prototype.hasOwnProperty.call(right, key) && equal(Reflect.get(left, key), Reflect.get(right, key)))
  );
}

/** 已有独立初始值的表单可直接比较。无法可靠比较时保留原有离开提示。 */
export function hasChangesSince(initial: unknown, current: unknown): boolean {
  try {
    return !equal(snapshot(initial), snapshot(current));
  } catch {
    return true;
  }
}

/** 每个编辑会话独立持有快照。read 包含所有可编辑字段及联动依赖，不包含 UI 状态。 */
export function createChangeDetector<T>(read: () => T) {
  const unset = Symbol('unset');
  let baseline: unknown = unset;

  function reset() {
    baseline = unset;
  }

  function captureBaseline() {
    try {
      baseline = snapshot(read());
    } catch {
      reset();
    }
  }

  function hasChanges() {
    try {
      return baseline === unset || !equal(baseline, snapshot(read()));
    } catch {
      return true;
    }
  }

  return { captureBaseline, hasChanges, reset };
}
