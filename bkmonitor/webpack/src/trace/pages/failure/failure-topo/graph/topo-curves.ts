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
import type { Point } from './topo-geometry';

export type RoutePath = Array<(number | string)[]>;

/** 二阶导数上界 M 下，等分弦与曲线的误差不超过 M/(8n²)，控制在 0.5px 内。 */
export function pathToPoints(path: RoutePath): Point[] {
  const points: Point[] = [];
  const second = (a: Point, b: Point, c: Point) => Math.hypot(a.x - 2 * b.x + c.x, a.y - 2 * b.y + c.y);
  for (const [op, ...args] of path) {
    const point = (i: number) => ({ x: Number(args[i]), y: Number(args[i + 1]) });
    const end = point(args.length - 2);
    if (op === 'Q' || op === 'C') {
      const start = points.at(-1)!;
      const p = point(0);
      const q = op === 'C' ? point(2) : null;
      const bound = q ? 6 * Math.max(second(start, p, q), second(p, q, end)) : 2 * second(start, p, end);
      const steps = Math.max(4, Math.ceil(Math.sqrt(bound / 4)));
      for (let k = 1; k < steps; k++) {
        const t = k / steps;
        const a = mix(start, p, t);
        const b = mix(p, q ?? end, t);
        points.push(q ? mix(mix(a, b, t), mix(b, mix(q, end, t), t), t) : mix(a, b, t));
      }
    }
    points.push(end);
  }
  return points;
}

export function pointsToPath(points: Point[]): RoutePath {
  return points.map(({ x, y }, i) => [i ? 'L' : 'M', x, y]);
}

function mix(a: Point, b: Point, t: number): Point {
  return { x: a.x + (b.x - a.x) * t, y: a.y + (b.y - a.y) * t };
}

export const EXIT_ANGLE = (16 * Math.PI) / 180;

/** Q 和对称 C 的起始斜率都是 4h/L，按期望出线角度反求弧高。 */
export function arcOffsets(length: number) {
  const rise = (length * Math.tan(EXIT_ANGLE)) / 4;
  return [Math.min(36, rise), Math.min(64, Math.max(32, rise * 2)), Math.min(96, Math.max(52, rise * 3))];
}

/** 按首尾切线裁到图标圆周。offset 是相对两圆心连线中点的法向偏移。 */
export function arcPath(
  a: Point,
  b: Point,
  offset: number,
  cubic: boolean,
  clip: (points: Point[]) => Point[]
): RoutePath {
  const length = Math.hypot(b.x - a.x, b.y - a.y);
  const scale = (offset * (cubic ? 4 / 3 : 2)) / length;
  const control = (t: number) => ({
    x: a.x + (b.x - a.x) * t - (b.y - a.y) * scale,
    y: a.y + (b.y - a.y) * t + (b.x - a.x) * scale,
  });
  const controls = cubic ? [control(1 / 3), control(2 / 3)] : [control(0.5)];
  const clipped = clip([a, ...controls, b]);
  const end = clipped.at(-1)!;
  return [
    ['M', clipped[0].x, clipped[0].y],
    [cubic ? 'C' : 'Q', ...controls.flatMap(p => [p.x, p.y]), end.x, end.y],
  ];
}

export function roundedPath(points: Point[], radius: number): RoutePath {
  const path: RoutePath = [['M', points[0].x, points[0].y]];
  for (let i = 1; i < points.length - 1; i++) {
    const corner = points[i];
    const inset = (p: Point) => mix(corner, p, Math.min(0.4, radius / Math.hypot(p.x - corner.x, p.y - corner.y)));
    const a = inset(points[i - 1]);
    const b = inset(points[i + 1]);
    path.push(['L', a.x, a.y], ['Q', corner.x, corner.y, b.x, b.y]);
  }
  const end = points.at(-1)!;
  path.push(['L', end.x, end.y]);
  return path;
}
