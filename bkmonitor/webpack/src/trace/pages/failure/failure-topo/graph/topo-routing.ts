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
/**
 * @file 故障拓扑直线、贝塞尔曲线和可见图避障
 */

import {
  type RoutePath,
  arcOffsets,
  arcPath,
  EXIT_ANGLE,
  pathToPoints,
  pointsToPath,
  roundedPath,
} from './topo-curves';
import {
  type ComboBox,
  type NodePose,
  type Point,
  type Rect,
  type Side,
  expandRect,
  ROUTE_CLEARANCE,
  segmentDistanceSquared,
} from './topo-geometry';

export type EdgeRoute = {
  /** G6 原始曲线。points 始终是同一路径的几何采样，供碰撞和交叉复查。 */
  path?: RoutePath;
  points: Point[];
  sourceSide: Side;
  targetSide: Side;
};

type Obstacle = Rect & { circle?: Point & { protection?: number; radius: number }; soft?: boolean };

const TURN_COST = 36;
const TEXT_COST = 6;
const LINE_GAP = 14;

// 预留描边、高亮及曲线离散误差（pathToPoints 的最大弦偏差为 0.5）。
export const ROUTE_INSET = 6;
export type RouteInput = { directed?: boolean; id: string; route?: EdgeRoute; source: string; target: string };

type Corridor = { left: number; right: number };

export function collectObstacles(
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  endpointIds: Set<string>,
  phase: 'placement' | 'routing' = 'routing'
): Obstacle[] {
  const obstacles: Obstacle[] = [];
  for (const pose of poses.values()) {
    const endpoint = endpointIds.has(pose.id);
    if (!endpoint) {
      // 外接框只用于快速排除；角标、聚合数和根因标签在边上方绘制。
      const r = (pose.box.showRoot ? 28 : 22) + ROUTE_CLEARANCE;
      obstacles.push({
        left: pose.x - r,
        right: pose.x + r,
        top: pose.y - r,
        bottom: pose.y + r,
        circle: { x: pose.x, y: pose.y, radius: r, protection: pose.box.protection },
      });
    }
    if (endpoint && phase === 'routing') continue;
    for (const rect of pose.box.labels) {
      const box = expandRect(
        {
          left: pose.x + rect.left,
          right: pose.x + rect.right,
          top: pose.y + rect.top,
          bottom: pose.y + rect.bottom,
        },
        3
      );
      obstacles.push({ ...box, soft: true });
    }
  }
  for (const combo of combos.values()) {
    obstacles.push(
      expandRect(
        {
          bottom: combo.title.bottom,
          left: combo.title.left,
          right: Math.min(combo.title.right, combo.title.left + 96),
          top: combo.title.top,
        },
        2
      )
    );
  }
  return obstacles;
}

export function countCrossings(routes: Point[][]): number {
  return routes.reduce((sum, points, index) => sum + crossingsWith(points, routes.slice(index + 1)), 0);
}

/** 以两线夹角的正弦平方分档，反向边与同向边等价。接近垂直的交叉不值得大幅绕行。 */
export function crossingCost(a: Point, b: Point, c: Point, d: Point) {
  if (!segmentsCross(a, b, c, d)) return 0;
  const ux = b.x - a.x;
  const uy = b.y - a.y;
  const vx = d.x - c.x;
  const vy = d.y - c.y;
  const sin2 = (ux * vy - uy * vx) ** 2 / ((ux * ux + uy * uy) * (vx * vx + vy * vy));
  if (sin2 >= 0.75) return 6;
  if (sin2 >= 0.25) return 36;
  if (sin2 >= 0.067) return 120;
  return 280;
}

export function crossingsWith(points: Point[], others: Point[][], weighted = false) {
  let count = 0;
  for (const other of others) {
    for (let a = 1; a < points.length; a++) {
      for (let b = 1; b < other.length; b++) {
        const cost = crossingCost(points[a - 1], points[a], other[b - 1], other[b]);
        count += weighted ? cost : Number(cost > 0);
      }
    }
  }
  return count;
}

/** 同向/反向长距离贴线和同一图标上的拥挤出口都要计价，不能只统计严格相交。 */
export function crowding(points: Point[], others: Point[][], endpoints?: [NodePose, NodePose]) {
  let penalty = 0;
  for (const other of others) {
    for (let k = 0; k < 2; k++) {
      const p = k ? points.at(-1)! : points[0];
      const gap = Math.min(distance(p, other[0]), distance(p, other.at(-1)!));
      // 共享端点时，圆周两出口的弦长与夹角一一对应。
      const min = 2 * (endpoints?.[k].box.showRoot ? 28 : 22) * Math.sin(EXIT_ANGLE / 2);
      if (gap < min) penalty += 180 * (1 - gap / min);
    }
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1];
      const b = points[i];
      const len = distance(a, b);
      if (!len) continue;
      const ux = (b.x - a.x) / len;
      const uy = (b.y - a.y) / len;
      for (let j = 1; j < other.length; j++) {
        const c = other[j - 1];
        const d = other[j];
        if (Math.abs((d.x - c.x) * uy - (d.y - c.y) * ux) > distance(c, d) * 0.14) continue;
        const gap = Math.abs(cross(a, b, c) + cross(a, b, d)) / (2 * len);
        if (gap >= LINE_GAP) continue;
        const u = (c.x - a.x) * ux + (c.y - a.y) * uy;
        const v = (d.x - a.x) * ux + (d.y - a.y) * uy;
        const overlap = Math.min(len, Math.max(u, v)) - Math.max(0, Math.min(u, v));
        if (overlap > 0) penalty += 3 * overlap * (1 - gap / LINE_GAP);
      }
    }
  }
  return penalty;
}

export function directPoints(source: NodePose, target: NodePose): Point[] {
  if (source.x === target.x && source.y === target.y) {
    return [
      { x: source.x + (source.box.showRoot ? 28 : 22), y: source.y },
      { x: target.x - (target.box.showRoot ? 28 : 22), y: target.y },
    ];
  }
  return [onCircle(source, target), onCircle(target, source)];
}

export function directRoute(source: NodePose, target: NodePose): EdgeRoute {
  const points = directPoints(source, target);
  return { points, sourceSide: inferSide(source, points[0]), targetSide: inferSide(target, points[1]) };
}

export function inferSide(from: Point, to: Point): Side {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  if (Math.abs(dx) > Math.abs(dy)) return dx >= 0 ? 'right' : 'left';
  return dy >= 0 ? 'bottom' : 'top';
}

export function polylineLength(points: Point[]): number {
  let length = 0;
  for (let i = 1; i < points.length; i++) {
    length += Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y);
  }
  return length;
}

export function rerouteMovedEdges(
  edges: RouteInput[],
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  movedIds: Set<string>
): Map<string, EdgeRoute> {
  const corridor = rootCorridor(combos);
  const routes = new Map<string, EdgeRoute>();
  const bundles = new Map<string, RouteInput[]>();
  for (const edge of edges) {
    if (edge.source === edge.target) continue;
    const key = JSON.stringify([edge.source, edge.target].sort());
    if (!bundles.has(key)) bundles.set(key, []);
    bundles.get(key)!.push(edge);
  }
  const others: Point[][] = [];
  // 已验证的旧线路只可能被移动后的主体或标题新挡住。拖动子框时还需检查其嵌套标题。
  const movedObstacles = movedIds.size
    ? collectObstacles(
        new Map([...poses].filter(([id]) => movedIds.has(id))),
        [...movedIds].some(id => combos.has(id)) ? combos : new Map(),
        new Set()
      ).filter(rect => !rect.soft)
    : null;
  for (const bundle of bundles.values()) {
    const first = bundle[0];
    let obstacles = movedObstacles ? undefined : collectObstacles(poses, combos, new Set([first.source, first.target]));
    for (const [index, edge] of bundle.entries()) {
      const source = poses.get(edge.source);
      const target = poses.get(edge.target);
      if (!source || !target) throw new Error('INVALID_TOPOLOGY_HISTORY');
      let route = edge.route;
      if (
        !route ||
        outside(route.points, corridor) ||
        movedIds.has(edge.source) ||
        movedIds.has(edge.target) ||
        routeHitsObstacles(route.points, movedObstacles ?? obstacles!, source, target)
      ) {
        obstacles ??= collectObstacles(poses, combos, new Set([first.source, first.target]));
        const offset = (index - (bundle.length - 1) / 2) * (edge.source === first.source ? 16 : -16);
        const touching = distance(source, target) <= (source.box.showRoot ? 28 : 22) + (target.box.showRoot ? 28 : 22);
        route = movedIds.size && touching ? null : visibleRoute(source, target, obstacles, others, offset, corridor);
        // 手动落点允许重叠，避障无解时只降级这一条边，不撤销整次拖动。
        if (!route && movedIds.size) route = directRoute(source, target);
        if (!route) throw new Error('TOPO_ROUTE_FAILED');
      }
      routes.set(edge.id, route);
      // 限制密集图上每次扩展候选点的交叉计分成本，硬避障不受此上限影响。
      if (others.length === 32) others.shift();
      others.push(route.points);
    }
  }
  // 首次布线时，前面的边看不到后面的边。小图只复查有交叉的路径，不改动平行束和拖拽预览。
  if (!movedIds.size && routes.size <= 48) {
    for (const bundle of bundles.values()) {
      if (bundle.length !== 1) continue;
      const { id, source, target } = bundle[0];
      const current = routes.get(id)!;
      const rest = [...routes.values()].filter(route => route !== current).map(route => route.points);
      if (crossingsWith(current.points, rest, true) < TURN_COST && crowding(current.points, rest) < 10) continue;
      const obstacles = collectObstacles(poses, combos, new Set([source, target]));
      const trial = visibleRoute(poses.get(source)!, poses.get(target)!, obstacles, rest, 0, corridor);
      if (trial && routeCost(trial, rest, obstacles) < routeCost(current, rest, obstacles)) {
        routes.set(id, trial);
      }
    }
  }
  return routes;
}

export function routeCost(
  route: EdgeRoute,
  others: Point[][],
  obstacles: Obstacle[] = [],
  endpoints?: [NodePose, NodePose]
): number {
  const { points, path } = route;
  const turns = path ? path.filter(cmd => cmd[0] === 'Q' || cmd[0] === 'C').length * 0.4 : points.length - 2;
  let cost = polylineLength(points) + TURN_COST * turns + crossingsWith(points, others, true);
  for (const rect of obstacles) {
    if (rect.soft && points.some((p, i) => i && segmentHitsRect(points[i - 1], p, rect))) cost += TEXT_COST;
    const circle = rect.circle;
    if (!circle?.protection) continue;
    // 同一条边只按最接近中心的一段计费，避免曲线因采样密度而额外受罚。
    const range = circle.radius + circle.protection;
    let min = range ** 2;
    for (let i = 1; i < points.length; i++) {
      min = Math.min(min, segmentDistanceSquared(points[i - 1], points[i], circle));
    }
    cost += 120 * ((range - Math.sqrt(min)) / circle.protection) ** 2;
  }
  return cost + crowding(points, others, endpoints);
}

export function routeHitsObstacles(
  points: Point[],
  obstacles: Obstacle[],
  source: NodePose,
  target: NodePose
): boolean {
  if (points.length < 2) return true;
  for (let i = 1; i < points.length; i++) {
    const a = points[i - 1];
    const b = points[i];
    for (const obstacle of obstacles) {
      if (hitsObstacle(a, b, obstacle)) return true;
    }
    if (i > 1 && hitsCircle(a, b, source)) return true;
    if (i < points.length - 1 && hitsCircle(a, b, target)) return true;
  }
  return false;
}

export function segmentsCross(a: Point, b: Point, c: Point, d: Point) {
  return cross(a, b, c) * cross(a, b, d) < 0 && cross(c, d, a) * cross(c, d, b) < 0;
}

/** 只对初排优胜图做一次整组出线调整。保留另一端的切向，不修改平行束或拖动中的路径。 */
export function spreadExits(
  edges: RouteInput[],
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  routes: Map<string, EdgeRoute>
) {
  const corridor = rootCorridor(combos);
  const direction = (a: Point, b: Point) => Math.atan2(b.y - a.y, b.x - a.x);
  const angleDiff = (a: number, b: number) => Math.abs(Math.atan2(Math.sin(a - b), Math.cos(a - b)));
  const shift = (a: Point, angle: number, radius: number) => ({
    x: a.x + radius * Math.cos(angle),
    y: a.y + radius * Math.sin(angle),
  });
  for (const node of poses.values()) {
    const incident = edges.filter(e => routes.has(e.id) && (e.source === node.id || e.target === node.id));
    if (incident.length < 3) continue;
    const ends = incident.map(e => poses.get(e.source === node.id ? e.target : e.source)!);
    if (new Set(ends).size !== ends.length) continue;
    const gap = Math.min(Math.PI / 8, (Math.PI * 1.6) / ends.length);
    const angles = (lines: Map<string, EdgeRoute>) =>
      incident.map(e => {
        const pts = lines.get(e.id)!.points;
        return direction(node, e.source === node.id ? pts[0] : pts.at(-1)!);
      });
    const deficit = (list: number[]) => {
      const sorted = [...list].sort((a, b) => a - b);
      return sorted.reduce(
        (sum, a, i) => sum + Math.max(0, 1 - ((sorted[i + 1] ?? sorted[0] + Math.PI * 2) - a) / gap),
        0
      );
    };
    const current = angles(routes);
    const before = deficit(current);
    if (before < 0.01) continue;
    // 远近端点可能在同一条射线上，但已有路径从障碍两侧通过，保留其实际出线顺序。
    const target = projectAngles(current, gap);
    const trial = new Map(routes);
    const changed = new Set<string>();
    for (const [i, edge] of incident.entries()) {
      const other = ends[i];
      const length = distance(node, other);
      const delta = angleDiff(target[i], current[i]);
      if (length < 120 || delta < 0.01 || delta > Math.PI / 4) continue;
      const forward = edge.source === node.id;
      const old = routes.get(edge.id)!.points;
      const end = forward ? old.at(-1)! : old[0];
      const obstacles = collectObstacles(poses, combos, new Set([node.id, other.id]));
      const source = forward ? node : other;
      const dest = forward ? other : node;
      const direct = directPoints(source, dest);
      const clear = !routeHitsObstacles(direct, obstacles, source, dest);
      // 长边只在端点附近分散出口，不随整条边的长度同比放大弧高。
      const arm = clear ? Math.min(76, length / 3) : length / 3;
      // 整条曲线改向可能碰到远处的节点。必要时只调整靠近中心的一小段并按原切向接回。
      const start = shift(node, target[i], node.box.showRoot ? 28 : 22);
      const line = forward ? old : [...old].reverse();
      for (const local of [false, true]) {
        if (!local && angleDiff(target[i], direction(node, other)) > Math.PI / 4) continue;
        const cut = local ? line.findIndex(p => distance(node, p) >= 100) : -1;
        if (local && (cut < 1 || cut === line.length - 1)) break;
        const join = local ? line[cut] : end;
        const handle = distance(start, join) / 3;
        const b = local ? shift(start, target[i], handle) : shift(node, target[i], arm);
        const c = local
          ? shift(join, direction(line[cut + 1], join), handle)
          : shift(other, direction(other, end), arm);
        const tail = local ? line.slice(cut + 1) : [];
        const path: RoutePath = forward
          ? [['M', start.x, start.y], ['C', b.x, b.y, c.x, c.y, join.x, join.y], ...tail.map(p => ['L', p.x, p.y])]
          : [...pointsToPath([...tail.reverse(), join]), ['C', c.x, c.y, b.x, b.y, start.x, start.y]];
        const sampled = pathToPoints(path);
        if (outside(sampled, corridor)) continue;
        if (clear && !withinDirectBudget(sampled, source, dest, polylineLength(direct))) continue;
        if (routeHitsObstacles(sampled, obstacles, source, dest)) continue;
        trial.set(edge.id, {
          path,
          points: sampled,
          sourceSide: inferSide(source, sampled[0]),
          targetSide: inferSide(dest, sampled.at(-1)!),
        });
        changed.add(edge.id);
        break;
      }
    }
    const gain = before - deficit(angles(trial));
    if (gain <= 0.01) continue;
    const evaluate = (lines: Map<string, EdgeRoute>) => {
      const fixed = [...lines].filter(([id]) => !changed.has(id)).map(([, line]) => line.points);
      let crossings = 0;
      let cost = 0;
      for (const id of changed) {
        const points = lines.get(id)!.points;
        crossings += crossingsWith(points, fixed, true);
        cost += polylineLength(points) + crowding(points, fixed);
        fixed.push(points);
      }
      return { crossings, cost };
    };
    const prev = evaluate(routes);
    const next = evaluate(trial);
    if (next.crossings + next.cost > prev.crossings + prev.cost + 100 * gain) continue;
    for (const id of changed) routes.set(id, trial.get(id)!);
  }
}

export function visibleRoute(
  source: NodePose,
  target: NodePose,
  obstacles: Obstacle[],
  others: Point[][],
  offset: number,
  corridor?: Corridor
): EdgeRoute | null {
  const clip = (points: Point[]) => [
    onCircle(source, points[1]),
    ...points.slice(1, -1),
    onCircle(target, points[points.length - 2]),
  ];
  const direct = directPoints(source, target);
  const span = polylineLength(direct);
  const length = distance(source, target);
  const horizontal =
    source.parentId === target.parentId &&
    Math.abs(source.y - target.y) < 8 &&
    (length >= 124 || source.box.showRoot || target.box.showRoot);
  const blocked = obstacles.some(rect => hitsObstacle(direct[0], direct[1], rect));
  let best: EdgeRoute | null = null;
  let min = Infinity;
  const consider = (points: Point[], path?: RoutePath, extra = 0) => {
    if (outside(points, corridor)) return;
    if (!blocked && !offset && path && !withinDirectBudget(points, source, target, span)) return;
    if (routeHitsObstacles(points, obstacles, source, target)) return;
    const route = {
      points,
      path,
      sourceSide: inferSide(source, points[0]),
      targetSide: inferSide(target, points.at(-1)!),
    };
    const cost = routeCost(route, others, obstacles, [source, target]) + extra;
    if (cost < min) {
      min = cost;
      best = route;
    }
  };
  const curve = (shift: number, cubic: boolean, extra = 0) => {
    const path = arcPath(source, target, shift, cubic, clip);
    consider(pathToPoints(path), path, extra);
  };
  if (offset) {
    curve(offset, true);
    if (!blocked && best) return best;
    // 狭窄通道允许退回原直线，不能丢边。
    consider(direct, undefined, 60);
  } else {
    consider(direct, undefined, horizontal ? 24 : 0);
    if (!blocked && !horizontal && min <= span + TURN_COST * 0.4) return best;
  }
  // 同排默认向上微拱；斜线只在有障碍、交叉或出口拥挤时尝试两侧曲线。
  const side = target.x >= source.x ? -1 : 1;
  const offsets = blocked || offset ? arcOffsets(length) : [Math.min(24, span * 0.06)];
  for (const amount of offsets) {
    if (amount > length * 0.48) break;
    for (const sign of [side, -side]) curve(sign * amount + offset, !!offset || amount > 32 || length > 320);
    if (min < span + 32) return best;
  }
  // 不为软交叉或文字绕到其他节点背后。只有直连被主体或标题挡住时才构造可见图。
  if (!blocked && best) return best;
  const barriers = obstacles.filter(rect => !rect.soft);
  let path = detour(source, target, barriers, others, true, corridor);
  if (!path.length) path = detour(source, target, barriers, others, false, corridor);
  if (path.length >= 3) {
    const points = clip(path);
    for (const radius of [18, 8, 3]) {
      const smooth = roundedPath(points, radius);
      consider(pathToPoints(smooth), smooth);
    }
    consider(points);
  }
  return best;
}

function cross(a: Point, b: Point, c: Point) {
  return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
}

/** 仅在直连被挡时构造局部可见图。用欧氏距离作 A* 下界，弯折与交叉按等价像素计价。 */
function detour(
  source: NodePose,
  target: NodePose,
  obstacles: Obstacle[],
  others: Point[][],
  local: boolean,
  corridor?: Corridor
): Point[] {
  const vertices: Point[] = [source, target];
  // 斜线按沿线走廊取候选点，而不是枚举整个外接矩形；碰撞校验仍覆盖所有障碍。
  const nearby = local ? obstacles.filter(rect => segmentHitsRect(source, target, expandRect(rect, 56))) : obstacles;
  for (const rect of nearby) {
    if (rect.circle) {
      // 外切八边形的相邻顶点可连通，不会像内接多边形那样切入节点。
      const { x, y, radius } = rect.circle;
      const r = (radius + 2) / Math.cos(Math.PI / 8);
      for (let i = 0; i < 8; i++) {
        const angle = (i * Math.PI) / 4;
        vertices.push({ x: x + r * Math.cos(angle), y: y + r * Math.sin(angle) });
      }
      continue;
    }
    const { left, right, top, bottom } = expandRect(rect, 2);
    vertices.push({ x: left, y: top }, { x: right, y: top }, { x: left, y: bottom }, { x: right, y: bottom });
  }
  const cost = vertices.map(() => Infinity);
  const parent = vertices.map(() => -1);
  const closed = new Uint8Array(vertices.length);
  const remaining = vertices.map(p => distance(p, target));
  cost[0] = 0;
  while (true) {
    let best = Infinity;
    let index = -1;
    for (let i = 0; i < vertices.length; i++) {
      if (closed[i] || cost[i] >= best) continue;
      const estimate = cost[i] + remaining[i];
      if (estimate < best) {
        index = i;
        best = estimate;
      }
    }
    if (index === -1) return [];
    if (index === 1) {
      const path: Point[] = [];
      for (let i = 1; i !== -1; i = parent[i]) path.push(vertices[i]);
      return path.reverse();
    }
    closed[index] = 1;
    const a = vertices[index];
    for (let i = 1; i < vertices.length; i++) {
      if (closed[i]) continue;
      const b = vertices[i];
      if (corridor && (b.x < corridor.left || b.x > corridor.right)) continue;
      const step = distance(a, b);
      if (local && nearby.length > 20 && i !== 1 && step > 300) continue;
      let next = cost[index] + step + (index ? TURN_COST : 0);
      if (next >= cost[i] || next + remaining[i] >= cost[1]) continue;
      if (index && hitsCircle(a, b, source)) continue;
      if (i !== 1 && hitsCircle(a, b, target)) continue;
      if (obstacles.some(rect => hitsObstacle(a, b, rect))) continue;
      for (const route of others) {
        for (let k = 1; k < route.length; k++) {
          next += crossingCost(a, b, route[k - 1], route[k]);
        }
      }
      if (next < cost[i]) {
        cost[i] = next;
        parent[i] = index;
      }
    }
  }
}

function distance(a: Point, b: Point) {
  return Math.hypot(b.x - a.x, b.y - a.y);
}

function hitsCircle(a: Point, b: Point, pose: NodePose) {
  const radius = (pose.box.showRoot ? 28 : 22) + ROUTE_CLEARANCE;
  return segmentDistanceSquared(a, b, pose) <= radius ** 2;
}

function hitsObstacle(a: Point, b: Point, obstacle: Obstacle) {
  if (obstacle.soft || !segmentHitsRect(a, b, obstacle)) return false;
  const { circle } = obstacle;
  return !circle || segmentDistanceSquared(a, b, circle) <= circle.radius ** 2;
}

function onCircle(pose: NodePose, toward: Point): Point {
  const scale = (pose.box.showRoot ? 28 : 22) / (distance(pose, toward) || 1);
  return { x: pose.x + (toward.x - pose.x) * scale, y: pose.y + (toward.y - pose.y) * scale };
}

function outside(points: Point[], corridor?: Corridor) {
  return corridor && points.some(p => p.x < corridor.left || p.x > corridor.right);
}

/** 从最大空扇区切开圆周，把最小角间隔约束转换为一维保序投影。 */
function projectAngles(angles: number[], gap: number) {
  const circle = Math.PI * 2;
  const order = angles.map((angle, index) => ({ angle, index })).sort((a, b) => a.angle - b.angle);
  let start = 0;
  let widest = order[0].angle + circle - order.at(-1)!.angle;
  for (let i = 1; i < order.length; i++) {
    const space = order[i].angle - order[i - 1].angle;
    if (space > widest) {
      start = i;
      widest = space;
    }
  }
  const pools: Array<{ count: number; mean: number }> = [];
  for (let i = 0; i < order.length; i++) {
    const j = (start + i) % order.length;
    const pool = { count: 1, mean: order[j].angle + (j < start ? circle : 0) - i * gap };
    while (pools.length && pools.at(-1)!.mean > pool.mean) {
      const prev = pools.pop()!;
      pool.mean = (prev.mean * prev.count + pool.mean * pool.count) / (prev.count + pool.count);
      pool.count += prev.count;
    }
    pools.push(pool);
  }
  const result: number[] = [];
  let i = 0;
  for (const pool of pools) {
    for (let j = 0; j < pool.count; j++, i++) result[order[(start + i) % order.length].index] = pool.mean + i * gap;
  }
  return result;
}

function rootCorridor(combos: Map<string, ComboBox>): Corridor {
  let left = -Infinity;
  let right = Infinity;
  for (const box of combos.values()) {
    if (box.parentId) continue;
    left = Math.max(left, box.left + ROUTE_INSET);
    right = Math.min(right, box.left + box.width - ROUTE_INSET);
  }
  return { left, right };
}

/** 将线段参数 t∈[0,1] 分别裁剪到矩形的水平、垂直区间，包含斜线和擦边。 */
function segmentHitsRect(a: Point, b: Point, rect: Rect): boolean {
  if (
    Math.max(a.x, b.x) < rect.left ||
    Math.min(a.x, b.x) > rect.right ||
    Math.max(a.y, b.y) < rect.top ||
    Math.min(a.y, b.y) > rect.bottom
  )
    return false;
  if (a.x === b.x || a.y === b.y) return true;
  const x1 = (rect.left - a.x) / (b.x - a.x);
  const x2 = (rect.right - a.x) / (b.x - a.x);
  const y1 = (rect.top - a.y) / (b.y - a.y);
  const y2 = (rect.bottom - a.y) / (b.y - a.y);
  return Math.max(0, Math.min(x1, x2), Math.min(y1, y2)) <= Math.min(1, Math.max(x1, x2), Math.max(y1, y2));
}

/** 只有直线无硬障碍时才限制绕行，平行束和必须绕障的线路不受此限制。 */
function withinDirectBudget(points: Point[], source: NodePose, target: NodePose, span: number) {
  return (
    polylineLength(points) <= span * 1.08 &&
    points.every(p => segmentDistanceSquared(source, target, p) <= (span * 0.08) ** 2)
  );
}
