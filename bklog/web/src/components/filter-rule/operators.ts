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

export const clusteringFilterLabels = {
  '=': '=',
  '!=': '!=',
  contains: '包含',
  'not contains': '不包含',
  starts_with: '以指定值开头',
  not_starts_with: '不以指定值开头',
  ends_with: '以指定值结尾',
  not_ends_with: '不以指定值结尾',
  exists: '字段存在',
  not_exists: '字段不存在',
  is_true: '为真',
  is_false: '为假',
  '>': '>',
  '>=': '>=',
  '<': '<',
  '<=': '<=',
  wildcard: '匹配通配符',
  not_wildcard: '不匹配通配符',
};

const noValueOperators = new Set(['exists', 'not_exists', 'is_true', 'is_false']);
const numberOperators = new Set(['>', '>=', '<', '<=']);
const legacyNegativeOperators = new Set(['!=', 'not contains', 'not_starts_with', 'not_ends_with', 'NOT LIKE']);

interface ClusteringFilterRule {
  field_name?: string;
  fields_name?: string;
  logic_operator?: string;
  match_missing?: boolean;
  op: string;
  value?: null | string | number | boolean | (string | number | boolean)[];
}

export const isNoValueFilter = (op: string) => noValueOperators.has(op);
export const isNumberFilter = (op: string) => numberOperators.has(op);
export const isWildcardFilter = (op: string) => op === 'wildcard' || op === 'not_wildcard';
export const supportsMissingValueFilter = (op: string) => legacyNegativeOperators.has(op) || op === 'not_wildcard';

export function defaultMatchMissing(op: string, field: string) {
  return legacyNegativeOperators.has(op) && !!field?.includes('.');
}

export function clusteringFilterValues(op: string, value: ClusteringFilterRule['value']): string[] {
  if (isNoValueFilter(op) || value == null) {
    return [];
  }
  if (Array.isArray(value)) {
    return value.map(String);
  }
  return [String(value)];
}

export function hasValidFilterValue(op: string, values: string[]) {
  if (isNoValueFilter(op)) {
    return true;
  }
  const encoder = new TextEncoder();
  if (!values.length || values.length > 100 || values.some(value => encoder.encode(value).length > 1024)) {
    return false;
  }
  if (isNumberFilter(op)) {
    const match = values[0]?.match(/^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE]([+-]?\d+))?$/);
    return values.length === 1 && match?.[0] === values[0] && Math.abs(Number(match[1] ?? 0)) <= 1024;
  }
  if (isWildcardFilter(op)) {
    return values.every(value => (value.match(/\\+$/)?.[0].length ?? 0) % 2 === 0);
  }
  return true;
}

export function valuesAfterFilterOperatorChange(previous: string, next: string, values: string[]) {
  if (isNoValueFilter(next) || (isNumberFilter(next) && !hasValidFilterValue(next, values))) {
    return [];
  }
  if (isNoValueFilter(previous)) {
    return [];
  }
  return values;
}

export function serializeClusteringFilterRules(rules: ClusteringFilterRule[]) {
  return rules
    .filter(rule => rule.fields_name || rule.field_name)
    .map(rule => ({
      fields_name: rule.fields_name || rule.field_name,
      logic_operator: rule.logic_operator,
      op: rule.op,
      value: clusteringFilterValues(rule.op, rule.value),
      ...(supportsMissingValueFilter(rule.op) && typeof rule.match_missing === 'boolean'
        ? { match_missing: rule.match_missing }
        : {}),
    }));
}
