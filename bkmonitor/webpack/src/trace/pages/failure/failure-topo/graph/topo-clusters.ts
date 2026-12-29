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
import { type NodePose, type Point, NODE_GAP } from './topo-geometry';

import type { RouteInput } from './topo-routing';

type Adjacency = Map<string, Set<string>>;
type Block = Point & { height: number; id: string; width: number };

/** 只写回真实子项的位置，虚拟分区不进入 G6，不改变任何父子关系。 */
export function packClusters(
  children: Block[],
  poses: Map<string, NodePose>,
  neighbors: Adjacency,
  edges: RouteInput[],
  available: number,
  pressure: Map<string, number>
) {
  const ids = new Set(children.map(n => n.id));
  const local: Adjacency = new Map();
  const outgoing: Adjacency = new Map();
  const external = new Map<string, NodePose[]>();
  for (const n of children) {
    const links = [...(neighbors.get(n.id) ?? [])];
    local.set(n.id, new Set(links.filter(id => ids.has(id))));
    outgoing.set(n.id, new Set());
    external.set(
      n.id,
      links.filter(id => !ids.has(id)).map(id => poses.get(id)!)
    );
  }
  for (const e of edges) {
    if (e.directed && local.get(e.source)?.has(e.target)) outgoing.get(e.source)!.add(e.target);
  }
  const blocks = components(children, local).map(group => {
    const x = group.reduce((s, n) => s + n.x, 0) / group.length;
    const load = Math.max(...group.map(n => pressure.get(n.id) ?? 0));
    const fan = group.some(n => local.get(n.id)!.size >= 3);
    const gap = group.length <= 3 ? NODE_GAP : NODE_GAP + Math.max(fan ? 24 : 0, Math.round(64 * load));
    const width = Math.max(...group.map(n => n.width));
    const above = Math.max(...group.map(n => poses.get(n.id)?.box.T ?? n.height / 2));
    const below = Math.max(...group.map(n => poses.get(n.id)?.box.B ?? n.height / 2));
    const step = width + gap;
    const height = above + below + gap + (fan ? 16 : 8);
    const columns = Math.max(1, Math.floor((available + gap) / step));
    arrange(group, local, outgoing, external, columns);
    const minX = Math.min(...group.map(n => n.x));
    const minY = Math.min(...group.map(n => n.y));
    const w = (Math.max(...group.map(n => n.x)) - minX) * step + width;
    const h = (Math.max(...group.map(n => n.y)) - minY) * height + above + below;
    for (const n of group) {
      n.x = (n.x - minX) * step + width / 2;
      n.y = (n.y - minY) * height + above;
    }
    return { group, x, w, h };
  });
  // 先放完整关系簇，再将独立节点放入已有行的剩余空间。
  blocks.sort((a, b) => Number(a.group.length === 1) - Number(b.group.length === 1) || a.x - b.x);
  const shelves: Array<{ blocks: typeof blocks; height: number; width: number }> = [];
  for (const block of blocks) {
    let shelf = shelves.find(s => s.width + NODE_GAP + block.w <= available);
    if (!shelf) {
      shelf = { blocks: [], height: 0, width: 0 };
      shelves.push(shelf);
    }
    shelf.width += (shelf.blocks.length ? NODE_GAP : 0) + block.w;
    shelf.height = Math.max(shelf.height, block.h);
    shelf.blocks.push(block);
  }
  let top = 0;
  for (const shelf of shelves) {
    let left = -shelf.width / 2;
    for (const block of shelf.blocks) {
      for (const n of block.group) {
        n.x += left;
        n.y += top + (shelf.height - block.h) / 2;
      }
      left += block.w + NODE_GAP;
    }
    top += shelf.height + NODE_GAP;
  }
  return { width: Math.max(...shelves.map(s => s.width)), height: top - NODE_GAP };
}

/** 两个中心至少有三个共同邻居才形成可展开的通道。只对实际存在的两跳关系计数。 */
export function sharedChannels(neighbors: Adjacency) {
  const channels: Array<{ a: string; b: string; middle: string[] }> = [];
  const visited = new Set<string>();
  for (const [a, links] of neighbors) {
    visited.add(a);
    if (links.size < 3) continue;
    const common = new Map<string, string[]>();
    for (const id of links) {
      for (const b of neighbors.get(id)!) {
        if (visited.has(b) || links.has(b) || neighbors.get(b)!.size < 3) continue;
        if (!common.has(b)) common.set(b, []);
        common.get(b)!.push(id);
      }
    }
    for (const [b, middle] of common) if (middle.length >= 3) channels.push({ a, b, middle });
  }
  return channels;
}

function arrange(
  group: Block[],
  local: Adjacency,
  outgoing: Adjacency,
  external: Map<string, NodePose[]>,
  columns: number
) {
  const degree = (n: Block) => local.get(n.id)!.size;
  const hub = group.reduce((a, b) => (degree(a) >= degree(b) ? a : b));
  const byId = new Map(group.map(n => [n.id, n]));
  const rows = (list: Block[][], snake = false) => {
    let y = 0;
    for (const row of list) {
      for (let i = 0; i < row.length; i += columns) {
        const cells = row.slice(i, i + columns);
        for (const [j, node] of cells.entries()) {
          node.x = snake && y % 2 ? Math.min(columns, row.length) - 1 - j : j - (snake ? 0 : (cells.length - 1) / 2);
          node.y = y;
        }
        y++;
      }
    }
  };
  const rank = directedRanks(group, outgoing);
  // 有向菱形在去掉方向后也会成为环。先识别分叉和汇聚，只有连续传播链可以折返排布。
  const branching =
    rank &&
    group.some(n => {
      const links = [...local.get(n.id)!];
      return outgoing.get(n.id)!.size > 1 || links.filter(id => outgoing.get(id)!.has(n.id)).length > 1;
    });
  if (degree(hub) <= 2 && !branching) {
    const ends = group.filter(n => degree(n) === 1);
    const start = ends.find(n => outgoing.get(n.id)!.size) ?? ends[0] ?? group[0];
    const chain = [start];
    const seen = new Set([start.id]);
    for (const node of chain) {
      const next = [...local.get(node.id)!].find(id => !seen.has(id));
      if (next === undefined) break;
      seen.add(next);
      chain.push(byId.get(next)!);
    }
    if (!ends.length && chain.length >= 3 && orbit(chain, undefined, columns)) return;
    rows([chain], true);
    return;
  }

  const spokes = [...local.get(hub.id)!].map(id => byId.get(id)!);
  const shared = new Map<Block | NodePose, Block[]>();
  for (const spoke of spokes) {
    const adjacent = [...local.get(spoke.id)!].map(id => byId.get(id)!);
    for (const other of [...adjacent, ...external.get(spoke.id)!]) {
      if (other === hub || local.get(hub.id)!.has(other.id)) continue;
      if (!shared.has(other)) shared.set(other, []);
      shared.get(other)!.push(spoke);
    }
  }
  const pair = [...shared].sort((a, b) => b[1].length - a[1].length)[0];
  if (pair && pair[1].length >= 3 && pair[1].length >= group.length - 2 && (!rank || !byId.has(pair[0].id))) {
    const [anchor, common] = pair;
    const outside = !byId.has(anchor.id);
    const reverse = outside ? anchor.y < hub.y : (rank?.get(anchor.id) ?? 1) < (rank?.get(hub.id) ?? 0);
    const middle = new Set(common);
    const near = group.filter(n => n !== anchor && !middle.has(n));
    const bands = [near, common.sort((a, b) => a.x - b.x)];
    if (!outside) bands.push([byId.get(anchor.id)!]);
    rows(reverse ? bands.reverse() : bands);
    return;
  }
  if (
    (!rank || spokes.length > 2 * columns) &&
    spokes.length === group.length - 1 &&
    spokes.every(n => degree(n) === 1)
  ) {
    if (orbit(spokes, hub, columns)) return;
    const part = Math.ceil(spokes.length / 2);
    rows([spokes.slice(0, part), [hub], spokes.slice(part)]);
    return;
  }
  // DAG 使用最长路分层。无方向树沿中心展开，稠密有环图保留 WebCola 的二维相对次序。
  const tree = group.reduce((sum, n) => sum + degree(n), 0) === 2 * (group.length - 1);
  if (!rank && !tree) {
    const sorted = [...group].sort((a, b) => a.y - b.y);
    const width = Math.min(columns, Math.ceil(Math.sqrt(group.length)));
    const bands: Block[][] = [];
    for (let i = 0; i < sorted.length; i += width) bands.push(sorted.slice(i, i + width).sort((a, b) => a.x - b.x));
    rows(bands);
    return;
  }
  const levels = rank ?? new Map([[hub.id, 0]]);
  if (!rank) {
    for (const [id, depth] of levels) {
      for (const next of local.get(id)!) if (!levels.has(next)) levels.set(next, depth + 1);
    }
  }
  const bands: Block[][] = [];
  for (const n of group) {
    const level = levels.get(n.id);
    if (level == null) continue;
    if (!bands[level]) bands[level] = [];
    bands[level].push(n);
  }
  for (const [i, band] of bands.entries()) {
    const center = (n: Block) => {
      const prev = [...local.get(n.id)!].filter(id => levels.get(id)! < i);
      return prev.length ? prev.reduce((s, id) => s + byId.get(id)!.x, 0) / prev.length : n.x;
    };
    band.sort((a, b) => center(a) - center(b));
    for (const [j, n] of band.entries()) n.x = j;
  }
  rows(bands);
}

/** 无向连通性决定分区，有向关系只决定区内的传播顺序。跨框关系只提供方向及外部锚点。 */
function components(children: Block[], local: Adjacency) {
  const remaining = new Map(children.map(c => [c.id, c]));
  const groups: Block[][] = [];
  for (const child of children) {
    if (!remaining.delete(child.id)) continue;
    const group = [child];
    for (const member of group) {
      for (const id of local.get(member.id)!) {
        const next = remaining.get(id);
        if (!next) continue;
        group.push(next);
        remaining.delete(id);
      }
    }
    groups.push(group);
  }
  return groups;
}

function directedRanks(group: Block[], outgoing: Adjacency) {
  const incoming = new Map(group.map(n => [n.id, 0]));
  const rank = new Map(group.map(n => [n.id, 0]));
  for (const node of group) {
    for (const id of outgoing.get(node.id)!) incoming.set(id, incoming.get(id)! + 1);
  }
  const pending = group.filter(node => !incoming.get(node.id)).map(n => n.id);
  for (const id of pending) {
    for (const next of outgoing.get(id)!) {
      rank.set(next, Math.max(rank.get(next)!, rank.get(id)! + 1));
      incoming.set(next, incoming.get(next)! - 1);
      if (!incoming.get(next)) pending.push(next);
    }
  }
  return pending.length === group.length && Math.max(...rank.values()) > 0 ? rank : null;
}

/** 在归一化坐标中计算最小安全半径，任意两项至少有一个方向相隔一个完整单元。 */
function orbit(rim: Block[], center: Block | undefined, columns: number) {
  if (rim.length > 24) return false;
  const points = rim.map((_, i) => {
    const angle = (i * 2 * Math.PI) / rim.length;
    return { x: Math.cos(angle), y: Math.sin(angle) };
  });
  if (center) points.push({ x: 0, y: 0 });
  let radius = 0;
  for (const [i, a] of points.entries()) {
    for (const b of points.slice(i + 1)) {
      radius = Math.max(radius, 1.001 / Math.max(Math.abs(a.x - b.x), Math.abs(a.y - b.y)));
    }
  }
  if (radius * 2 > columns - 1 + 0.01) return false;
  for (const [i, node] of (center ? [...rim, center] : rim).entries()) {
    node.x = points[i].x * radius;
    node.y = points[i].y * radius;
  }
  return true;
}
