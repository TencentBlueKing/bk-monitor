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
import { isDirectedEdge } from '../edge-relation';
import { topologyEdgeId } from '../snapshot-analysis';
import { layoutInParents } from './cola-layout';
import {
  type ComboBox,
  type HierarchyIndex,
  type NodePose,
  buildHierarchy,
  comboOuterRect,
  containsRect,
  nodeBoundsFromPose,
  siblingOverlapCount,
} from './topo-geometry';
import { type EdgeRoute, rerouteMovedEdges, spreadExits } from './topo-routing';
import { frameEdges, frameNodes } from './topology-history';

import type { DiffItem } from '../types/g6';
import type { IEdge, ITopoCombo, ITopoData, ITopoNode } from '../types/topo';

let subCombosMap: Record<string, number> = {};

const setSubCombosMap = (val: any) => {
  subCombosMap = val;
};

const filterSubCombo = id => id != null && id !== '' && (subCombosMap[id] ?? 0) > 0;

const getRootCombos = data => {
  return (data.combos?.filter(combo => !combo.parentId) ?? []).map(combo =>
    Object.assign(combo, {
      isRoot: true,
    })
  );
};

const getComboId = (str: string) => {
  return str ? `ComboId_${str}` : null;
};

const getSubComboCountMap = (nodes: any[]) => {
  return nodes.reduce((map, node) => Object.assign(map, { [node.subComboId]: (map[node.subComboId] ?? 0) + 1 }), {});
};

const resolveSumbCombos = (sub_combos: ITopoCombo[]) => {
  const filterCombos = (sub_combos ?? []).filter(combo => filterSubCombo(combo.id));
  const ids = new Set(filterCombos.map(combo => combo.id));
  return Array.from(ids).map(id => {
    const combo = filterCombos.find(combo => combo.id === id);
    const { comboId, label, dataType, dimensions } = combo;

    return {
      ...combo,
      parentId: comboId,
      id,
      type: 'rect',
      label,
      dataType,
      dimensions,
      style: {
        cursor: 'grab',
        fill: '#34383d',
        radius: 6,
        stroke: '#4E4F52',
        opacity: 0.4,
      },
      labelCfg: {
        style: {
          fill: '#979BA5',
          fontSize: 12,
        },
      },
    };
  });
};

const getTopoRawData = (combos, edges, nodes) => {
  const getNodeComboId = node => {
    return filterSubCombo(node.subComboId) ? `${node.subComboId}` : `${node.comboId}`;
  };

  return {
    combos: combos.map(combo => ({ ...combo, id: combo.id.toString() })),
    edges: edges.map(edge => ({
      ...edge,
      id: topologyEdgeId(edge),
    })),
    nodes: nodes.map(node => ({
      ...node,
      id: `${node.id}`,
      originComboId: node.originComboId ?? node.comboId,
      comboId: getNodeComboId(node),
    })),
  };
};

/** 最后一轮局部换位可能使整组偏向一侧。所有泳道共用同一个平移量，保留跨框对齐。 */
function centerContent(poses: Map<string, NodePose>, combos: Map<string, ComboBox>) {
  let left = Infinity;
  let right = -Infinity;
  let min = -Infinity;
  let max = Infinity;
  for (const node of poses.values()) {
    left = Math.min(left, node.bounds.left);
    right = Math.max(right, node.bounds.right);
  }
  if (!poses.size) return false;
  const limit = (parent: ComboBox, start: number, end: number) => {
    if (parent.parentId) return;
    min = Math.max(min, parent.inner.left - start);
    max = Math.min(max, parent.inner.right - end);
  };
  for (const node of poses.values()) limit(combos.get(node.parentId)!, node.bounds.left, node.bounds.right);
  for (const box of combos.values()) {
    if (box.parentId) limit(combos.get(box.parentId)!, box.left, box.left + box.width);
  }
  const root = [...combos.values()].find(box => !box.parentId)!;
  const dx = Math.max(min, Math.min(max, root.left + (root.width - left - right) / 2));
  if (Math.abs(dx) < 0.5) return false;
  for (const node of poses.values()) {
    node.x += dx;
    node.bounds = nodeBoundsFromPose(node.x, node.y, node.box);
  }
  for (const box of combos.values()) {
    if (!box.parentId) continue;
    box.left += dx;
    for (const rect of [box.inner, box.title]) {
      rect.left += dx;
      rect.right += dx;
    }
  }
  return true;
}

function validateGeometry(hierarchy: HierarchyIndex, poses: Map<string, NodePose>, combos: Map<string, ComboBox>) {
  for (const pose of poses.values()) {
    let parentId: null | string = pose.parentId;
    while (parentId) {
      const parent = combos.get(parentId);
      if (!parent || !containsRect(parent.inner, pose.bounds)) throw new Error('TOPO_LAYOUT_INVALID');
      parentId = parent.parentId;
    }
  }
  for (const combo of combos.values()) {
    if (!combo.parentId) continue;
    const parent = combos.get(combo.parentId);
    if (!parent || !containsRect(parent.inner, comboOuterRect(combo))) throw new Error('TOPO_LAYOUT_INVALID');
  }
  const items = [
    ...[...poses.values()].map(pose => ({ id: pose.id, parentId: pose.parentId, rect: pose.bounds })),
    ...[...combos.values()].map(combo => ({ id: combo.id, parentId: combo.parentId, rect: comboOuterRect(combo) })),
  ];
  if (siblingOverlapCount(items) > 0) throw new Error('TOPO_LAYOUT_INVALID');
  const roots = hierarchy.rootIds.map(id => combos.get(id)).filter(Boolean) as ComboBox[];
  for (let i = 1; i < roots.length; i++) {
    if (roots[i].top + 0.5 < roots[i - 1].top + roots[i - 1].height) throw new Error('TOPO_LAYOUT_INVALID');
  }
}

function writeBack(
  data: { combos: ITopoCombo[]; edges: IEdge[]; nodes: ITopoNode[] },
  poses: Map<string, NodePose>,
  combos: Map<string, ComboBox>,
  routes: Map<string, EdgeRoute>
) {
  const fills = new Map(data.combos.map(combo => [String(combo.id), combo.style?.fill]));
  for (const node of data.nodes ?? []) {
    const pose = poses.get(String(node.id));
    if (!pose) continue;
    Object.assign(node, {
      bounds: pose.bounds,
      comboId: pose.parentId,
      height: pose.box.height,
      labelBackground: fills.get(pose.parentId),
      layoutBox: pose.box,
      width: pose.box.width,
      x: pose.x,
      y: pose.y,
    });
  }
  for (const combo of data.combos ?? []) {
    const box = combos.get(String(combo.id));
    if (!box) continue;
    Object.assign(combo, {
      fixSize: [box.width, box.height],
      height: box.height,
      // 外框尺寸已包含标题和内边距，禁用 G6 额外的默认 padding。
      padding: [0, 0, 0, 0],
      size: [box.width, box.height],
      width: box.width,
      x: box.left + box.width / 2,
      y: box.top + box.height / 2,
    });
  }
  for (const edge of data.edges ?? []) {
    const route = routes.get(topologyEdgeId(edge));
    if (!route) continue;
    Object.assign(edge, {
      controlPoints: route.path ? [] : route.points.slice(1, -1),
      routePath: route.path,
      routePoints: route.points,
      sourceSide: route.sourceSide,
      targetSide: route.targetSide,
    });
  }
}

const layoutTopology = async (data: ITopoData, canvasWidth = 0, center = false) => {
  const hierarchy = buildHierarchy(data);
  const edges = (data.edges ?? []).map(edge => ({
    directed: isDirectedEdge(edge),
    id: topologyEdgeId(edge),
    source: String(edge.source),
    target: String(edge.target),
  }));
  const { poses, combos, layouted, routes } = layoutInParents(hierarchy, edges, canvasWidth);
  let paths = routes;
  if (center && centerContent(poses, combos)) {
    paths = rerouteMovedEdges(edges, poses, combos, new Set());
    spreadExits(edges, poses, combos, paths);
  }
  validateGeometry(hierarchy, poses, combos);
  writeBack(data, poses, combos, paths);
  return { data, layouted };
};

/** G6 始终创建历史全集；最新帧仅提供另一套几何，不从图实例删除历史节点。 */
async function layoutTimeline(data: ITopoData, width: number, frames: DiffItem[]) {
  const frame = frames.at(-1);
  const current = frame && frameNodes(frame);
  const visible = data.nodes.filter(node => {
    const state = current ? current.get(node.id) : node;
    return state && !state.is_deleted;
  });
  const ids = new Set(visible.map(node => String(node.id)));
  const links = frame && new Set(frameEdges(frame).map(topologyEdgeId));
  const edges = data.edges.filter(
    edge =>
      ids.has(String(edge.source)) &&
      ids.has(String(edge.target)) &&
      (links ? links.has(topologyEdgeId(edge)) : !edge.is_deleted)
  );
  const parents = new Map(data.combos.map(box => [String(box.id), box.parentId]));
  const occupied = new Set<string>();
  for (const node of visible) {
    let id = String(node.subComboId || node.comboId);
    while (parents.has(id) && !occupied.has(id)) {
      occupied.add(id);
      id = String(parents.get(id));
    }
  }
  const same =
    visible.length === data.nodes.length && edges.length === data.edges.length && occupied.size === data.combos.length;
  const history = await layoutTopology(data, width, same);
  if (!visible.length || (same && frames.length < 2)) return history;
  const latest = {
    combos: data.combos.filter(box => occupied.has(String(box.id))).map(box => ({ ...box })),
    nodes: visible.map(node => ({ ...node })),
    edges: edges.map(edge => ({ ...edge })),
  };
  if (!same) await layoutTopology(latest, width, true);
  return { ...history, latestLayout: latest };
}

export default {
  getComboId,
  getRootCombos,
  getSubComboCountMap,
  getTopoRawData,
  layoutTimeline,
  layoutTopology,
  resolveSumbCombos,
  setSubCombosMap,
};
