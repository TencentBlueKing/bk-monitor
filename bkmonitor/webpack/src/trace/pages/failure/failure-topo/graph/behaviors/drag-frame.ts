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
import { pauseEdgeAnimations, resumeEdgeAnimations } from '../edge-animation';

import type { Graph } from '@antv/g6';

export const activeNodeDrags = new WeakMap<Graph, () => void>();

/** 节点保留最新绝对坐标，画布累加相对位移；两者共用帧合并和松手补帧逻辑。 */
export function createDragFrame(graph: Graph, preview: () => void) {
  const canvas = graph.get('canvas');
  let frame: number | undefined;
  let requestedAt = 0;
  const flush = () => {
    frame = undefined;
    if (!graph.destroyed) preview();
  };
  const flushPending = () => {
    if (frame === undefined) return;
    cancelAnimationFrame(frame);
    flush();
  };
  pauseEdgeAnimations(canvas);
  return {
    request() {
      const now = performance.now();
      if (frame === undefined) {
        requestedAt = now;
        frame = requestAnimationFrame(flush);
      } else if (now - requestedAt >= 32) {
        // 嵌入式浏览器节流动画帧时，持续移动仍能补一次预览。
        flushPending();
      }
    },
    finish() {
      try {
        flushPending();
      } finally {
        resumeEdgeAnimations(canvas);
      }
    },
  };
}
