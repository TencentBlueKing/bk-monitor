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
import { Layout } from 'webcola';

import { packClusters, sharedChannels } from './topo-clusters';
import {
  type ComboBox,
  type HierarchyIndex,
  type NodePose,
  type Point,
  ancestorIds,
  CHANNEL_GAP,
  comboOuterRect,
  comboPadding,
  containsRect,
  EMPTY_COMBO_SIZE,
  expandRect,
  measureNodeBox,
  NODE_GAP,
  nodeBoundsFromPose,
  rectsOverlap,
} from './topo-geometry';
import { layoutScore, nodePressure, refineBranches, refinePositions } from './topo-placement';
import {
  type RouteInput,
  collectObstacles,
  directPoints,
  rerouteMovedEdges,
  routeCost,
  segmentsCross,
  spreadExits,
  visibleRoute,
} from './topo-routing';

const PITCH = 120;
const LANE_STEP = 200;
const MAX_SOLVER_NODES = 160;

type Block = Point & {
  children: Block[];
  height: number;
  id: string;
  width: number;
};

type Pattern = 'clusters' | 'fan' | 'layered' | 'offset' | 'staggered';

export function layoutCandidates(hierarchy: HierarchyIndex, edges: RouteInput[], canvasWidth: number) {
  const poses = new Map<string, NodePose>();
  for (const [id, node] of hierarchy.nodeById) {
    const box = measureNodeBox(node);
    poses.set(id, { id, parentId: hierarchy.parentById.get(id)!, x: 0, y: 0, box, bounds: box.local });
  }
  const neighbors = buildNeighbors(poses, edges);
  const initial = new Map<string, number>();
  const local = new Set<string>();
  const external = new Set<string>();
  const directed = new Set(edges.filter(e => e.directed).map(e => poses.get(e.source)?.parentId));
  for (const [id, links] of neighbors) {
    const pose = poses.get(id)!;
    const degree = links.size;
    initial.set(id, Math.min(1, degree / 12));
    pose.box.protection = degree >= 9 ? 120 : degree >= 6 ? 80 : degree >= 3 ? 40 : 0;
    for (const next of links) {
      const parents = poses.get(next)!.parentId === pose.parentId ? local : external;
      parents.add(pose.parentId);
    }
  }
  solve(hierarchy, poses, neighbors);
  const large = poses.size > 64 || edges.length > 80;
  const closed = new Set(
    [...local].filter(id => {
      const children = hierarchy.childrenById.get(id)!;
      if (external.has(id) || children.length < 3) return false;
      // 完整星形可比较扇面和环排；混合分量不能被全框换位打散。
      const star =
        children.some(key => neighbors.get(key)?.size === children.length - 1) &&
        children.filter(key => neighbors.get(key)?.size === 1).length === children.length - 1;
      return !star || directed.has(id);
    })
  );
  const run = (pattern: Pattern, pressure: Map<string, number>, density = initial, workingWidth = canvasWidth) => {
    // 同一次 WebCola 求解，各候选独立调整保护区，不能改写基准或扩大节点实际占位。
    const copy = new Map<string, NodePose>();
    for (const [id, pose] of poses) {
      const load = density === initial ? 0 : (density.get(id) ?? 0);
      const protection = (pose.box.protection ?? 0) + Math.round(80 * Math.max(0, load - 0.2));
      copy.set(id, { ...pose, box: { ...pose.box, protection } });
    }
    const packed = pattern === 'clusters' ? local : closed;
    const layout = project(hierarchy, edges, workingWidth, copy, neighbors, pattern, pressure, packed, density);
    // 只缩小排布工作区；居中后再按实际画布宽度校验标题和连线。
    if (workingWidth < canvasWidth) {
      const width = layout.layouted.children[0]?.width ?? canvasWidth;
      const dx = Math.max(0, (canvasWidth - width) / 2);
      for (const pose of copy.values()) {
        pose.x += dx;
        pose.bounds = nodeBoundsFromPose(pose.x, pose.y, pose.box);
      }
      for (const box of layout.combos.values()) {
        const left = box.parentId ? dx : 0;
        const right = box.parentId ? dx : dx * 2;
        box.left += left;
        box.width += right - left;
        for (const rect of [box.inner, box.title]) {
          rect.left += left;
          rect.right += right;
        }
      }
      for (const root of layout.layouted.children) root.width += dx * 2;
    }
    const routes = rerouteMovedEdges(edges, copy, layout.combos, new Set());
    const levels = large ? initial : nodePressure(copy, edges, routes);
    return { ...layout, routes, pattern, levels, packed, workingWidth };
  };
  if (large) return [run('clusters', new Map())];
  const baseline = run('fan', new Map());
  const candidates = [baseline];
  if (edges.length < 3) return candidates;
  const pressure = new Map<string, number>();
  let hasClusters = false;
  for (const id of local) {
    const children = hierarchy.childrenById.get(id)!;
    if (children.length < 3) continue;
    const peak = Math.max(...children.map(key => baseline.levels.get(key) ?? 0));
    const branching = children.some(
      key => [...(neighbors.get(key) ?? [])].filter(other => poses.get(other)?.parentId === id).length >= 3
    );
    if (peak < 0.2 && !branching && closed.has(id)) continue;
    hasClusters = true;
    if (closed.has(id) || !children.every(key => poses.has(key))) continue;
    if (branching || (peak >= 0.4 && children.filter(key => neighbors.get(key)!.size >= 3).length >= 3)) {
      pressure.set(id, peak >= 0.55 ? 6 : 4);
    }
  }
  if (hasClusters) candidates.push(run('clusters', new Map(), baseline.levels));
  if (!pressure.size || poses.size > 48 || edges.length > 60) return candidates;
  const layered = run('layered', pressure, baseline.levels);
  candidates.push(layered, run('staggered', pressure, baseline.levels), run('offset', pressure, baseline.levels));
  if (external.size && canvasWidth > 480) {
    // 一种候选收回一列空白，另一种按最宽一行的需求给两侧各留一个通道。
    const rows = new Map<number, number>();
    for (const n of layered.poses.values()) rows.set(n.y, (rows.get(n.y) ?? 0) + 1);
    const compact = (Math.max(...rows.values()) + 2) * PITCH;
    const widths = new Set([canvasWidth - PITCH, compact]);
    for (const width of widths) {
      if (width >= 480 && width < canvasWidth) candidates.push(run('layered', pressure, baseline.levels, width));
    }
  }
  return candidates;
}

export function layoutInParents(hierarchy: HierarchyIndex, edges: RouteInput[], canvasWidth: number) {
  const [baseline, ...candidates] = layoutCandidates(hierarchy, edges, canvasWidth);
  if (baseline.poses.size > 64 || edges.length > 80 || edges.length < 3) return baseline;
  const channels = sharedChannels(buildNeighbors(baseline.poses, edges));
  const scoreOf = (layout: typeof baseline) => {
    const { poses, routes, combos, levels } = layout;
    let cost = layoutScore(routes, combos, levels);
    // 共同邻居落到两个中心的同一侧会让线路折返。按未进入两中心之间的节点数计价。
    for (const { a, b, middle } of channels) {
      const first = poses.get(a)!;
      const last = poses.get(b)!;
      const axis = Math.abs(first.y - last.y) >= Math.abs(first.x - last.x) ? 'y' : 'x';
      for (const id of middle) {
        const value = poses.get(id)![axis];
        if ((first[axis] - value) * (last[axis] - value) >= 0) cost += 2 * PITCH;
      }
    }
    return cost;
  };
  let best = baseline;
  let score = scoreOf(best);
  for (const candidate of candidates) {
    const next = scoreOf(candidate);
    if (next < score) {
      best = candidate;
      score = next;
    }
  }
  if (
    edges.length <= 48 &&
    edges.some(e => best.poses.get(e.source)?.parentId !== best.poses.get(e.target)?.parentId)
  ) {
    const poses = refineBranches(best.poses, best.combos, edges, best.routes, best.packed);
    if (poses) {
      const routes = rerouteMovedEdges(edges, poses, best.combos, new Set());
      const trial = { ...best, poses, routes, levels: nodePressure(poses, edges, routes) };
      if (scoreOf(trial) < score) best = trial;
    }
  }
  spreadExits(edges, best.poses, best.combos, best.routes);
  best.levels = nodePressure(best.poses, edges, best.routes);
  return best;
}

/** 近距离也比较两侧空位，避免将叶子放到主干正下方的跨层出线通道。 */
export function placeLeaves(
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  edges: RouteInput[],
  neighbors = buildNeighbors(poses, edges),
  packed = new Set<string>()
) {
  const links: Array<[NodePose, NodePose]> = [];
  for (const edge of edges) {
    const a = poses.get(String(edge.source));
    const b = poses.get(String(edge.target));
    if (!a || !b || a === b) continue;
    links.push([a, b]);
  }
  for (const leaf of poses.values()) {
    if (packed.has(leaf.parentId)) continue;
    const adjacent = neighbors.get(leaf.id);
    if (adjacent?.size !== 1) continue;
    const anchor = poses.get(adjacent.values().next().value)!;
    if (leaf.parentId !== anchor.parentId || neighbors.get(anchor.id)!.size < 2) continue;
    if (leaf.y === anchor.y && Math.abs(leaf.x - anchor.x) <= PITCH * 1.1) continue;
    const { inner } = combos.get(leaf.parentId)!;
    const siblings = [...poses.values()].filter(p => p !== leaf && p.parentId === leaf.parentId).map(p => p.bounds);
    for (const combo of combos.values()) {
      if (combo.parentId === leaf.parentId) siblings.push(comboOuterRect(combo));
    }
    const { box } = leaf;
    const xs = [anchor.x, anchor.bounds.left - NODE_GAP - box.R, anchor.bounds.right + NODE_GAP + box.L];
    const ys = [anchor.bounds.bottom + NODE_GAP + box.T, anchor.bounds.top - NODE_GAP - box.B, anchor.y];
    const others = links.filter(([a, b]) => a !== leaf && b !== leaf).map(([a, b]) => directPoints(a, b));
    const candidates = new Map(poses);
    const endpoints = new Set([anchor.id, leaf.id]);
    const score = (candidate: NodePose) => {
      candidates.set(leaf.id, candidate);
      const obstacles = collectObstacles(candidates, combos, endpoints, 'placement');
      const route = visibleRoute(anchor, candidate, obstacles, others, 0);
      if (!route) return Infinity;
      // 折线只稍短时，优先与关联节点同行或同列，避免叶子挤在相邻主链下面。
      const misalignment = Math.min(Math.abs(candidate.x - anchor.x), Math.abs(candidate.y - anchor.y));
      return routeCost(route, others, obstacles) + misalignment + (candidate.y === anchor.y ? 0 : 24);
    };
    let best: number | undefined;
    let winner = leaf;
    for (const y of ys) {
      for (const x of xs) {
        const bounds = nodeBoundsFromPose(x, y, box);
        if (!containsRect(inner, bounds, 0)) continue;
        const padded = expandRect(bounds, NODE_GAP - 1e-6);
        if (siblings.some(rect => rectsOverlap(rect, padded))) continue;
        const candidate = { ...leaf, x, y, bounds };
        best ??= score(leaf);
        const cost = score(candidate);
        if (cost + 0.5 < best) {
          best = cost;
          winner = candidate;
        }
      }
    }
    Object.assign(leaf, winner);
  }
}

/** 以相邻容器的实际落点反向校正各排。子框与已经成形的关系簇不拆开重排。 */
function alignAcrossParents(
  rows: NodePose[][],
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  neighbors: Map<string, Set<string>>,
  pressure: Map<string, number>
) {
  const nested = new Set([...combos.values()].map(c => c.parentId));
  const bands = rows.filter(row => !nested.has(row[0].parentId)).sort((a, b) => a[0].y - b[0].y);
  const adjacent = (n: NodePose) => [...neighbors.get(n.id)!].map(id => poses.get(id)!);
  for (const sweep of [bands, [...bands].reverse()]) {
    for (const row of sweep) {
      const parent = row[0].parentId;
      const { left, right } = combos.get(parent)!.inner;
      const center = (left + right) / 2;
      const desired = (n: NodePose): number => {
        const links = adjacent(n);
        // 同排叶子跟随主干，不能挤到主干与外部邻居之间。
        if (links.length === 1 && links[0].parentId === parent && links[0].y === n.y) {
          const anchor = links[0];
          if (neighbors.get(anchor.id)!.size > 1) return desired(anchor) + Math.sign(n.x - anchor.x) * PITCH;
        }
        const targets = links.filter(p => p.y !== n.y);
        if (!targets.length) return n.x;
        // 多条线汇入同一点时，按各自独有的邻居排顺序，避免所有目标压缩到同一列。
        const weights = targets.map(p => 1 / neighbors.get(p.id)!.size);
        return targets.reduce((sum, p, i) => sum + p.x * weights[i], 0) / weights.reduce((a, b) => a + b);
      };
      const items = row.map(n => ({
        id: n.id,
        x: desired(n) - center,
        y: n.y,
        width: n.box.width,
        height: n.box.height,
        children: [],
      }));
      const level = pressure.get(parent) ?? 0;
      alignRow(items, right - left, level >= 6 ? 80 : level >= 4 ? 48 : NODE_GAP);
      // 分数重心在两次扫排中会累积浮点误差，统一到 1/64 像素网格。
      for (const item of items) poses.get(item.id)!.x = Math.round((center + item.x) * 64) / 64;
    }
  }
}

/** 约束同排相邻块间距，用相邻违序合并求距原始横坐标平方偏差最小的解。 */
function alignRow(row: Block[], available: number, preferredGap = NODE_GAP) {
  row.sort((a, b) => a.x - b.x);
  const free = available - row.reduce((sum, item) => sum + item.width, 0);
  const gap = Math.max(NODE_GAP, Math.min(preferredGap, free / Math.max(1, row.length - 1)));
  const pools: Array<{ count: number; mean: number }> = [];
  let offset = 0;
  for (const item of row) {
    const pool = { count: 1, mean: item.x - offset - item.width / 2 };
    while (pools.length && pools.at(-1)!.mean > pool.mean) {
      const previous = pools.pop()!;
      pool.mean = (previous.mean * previous.count + pool.mean * pool.count) / (previous.count + pool.count);
      pool.count += previous.count;
    }
    pools.push(pool);
    item.x = offset + item.width / 2;
    offset += item.width + gap;
  }
  let index = 0;
  const used = offset - gap;
  const limit = Math.max(available, used) / 2;
  for (const pool of pools) {
    const origin = Math.max(-limit, Math.min(limit - used, pool.mean));
    for (let i = 0; i < pool.count; i++) row[index++].x += origin;
  }
}

function buildNeighbors(poses: Map<string, NodePose>, edges: RouteInput[]) {
  const neighbors = new Map<string, Set<string>>();
  for (const id of poses.keys()) neighbors.set(id, new Set());
  for (const edge of edges) {
    const a = String(edge.source);
    const b = String(edge.target);
    if (a === b || !poses.has(a) || !poses.has(b)) continue;
    neighbors.get(a)!.add(b);
    neighbors.get(b)!.add(a);
  }
  return neighbors;
}

/** 同组扇出节点同时连着其他泳道时，按上下游重心排成扇面，其余节点就近放两侧。 */
function fanBands(children: Block[], neighbors: Map<string, Set<string>>, poses: Map<string, NodePose>, width: number) {
  if (children.length < 6 || children.some(c => !poses.has(c.id))) return;
  const members = new Set(children.map(c => c.id));
  const degrees = new Map(children.map(c => [c.id, [...neighbors.get(c.id)!].filter(id => members.has(id)).length]));
  const hub = children.reduce((a, b) => (degrees.get(a.id)! >= degrees.get(b.id)! ? a : b));
  const spokes = children.filter(child => neighbors.get(hub.id)!.has(child.id));
  if (spokes.length < 4) return;
  const external = (item: Block) =>
    [...neighbors.get(item.id)!].filter(id => !members.has(id)).map(id => poses.get(id)!);
  const direction = (item: Block) => external(item).reduce((sum, n) => sum + Math.sign(n.y - item.y), 0);
  const order = (item: Block) => {
    const links = external(item);
    return (item.x + links.reduce((s, p) => s + p.x, 0)) / (links.length + 1);
  };
  spokes.sort((a, b) => order(a) - order(b));
  const middle = [spokes.shift()!, hub, spokes.pop()!];
  spokes.sort((a, b) => direction(a) - direction(b) || a.y - b.y);
  const bands = [spokes.slice(0, Math.ceil(spokes.length / 2)), middle, spokes.slice(Math.ceil(spokes.length / 2))];
  for (const band of [bands[0], bands[2]]) band.sort((a, b) => order(a) - order(b));
  const used = (band: Block[]) => band.reduce((s, child) => s + child.width + NODE_GAP, -NODE_GAP);
  if (bands.some(band => used(band) > width)) return;
  const rest = children.filter(c => c !== hub && !neighbors.get(hub.id)!.has(c.id));
  rest.sort((a, b) => Math.abs(a.x - hub.x) - Math.abs(b.x - hub.x));
  for (const block of rest) {
    const candidates = bands.filter(band => used(band) + NODE_GAP + block.width <= width);
    if (!candidates.length) return;
    const score = (band: Block[]) => used(band) - (bands.indexOf(band) - 1) * direction(block) * 50;
    const target = candidates.reduce((a, b) => (score(a) <= score(b) ? a : b));
    if (block.x < hub.x) target.unshift(block);
    else target.push(block);
  }
  // 不能将靠近边界的求解坐标直接用作扇心，否则整组会被保序投影挤到同一侧。
  const center = children.reduce((sum, child) => sum + order(child), 0) / children.length;
  const pitch = Math.min(PITCH * 1.4, width / Math.max(...bands.map(b => b.length)));
  for (const band of bands) {
    const half = (band.length - 1) / 2;
    const limit = Math.max(0, (width - pitch * band.length) / 2);
    const x = Math.max(-limit, Math.min(limit, center));
    for (const [i, child] of band.entries()) child.x = x + (i - half) * pitch;
  }
  return bands;
}

function project(
  hierarchy: HierarchyIndex,
  edges: RouteInput[],
  canvasWidth: number,
  poses: Map<string, NodePose>,
  neighbors: Map<string, Set<string>>,
  pattern: Pattern,
  pressure: Map<string, number>,
  packed: Set<string>,
  densityByNode: Map<string, number>
) {
  const combos = new Map<string, ComboBox>();
  const nodeRows: NodePose[][] = [];

  // 自底向上打包，子容器是父层不可拆分的块。各泳道共用求解坐标系，不逐层居中。
  function pack(id: string, available: number): Block {
    const pose = poses.get(id);
    if (pose) return { id, children: [], x: pose.x, y: pose.y, width: pose.box.width, height: pose.box.height };
    const padding = comboPadding(hierarchy.comboById.get(id)!);
    const rowWidth = available - padding.left - padding.right;
    const children = (hierarchy.childrenById.get(id) ?? []).map(child => pack(child, rowWidth));
    const y = children.reduce((sum, child) => sum + child.y, 0) / (children.length || 1);
    if (packed.has(id)) {
      const x = children.reduce((sum, c) => sum + c.x, 0) / children.length;
      const size = packClusters(children, poses, neighbors, edges, rowWidth, densityByNode);
      for (const child of children) child.y += padding.top;
      return {
        id,
        children,
        x,
        y,
        width: Math.max(EMPTY_COMBO_SIZE.width, size.width + padding.left + padding.right),
        height: Math.max(EMPTY_COMBO_SIZE.height, size.height + padding.top + padding.bottom),
      };
    }
    const level = pressure.get(id) ?? 0;
    let rows = wrapRow(
      children.sort((a, b) => a.y - b.y || a.x - b.x),
      rowWidth
    );
    const bands =
      level >= 4
        ? relationRows(children, neighbors, poses, rowWidth, pattern)
        : rows.length <= 3 && fanBands(children, neighbors, poses, rowWidth);
    // 扇形本身已有较大的横向节距，只增加行间通道，避免把外围节点挤到边界。
    const density = level || (bands ? 4 : 0);
    const gapX = density >= 6 ? 80 : density >= 4 ? 48 : NODE_GAP;
    const gapY = density >= 6 ? 100 : density >= 4 ? 64 : 32;
    if (bands) rows = bands;
    else if (rows.length === 1) {
      alignRow(rows[0], rowWidth);
      rows = splitByRelations(rows[0], neighbors, poses);
    }
    // 只有聚合节点的行也要容纳普通节点的第二行文字，否则空位会因高度少 20px 而不可用。
    const labelDepth = Math.max(0, ...children.map(child => poses.get(child.id)?.box.B ?? 0));
    let height = padding.top;
    for (const row of rows) {
      alignRow(row, rowWidth, gapX);
      const above = Math.max(...row.map(child => poses.get(child.id)?.box.T ?? child.height / 2));
      const below = Math.max(labelDepth, ...row.map(child => poses.get(child.id)?.box.B ?? child.height / 2));
      let run: NodePose[] = [];
      for (const child of row) {
        child.y = height + above;
        const node = poses.get(child.id);
        if (!node) {
          run = [];
          continue;
        }
        if (!run.length) nodeRows.push(run);
        run.push(node);
      }
      height += above + below + gapY;
    }
    const left = children.length ? Math.min(...children.map(child => child.x - child.width / 2)) : 0;
    const right = children.length ? Math.max(...children.map(child => child.x + child.width / 2)) : 0;
    const x = (left + right) / 2;
    for (const child of children) child.x -= x;
    return {
      id,
      children,
      x,
      y,
      width: Math.max(EMPTY_COMBO_SIZE.width, right - left + padding.left + padding.right),
      height: Math.max(EMPTY_COMBO_SIZE.height, height - gapY + padding.bottom),
    };
  }

  function place(block: Block, x: number, top: number) {
    const { id, width, height } = block;
    const left = x - width / 2;
    const padding = comboPadding(hierarchy.comboById.get(id)!);
    combos.set(id, {
      id,
      width,
      height,
      left,
      top,
      parentId: hierarchy.parentById.get(id) ?? null,
      inner: {
        left: left + padding.left,
        right: left + width - padding.right,
        top: top + padding.top,
        bottom: top + height - padding.bottom,
      },
      title: { left, right: left + width, top, bottom: top + 24 },
    });
    for (const child of block.children) {
      const pose = poses.get(child.id);
      if (pose) {
        pose.x = x + child.x;
        pose.y = top + child.y;
      } else {
        place(child, x + child.x, top + child.y - child.height / 2);
      }
    }
  }
  const roots = hierarchy.rootIds.map(id => pack(id, Math.max(480, canvasWidth || 960)));
  if (roots.length) {
    const left = Math.min(...roots.map(root => root.x - root.width / 2));
    const right = Math.max(...roots.map(root => root.x + root.width / 2));
    const width = Math.max(canvasWidth, right - left);
    let top = 0;
    for (const root of roots) {
      for (const child of root.children) child.x += root.x - (left + right) / 2;
      root.width = width;
      place(root, width / 2, top);
      top += root.height + CHANNEL_GAP;
    }
  }
  if (pattern === 'layered' || pattern === 'clusters') alignAcrossParents(nodeRows, poses, combos, neighbors, pressure);
  else refineOrder(nodeRows, poses, edges);
  for (const pose of poses.values()) pose.bounds = nodeBoundsFromPose(pose.x, pose.y, pose.box);
  placeLeaves(poses, combos, edges, neighbors, packed);
  // 扇形基准做自由换位，分层候选保留通道，避免再次将间距压回最小值。
  if (pattern === 'fan') refinePositions(poses, combos, neighbors, packed);
  // 叶子横移后若末行已经腾空，按实际内容收回多余高度，并同步后续泳道及嵌套框。
  let shift = 0;
  function translate(block: Block) {
    const pose = poses.get(block.id);
    if (pose) {
      pose.y -= shift;
      pose.bounds = nodeBoundsFromPose(pose.x, pose.y, pose.box);
      return pose.bounds.bottom;
    }
    const box = combos.get(block.id)!;
    box.top -= shift;
    for (const rect of [box.inner, box.title]) {
      rect.top -= shift;
      rect.bottom -= shift;
    }
    let bottom = box.inner.top;
    for (const child of block.children) bottom = Math.max(bottom, translate(child));
    if (!box.parentId && block.children.length) {
      const unused = box.inner.bottom - bottom;
      box.inner.bottom = bottom;
      box.height -= unused;
      block.height = box.height;
      shift += unused;
    }
    return box.top + box.height;
  }
  for (const root of roots) translate(root);
  return { poses, combos, layouted: { id: 'root', children: roots } };
}

/** 行投影可能重新引入交叉。只交换同父同排的相邻节点，保持两者占用的总区间不变。 */
function refineOrder(rows: NodePose[][], poses: Map<string, NodePose>, edges: RouteInput[]) {
  if (poses.size > 80 || edges.length > 160) return;
  const links = edges
    .map(edge => ({ a: poses.get(String(edge.source)), b: poses.get(String(edge.target)) }))
    .filter(({ a, b }) => a && b && a !== b);
  const score = (first: NodePose, second: NodePose) => {
    let value = 0;
    for (const { a, b } of links) {
      if (a !== first && b !== first && a !== second && b !== second) continue;
      value += Math.hypot(a.x - b.x, a.y - b.y);
      for (const { a: c, b: d } of links) {
        if (a === c || a === d || b === c || b === d) continue;
        // 调整节点次序可以直接消除交叉，不同于固定端点后为避开交叉而绕线。
        if (segmentsCross(a, b, c, d)) value += 2 * PITCH;
      }
    }
    return value;
  };
  for (let pass = 0; pass < 4; pass++) {
    let changed = false;
    for (const row of rows) {
      for (let i = 1; i < row.length; i++) {
        const a = row[i - 1];
        const b = row[i];
        const before = score(a, b);
        const left = a.x;
        const right = b.x;
        a.x = right + b.box.R - a.box.R;
        b.x = left - a.box.L + b.box.L;
        if (score(a, b) < before - 0.5) {
          row[i - 1] = b;
          row[i] = a;
          changed = true;
        } else {
          a.x = left;
          b.x = right;
        }
      }
    }
    if (!changed) break;
  }
}

/** 找到共享同一个跨层邻居的辐射节点，把它们排在两个中心之间。 */
function relationRows(
  children: Block[],
  neighbors: Map<string, Set<string>>,
  poses: Map<string, NodePose>,
  width: number,
  pattern: Pattern
) {
  const ids = new Set(children.map(c => c.id));
  const local = (c: Block) => [...neighbors.get(c.id)!].filter(id => ids.has(id));
  const hub = children.reduce((a, b) => (local(a).length >= local(b).length ? a : b));
  const spokes = new Set(local(hub));
  const outside = (c: Block) => [...neighbors.get(c.id)!].filter(id => !ids.has(id)).map(id => poses.get(id)!);
  const shared = new Map<NodePose, number>();
  for (const child of children) {
    if (!spokes.has(child.id)) continue;
    for (const neighbor of outside(child)) shared.set(neighbor, (shared.get(neighbor) ?? 0) + 1);
  }
  const [anchor, count] = [...shared].sort((a, b) => b[1] - a[1])[0] ?? [];
  const paired = count >= 3;
  const direction = (c: Block) => outside(c).reduce((sum, p) => sum + Math.sign(p.y - c.y), 0);
  for (const child of children) {
    const targets = outside(child).filter(p => p !== anchor);
    if (targets.length) child.x = targets.reduce((sum, p) => sum + p.x, 0) / targets.length;
  }
  let bands: Block[][];
  if (paired && pattern !== 'staggered') {
    const lower = anchor.y > hub.y;
    const between = children.filter(c => spokes.has(c.id) && neighbors.get(c.id)!.has(anchor.id));
    hub.x = (anchor.x + between.reduce((sum, c) => sum + c.x, 0) / between.length) / 2;
    if (pattern === 'offset') hub.x += (hub.x > anchor.x ? 1 : -1) * PITCH;
    const nearHub = children.filter(c => !between.includes(c));
    bands = lower ? [nearHub, between] : [between, nearHub];
  } else {
    const sorted = [...children].sort((a, b) => direction(a) - direction(b) || a.x - b.x);
    if (pattern === 'offset') {
      const upper = direction(hub) <= 0;
      const peers = sorted.filter(c => c !== hub);
      const split = Math.floor(peers.length / 2);
      bands = [peers.slice(0, split), peers.slice(split)];
      bands[upper ? 0 : 1].push(hub);
      hub.x += hub.x > 0 ? -PITCH / 2 : PITCH / 2;
    } else {
      bands =
        pattern === 'staggered'
          ? [sorted.filter((_, i) => i % 2 === 0), sorted.filter((_, i) => i % 2 !== 0)]
          : [sorted.slice(0, Math.ceil(sorted.length / 2)), sorted.slice(Math.ceil(sorted.length / 2))];
    }
  }
  return bands.flatMap(band =>
    wrapRow(
      band.sort((a, b) => a.x - b.x),
      width
    )
  );
}

/** WebCola 会改写节点和边，求解时只传入几何副本和去重后的无向邻接关系。 */
function solve(hierarchy: HierarchyIndex, poses: Map<string, NodePose>, neighbors: Map<string, Set<string>>) {
  const lanes = hierarchy.rootIds.map(() => [] as NodePose[]);
  for (const pose of poses.values()) {
    const root = ancestorIds(pose.id, hierarchy.parentById).at(-1)!;
    lanes[hierarchy.laneIndex.get(root)!].push(pose);
  }
  const indices = new Map<string, number>();
  const nodes: Array<Point & { height: number; width: number }> = [];
  const constraints: Array<{ axis: string; gap: number; left: number; right: number }> = [];
  const links: Array<{ source: number; target: number }> = [];
  let previousBoundary: number | undefined;
  for (const [lane, members] of lanes.entries()) {
    if (!members.length) continue;
    // 用已排泳道中关联点的中位数做初排，避免独立的上下游对在求解前就相互交叉。
    const centers = new Map<string, number>();
    for (const [i, pose] of members.entries()) {
      const xs = [...neighbors.get(pose.id)!]
        .filter(id => indices.has(id))
        .map(id => poses.get(id)!.x)
        .sort((a, b) => a - b);
      const mid = Math.floor(xs.length / 2);
      centers.set(
        pose.id,
        xs.length ? (xs[mid] + xs[xs.length - 1 - mid]) / 2 : (i - (members.length - 1) / 2) * PITCH
      );
    }
    members.sort((a, b) => centers.get(a.id)! - centers.get(b.id)!);
    // 每两层之间共用一个分隔点，把两两分离约束的数量降到线性。它不参与业务连线。
    const boundary = nodes.length;
    nodes.push({ x: 0, y: (lane + 0.5) * LANE_STEP, height: 1, width: 1 });
    for (const [i, pose] of members.entries()) {
      const index = nodes.length;
      pose.x = (i - (members.length - 1) / 2) * PITCH;
      pose.y = lane * LANE_STEP;
      nodes.push({ x: pose.x, y: pose.y, width: pose.box.width + NODE_GAP, height: pose.box.height + NODE_GAP });
      for (const id of neighbors.get(pose.id)!) {
        const source = indices.get(id);
        if (source !== undefined) links.push({ source, target: index });
      }
      indices.set(pose.id, index);
      if (previousBoundary !== undefined) {
        constraints.push({ axis: 'y', left: previousBoundary, right: index, gap: pose.box.T + 36 });
      }
      constraints.push({ axis: 'y', left: index, right: boundary, gap: pose.box.B + 36 });
    }
    previousBoundary = boundary;
  }
  // 全对距离矩阵为 O(n²)，大图保留确定性初排，仍走相同的容器投影和避障。
  if (!links.length || nodes.length > MAX_SOLVER_NODES) return;
  new Layout()
    .nodes(nodes)
    .links(links)
    .linkDistance(PITCH)
    .constraints(constraints)
    .handleDisconnected(false)
    .avoidOverlaps(true)
    .start(0, 8, 14, 0, false, false);
  for (const [id, index] of indices) {
    const { x, y } = nodes[index];
    if (Number.isFinite(x) && Number.isFinite(y)) Object.assign(poses.get(id)!, { x, y });
  }
}

/** 行只负责提供无碰撞初值。局部成环、扇出或跨层拥挤时主动留出第二维空间。 */
function splitByRelations(row: Block[], neighbors: Map<string, Set<string>>, poses: Map<string, NodePose>) {
  const byId = new Map(row.map(child => [child.id, child]));
  if (row.length < 3 || row.some(child => !poses.has(child.id))) return [row];
  const local = (child: Block) => [...neighbors.get(child.id)!].filter(id => byId.has(id));
  const hub = row.reduce((a, b) => (local(a).length >= local(b).length ? a : b));
  const group = local(hub);
  const long = row.some(child => local(child).some(id => Math.abs(byId.get(id)!.x - child.x) >= 2 * PITCH));
  const cyclic = row.reduce((n, child) => n + local(child).length, 0) >= 2 * row.length;
  const crowded = row.length >= 7 && row.some(child => neighbors.get(child.id)!.size >= 3);
  if (!long && !cyclic && !crowded && group.length < 3) return [row];
  // 可直接安放在主干左右的两个叶子不需要额外占用一整行。
  if (!cyclic && !crowded && group.length <= 2 && group.every(id => neighbors.get(id)!.size === 1)) {
    const rest = row.filter(child => !group.includes(child.id));
    for (const [i, id] of group.entries()) {
      const leaf = byId.get(id)!;
      leaf.x = hub.x + (i ? 1 : -1) * PITCH * 0.5;
      rest.push(leaf);
    }
    return [rest];
  }

  const sorted = [...row].sort((a, b) => a.y - b.y);
  return [sorted.slice(0, Math.ceil(sorted.length / 2)), sorted.slice(Math.ceil(sorted.length / 2))];
}

function wrapRow(children: Block[], width: number) {
  const rows: Block[][] = [];
  let capacity = 0;
  for (const child of children) {
    if (capacity < child.width) {
      rows.push([]);
      capacity = width;
    }
    rows.at(-1)!.push(child);
    capacity -= child.width + NODE_GAP;
  }
  return rows;
}
