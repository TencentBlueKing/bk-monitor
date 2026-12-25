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
import type { Item } from '@antv/g6';

interface Clock {
  edges: Map<Shape, { direction: number; offset: number; period: number }>;
  paused: boolean;
  timer?: ReturnType<typeof setInterval>;
}
type Shape = ReturnType<Item['getKeyShape']>;

const clocks = new WeakMap<object, Clock>();

export function clearEdgeIntervals(canvas: object) {
  const clock = clocks.get(canvas);
  if (!clock) return;
  clearInterval(clock.timer);
  clocks.delete(canvas);
}

export function pauseEdgeAnimations(canvas: object) {
  const clock = clocks.get(canvas);
  if (!clock) return;
  clock.paused = true;
  clearInterval(clock.timer);
  clock.timer = undefined;
}

export function resumeEdgeAnimations(canvas: object) {
  const clock = clocks.get(canvas);
  if (!clock) return;
  clock.paused = false;
  start(canvas, clock);
}

export function scheduleEdgeAnimation(shape: Shape, reverse: boolean, short: boolean) {
  const canvas = shape.get('canvas');
  let clock = clocks.get(canvas);
  if (!clock) {
    clock = { edges: new Map(), paused: false };
    clocks.set(canvas, clock);
  }
  clock.edges.set(shape, { direction: reverse ? 1 : -1, offset: 0, period: short ? 60 : 120 });
  start(canvas, clock);
}

function start(canvas: object, clock: Clock) {
  if (clock.paused || clock.timer !== undefined) return;
  clock.timer = setInterval(() => {
    for (const [shape, edge] of clock.edges) {
      if (shape.destroyed) {
        clock.edges.delete(shape);
        continue;
      }
      edge.offset = (edge.offset + 1) % edge.period;
      shape.attr('lineDashOffset', edge.direction * edge.offset);
    }
    if (!clock.edges.size) clearEdgeIntervals(canvas);
  }, 30);
}
