import { EXIT_ANGLE } from './topo-curves';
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
import {
  type ComboBox,
  type NodePose,
  type Point,
  comboOuterRect,
  containsRect,
  expandRect,
  NODE_GAP,
  nodeBoundsFromPose,
  rectsOverlap,
  segmentDistanceSquared,
} from './topo-geometry';
import {
  type EdgeRoute,
  type RouteInput,
  collectObstacles,
  countCrossings,
  crossingsWith,
  crowding,
  directPoints,
  polylineLength,
  routeCost,
  routeHitsObstacles,
  visibleRoute,
} from './topo-routing';

/** 局部峰值不能被大量稀疏节点平均掉。长度、转向和容器高度仅用于比较几何代价。 */
export function layoutScore(
  routes: Map<string, EdgeRoute>,
  combos: Map<string, ComboBox>,
  pressure: Map<string, number>
) {
  const paths: Point[][] = [];
  let cost = 0;
  for (const { points, path } of routes.values()) {
    const turns = path ? path.filter(cmd => cmd[0] === 'Q' || cmd[0] === 'C').length * 0.35 : points.length - 2;
    cost += 3 * crowding(points, paths) + 90 * turns + polylineLength(points) + 2 * crossingsWith(points, paths, true);
    paths.push(points);
  }
  for (const combo of combos.values()) {
    if (!combo.parentId) cost += combo.height * 0.15;
  }
  const values = [...pressure.values()];
  const density = 3 * Math.max(0, ...values) + values.reduce((sum, p) => sum + p * p, 0);
  return 1800 * density + 280 * countCrossings(paths) + cost;
}

/** 所有分量归一化到 [0,1]。以节点为中心测量，低度数节点也可能处于繁忙通道内。 */
export function nodePressure(poses: Map<string, NodePose>, edges: RouteInput[], routes: Map<string, EdgeRoute>) {
  const pressure = new Map<string, number>();
  const paths = [...routes.values()].map(r => r.points);
  const load = new Map<Point[], { crossings: number; overlap: number }>();
  for (const path of paths) {
    const rest = paths.filter(p => p !== path);
    load.set(path, { crossings: crossingsWith(path, rest, true) / 120, overlap: crowding(path, rest) });
  }
  const unit = (n: number) => Math.min(1, n);
  for (const pose of poses.values()) {
    const angles: number[] = [];
    const range = Math.max(96, (pose.box.protection ?? 0) + 32);
    let occupied = 0;
    const area = expandRect(pose.bounds, range);
    for (const other of poses.values()) {
      if (pose === other) continue;
      const b = other.bounds;
      const w = Math.min(b.right, area.right) - Math.max(b.left, area.left);
      const h = Math.min(b.bottom, area.bottom) - Math.max(b.top, area.top);
      if (w > 0 && h > 0) occupied += w * h;
    }
    const freeArea = (area.right - area.left) * (area.bottom - area.top) - pose.box.width * pose.box.height;
    let nearby = 0;
    let crossings = 0;
    let overlap = 0;
    for (const edge of edges) {
      const route = routes.get(edge.id);
      if (!route) continue;
      if (edge.source === pose.id || edge.target === pose.id) {
        const exit = edge.source === pose.id ? route.points[0] : route.points.at(-1)!;
        angles.push(Math.atan2(exit.y - pose.y, exit.x - pose.x));
        const cost = load.get(route.points)!;
        crossings += cost.crossings;
        overlap += cost.overlap;
      } else {
        let min = range ** 2;
        for (let i = 1; i < route.points.length; i++) {
          min = Math.min(min, segmentDistanceSquared(route.points[i - 1], route.points[i], pose));
        }
        nearby += 1 - Math.sqrt(min) / range;
      }
    }
    angles.sort((a, b) => a - b);
    let tight = 0;
    for (let i = 0; i < angles.length; i++) {
      const gap = (angles[i + 1] ?? angles[0] + 2 * Math.PI) - angles[i];
      tight += Math.max(0, 1 - gap / EXIT_ANGLE);
    }
    const value =
      0.12 * unit(angles.length / 8) +
      0.15 * unit(occupied / freeArea / 0.45) +
      0.3 * unit(nearby / 2) +
      0.15 * unit(crossings / 4) +
      0.13 * unit(overlap / 240) +
      0.15 * unit(tight / 2);
    pressure.set(pose.id, value);
  }
  return pressure;
}

/** 仅调整真实交叉的端点。单纯的出口拥挤交给圆周分配，避免打散整排共享邻居。 */
export function refineBranches(
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  edges: RouteInput[],
  routes: Map<string, EdgeRoute>,
  packed: Set<string>
) {
  const neighbors = new Map<string, Set<string>>();
  const trial = new Map<string, NodePose>();
  const hot = new Set<string>();
  for (const [id, pose] of poses) {
    neighbors.set(id, new Set());
    trial.set(id, { ...pose });
  }
  for (const { id, source, target } of edges) {
    const route = routes.get(id);
    if (!route) continue;
    neighbors.get(source)!.add(target);
    neighbors.get(target)!.add(source);
    const rest = [...routes.values()].filter(r => r !== route).map(r => r.points);
    if (!crossingsWith(route.points, rest)) continue;
    hot.add(source);
    hot.add(target);
  }
  if (!hot.size) return;
  refinePositions(trial, combos, neighbors, packed, hot);
  for (const [id, p] of trial) {
    const original = poses.get(id)!;
    if (original.x !== p.x || original.y !== p.y) return trial;
  }
}

/** 只在首次布局做局部搜索，拖拽和回放不移动用户未操作的节点。 */
export function refinePositions(
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  neighbors: Map<string, Set<string>>,
  packed: Set<string>,
  hot?: Set<string>
) {
  if (poses.size > 64 || [...poses.values()].every(p => packed.has(p.parentId))) return;
  const links: [NodePose, NodePose][] = [];
  const visited = new Set<string>();
  for (const pose of poses.values()) {
    visited.add(pose.id);
    for (const id of neighbors.get(pose.id)!) {
      if (!visited.has(id)) links.push([pose, poses.get(id)!]);
    }
  }
  if (links.length < 2 || links.length > 80) return;

  const move = (node: NodePose, p: Point) => {
    node.x = p.x;
    node.y = p.y;
    node.bounds = nodeBoundsFromPose(p.x, p.y, node.box);
  };
  const obstaclesFor = (a: NodePose, b: NodePose) => collectObstacles(poses, combos, new Set([a.id, b.id]));
  const routes: EdgeRoute[] = [];
  for (const [a, b] of links) {
    const route = visibleRoute(
      a,
      b,
      obstaclesFor(a, b),
      routes.map(r => r.points),
      0
    );
    if (!route) return;
    routes.push(route);
  }

  // 换位或移动后只重算关联边和被新位置挡住的边。与固定边的交叉只计一次。
  const evaluate = (moving: Set<NodePose>, trial: boolean) => {
    const fixed: Point[][] = [];
    const changed: number[] = [];
    const movedBoxes = collectObstacles(new Map([...moving].map(n => [n.id, n])), new Map(), new Set());
    for (const [i, [a, b]] of links.entries()) {
      if (moving.has(a) || moving.has(b) || routeHitsObstacles(routes[i].points, movedBoxes, a, b)) changed.push(i);
      else fixed.push(routes[i].points);
    }
    let gain = 0;
    const before = [...fixed];
    const replacements = new Map<number, EdgeRoute>();
    for (const i of changed) {
      const [a, b] = links[i];
      const barriers = obstaclesFor(a, b);
      const next = trial
        ? visibleRoute(a, b, barriers, fixed, 0)
        : { ...routes[i], path: undefined, points: directPoints(a, b) };
      if (!next) return { gain: -Infinity, replacements };
      gain += routeCost(routes[i], before) - routeCost(next, fixed, barriers);
      gain += 240 * (crossingsWith(routes[i].points, before) - crossingsWith(next.points, fixed));
      if (!trial && routeHitsObstacles(next.points, barriers, a, b)) gain -= 110;
      if (a.parentId === b.parentId && (neighbors.get(a.id)!.size === 1 || neighbors.get(b.id)!.size === 1)) {
        if (a.y !== b.y) gain -= 24;
      }
      replacements.set(i, next);
      fixed.push(next.points);
      before.push(routes[i].points);
    }
    return { gain, replacements };
  };

  const ordered = [...poses.values()].sort((a, b) => neighbors.get(b.id)!.size - neighbors.get(a.id)!.size);
  for (let pass = 0; pass < (hot ? 1 : 2); pass++) {
    let improved = false;
    for (const node of ordered) {
      if (packed.has(node.parentId) || (hot && !hot.has(node.id))) continue;
      const adjacent = [...neighbors.get(node.id)!].map(id => poses.get(id)!);
      if (!adjacent.length || (adjacent.length === 1 && adjacent[0].parentId === node.parentId)) continue;
      const { inner } = combos.get(node.parentId)!;
      const siblings = ordered.filter(p => p !== node && p.parentId === node.parentId);
      const groups = [...combos.values()].filter(c => c.parentId === node.parentId).map(comboOuterRect);
      const fits = (p: NodePose) => {
        if (!containsRect(inner, p.bounds, 0)) return false;
        const padded = expandRect(p.bounds, NODE_GAP - 1e-6);
        return (
          !groups.some(r => rectsOverlap(padded, r)) && !siblings.some(s => s !== p && rectsOverlap(padded, s.bounds))
        );
      };
      const start = { x: node.x, y: node.y };
      const minY = inner.top + node.box.T;
      const maxY = inner.bottom - node.box.B;
      const xs = adjacent.map(p => p.x).sort((a, b) => a - b);
      const median = (xs[Math.floor(xs.length / 2)] + xs[Math.ceil(xs.length / 2) - 1]) / 2;
      const choices: Array<Point & { swap?: NodePose }> = [];
      for (const x of new Set([start.x, median, start.x - 60, start.x + 60, (median + start.x) / 2])) {
        const ys = hot ? [start.y, start.y - 32, start.y + 32] : [start.y, minY, maxY, (minY + maxY) / 2];
        for (const y of new Set(ys)) choices.push({ x, y });
      }
      for (const s of siblings) {
        if (hot && (!hot.has(s.id) || s.y !== node.y)) continue;
        if (Math.abs(s.x - start.x) < 310) choices.push({ x: s.x, y: s.y, swap: s });
      }
      // 粗排可能低估绕障成本，保留两个候选，实际寻路无改善时回滚。
      const attempt = (choice: (typeof choices)[number], trial: boolean) => {
        const { swap } = choice;
        move(node, choice);
        if (swap) move(swap, start);
        const result =
          fits(node) && (!swap || fits(swap)) ? evaluate(new Set(swap ? [node, swap] : [node]), trial) : undefined;
        if (trial && result && result.gain > 2) {
          for (const [i, route] of result.replacements) routes[i] = route;
          improved = true;
          return result.gain;
        }
        move(node, start);
        if (swap) move(swap, choice);
        return result?.gain ?? -Infinity;
      };
      const shortlist = choices
        .filter(p => p.x !== start.x || p.y !== start.y)
        .map(choice => ({ choice, gain: attempt(choice, false) }))
        .filter(item => item.gain > 2)
        .sort((a, b) => b.gain - a.gain)
        .slice(0, 2);
      for (const { choice } of shortlist) {
        if (attempt(choice, true) > 2) break;
      }
    }
    if (!improved) break;
  }
}
