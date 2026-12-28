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
import type { Graph, ICombo, IGroup } from '@antv/g6';

type Label = ReturnType<ICombo['getKeyShape']>;
const PADDING = 10;
const clipped = new WeakMap<object, { original: string; text: string; width: number }>();

export function syncRootLabels(graph: Graph, combos = graph.getCombos()) {
  // 屏幕吸附线只反变换一次，之后按每个根框自己的局部坐标限位。
  const stickyX = graph.getPointByCanvas(5, 0).x;
  for (const combo of combos) {
    const { parentId, x } = combo.getModel();
    if (parentId || !Number.isFinite(x)) continue;
    const group = combo.getContainer() as IGroup & { shapeMap?: Record<string, Label> };
    const label = group.shapeMap?.['text-shape'];
    const rect = combo.getKeyShape();
    if (!label || !rect) continue;
    const left = rect.attr('x') + PADDING;
    const width = Math.max(0, rect.attr('width') - 2 * PADDING);
    fitLabel(label, width);
    const right = left + width - label.getBBox().width;
    const next = Math.max(left, Math.min(stickyX - x, right));
    if (label.attr('x') !== next) label.attr('x', next);
  }
}

/** 根框标题左对齐。只在实际超宽时按 G6 的字体度量截断，框变宽后恢复原文。 */
function fitLabel(label: Label, width: number) {
  const cached = clipped.get(label);
  if (cached && cached.text === label.attr('text')) {
    if (cached.width === width) return;
    label.attr('text', cached.original);
  }
  clipped.delete(label);
  if (label.getBBox().width <= width) return;
  const original = String(label.attr('text'));
  const chars = Array.from(original);
  let low = 0;
  let high = chars.length;
  while (low < high) {
    const mid = Math.ceil((low + high) / 2);
    label.attr('text', `${chars.slice(0, mid).join('')}…`);
    if (label.getBBox().width <= width) low = mid;
    else high = mid - 1;
  }
  label.attr('text', `${chars.slice(0, low).join('')}…`);
  if (label.getBBox().width > width) label.attr('text', '');
  clipped.set(label, { original, text: label.attr('text'), width });
}
