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

interface FieldNames {
  field_name: string;
  field_alias?: string | null;
  query_alias?: string | null;
}

/** 仅用于展示，不能将默认别名写回查询条件或用户配置。 */
export function getFieldDisplayName(field: FieldNames, currentNames?: Record<string, string>) {
  // 常驻筛选保存的是历史快照，展示时优先读取最新的字段元信息。
  if (field && currentNames && Object.hasOwn(currentNames, field.field_name)) {
    return currentNames[field.field_name];
  }
  return field?.query_alias || field?.field_alias || field?.field_name || '';
}

export function getFieldLabel(field: FieldNames, currentNames?: Record<string, string>) {
  const name = getFieldDisplayName(field, currentNames);
  return name === field.field_name ? name : `${name}(${field.field_name})`;
}

// 按完整字段列表判断重名，避免筛选或隐藏列时展示名称变化。
export function buildDisplayFieldAliasMap(fields: FieldNames[]): Record<string, string> {
  const counts = new Map<string, number>();
  for (const field of fields) {
    const alias = field.field_alias;
    // 别名与自身字段名相同时也参与计数，由 getFieldLabel 避免重复拼接。
    if (!alias || field.query_alias) continue;
    counts.set(alias, (counts.get(alias) ?? 0) + 1);
  }

  const names: Record<string, string> = Object.create(null);
  for (const field of fields) {
    const alias = field.field_alias;
    const duplicate = !field.query_alias && alias && (counts.get(alias) ?? 0) > 1;
    names[field.field_name] = duplicate ? getFieldLabel(field) : getFieldDisplayName(field);
  }
  return names;
}

export function matchesField(field: FieldNames, pattern: RegExp) {
  return [field.field_name, field.query_alias, field.field_alias].some(name => {
    pattern.lastIndex = 0;
    return !!name && pattern.test(name);
  });
}

/** 按各名称独立计算命中位置，避免拼接后跨名称误匹配。 */
export function getFieldMatch(field: FieldNames, keyword: string) {
  let matchIndex = Infinity;
  for (const name of [field.field_name, field.query_alias, field.field_alias]) {
    if (!name) continue;
    const text = name.toLowerCase();
    if (text === keyword) return { matchIndex: 0, matchType: 2 };
    const index = text.indexOf(keyword);
    if (index >= 0) matchIndex = Math.min(matchIndex, index);
  }
  return { matchIndex: Number.isFinite(matchIndex) ? matchIndex : -1, matchType: 1 };
}
