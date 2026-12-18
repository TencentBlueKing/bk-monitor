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

/**
 * Compute how many leading tags fit in a single line alongside a `+N` badge.
 * Returns `0` when no collapsing is needed (all tags fit or fewer than 2 tags).
 */
export function computeCollapsedVisibleCount(params: {
  tagWidths: number[];
  availableWidth: number;
  gap?: number;
  moreBadgeWidth?: number;
}): number {
  const { tagWidths, availableWidth, gap = 4, moreBadgeWidth = 36 } = params;
  if (tagWidths.length <= 1 || availableWidth <= 0) return 0;

  let totalWidth = 0;
  for (let i = 0; i < tagWidths.length; i += 1) {
    totalWidth += tagWidths[i] + (i > 0 ? gap : 0);
  }
  if (totalWidth <= availableWidth) return 0;

  let usedWidth = 0;
  let visibleCount = 1;
  for (let i = 0; i < tagWidths.length - 1; i += 1) {
    const nextUsed = usedWidth + (i > 0 ? gap : 0) + tagWidths[i];
    if (nextUsed + gap + moreBadgeWidth <= availableWidth) {
      usedWidth = nextUsed;
      visibleCount = i + 1;
    } else {
      break;
    }
  }
  return Math.max(1, Math.min(visibleCount, tagWidths.length - 1));
}
