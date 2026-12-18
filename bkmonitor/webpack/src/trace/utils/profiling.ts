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
// 颜色顺序决定历史图表中每个函数的颜色，表格和两种火焰图需要保持一致。
const spanColors = [
  '#aea2e0',
  '#f9ba8f',
  '#eba8e6',
  '#59c0a3',
  '#82b5d8',
  '#4e92f9',
  '#fee174',
  '#ea6460',
  '#699DF4',
  '#d74747',
  '#59c0a3',
];

export function getSpanColorByName(name: string) {
  let hash = 0;
  for (let i = 0; i < name.length; i++) {
    hash = ((hash << 5) - hash + name.charCodeAt(i)) | 0;
  }
  return spanColors[Math.abs(hash) % spanColors.length];
}

/** diff 的新增和移除没有可比较的百分比，分别固定在正常数值两端。 */
export function sortTableGraph<T extends { mark?: string; name: string }>(
  rows: T[],
  key: string,
  direction: string
): T[] {
  if (!key || !['asc', 'desc'].includes(direction)) return rows;
  const sign = direction === 'asc' ? 1 : -1;
  const rank = (row: T) => (row.mark === 'added' ? -1 : row.mark === 'removed' ? 1 : 0);
  return rows.sort((a, b) => {
    if (key === 'name') return sign * a.name.toLowerCase().localeCompare(b.name.toLowerCase());
    if (key === 'diff' && rank(a) !== rank(b)) return sign * (rank(a) - rank(b));
    return sign * (a[key] - b[key]);
  });
}
