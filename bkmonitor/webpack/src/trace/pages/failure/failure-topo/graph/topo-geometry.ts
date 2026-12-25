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
 * @file 故障拓扑几何契约
 * @description 统一父子归属、节点可见包围盒、容器内框和同级碰撞判定
 */

import { checkIsRoot } from '../../utils';
import { measureTopoText, TOPO_NODE_FONT, truncateText } from '../utils';

import type { ITopoCombo, ITopoNode } from '../types/topo';

export type ComboBox = {
  height: number;
  id: string;
  inner: Rect;
  left: number;
  parentId: null | string;
  title: Rect;
  top: number;
  width: number;
};

export type HierarchyIndex = {
  childrenById: Map<string, string[]>;
  comboById: Map<string, ITopoCombo>;
  laneIndex: Map<string, number>;
  nodeById: Map<string, ITopoNode>;
  parentById: Map<string, null | string>;
  rootIds: string[];
};

export type NodeBox = {
  B: number;
  height: number;
  L: number;
  labels: Rect[];
  local: Rect;
  /** 只影响非关联边的软代价，不参与父容器边界或节点碰撞。 */
  protection?: number;
  R: number;
  showRoot: boolean;
  T: number;
  width: number;
};

export type NodePose = {
  bounds: Rect;
  box: NodeBox;
  id: string;
  parentId: string;
  x: number;
  y: number;
};

export type Point = { x: number; y: number };

export type Rect = { bottom: number; left: number; right: number; top: number };

export type Side = 'bottom' | 'left' | 'right' | 'top';

export const NODE_GAP = 24;
export const CHANNEL_GAP = 48;
// 预留线宽及曲线离散误差，角标和高亮环不扩大避障半径。
export const ROUTE_CLEARANCE = 2;
export const ROOT_PADDING = { bottom: 24, left: 24, right: 24, top: 48 };
export const SUB_PADDING = { bottom: 16, left: 16, right: 16, top: 36 };
export const EMPTY_COMBO_SIZE = { height: 88, width: 160 };
export const GEOMETRY_KEYS = [
  'bounds',
  'controlPoints',
  'fixSize',
  'height',
  'labelBackground',
  'layoutBox',
  'routePath',
  'routePoints',
  'size',
  'sourceSide',
  'targetSide',
  'width',
  'x',
  'y',
] as const;

const TEXT_MAX_WIDTH = 80;

export function ancestorIds(id: string, parentById: Map<string, null | string>): string[] {
  const ids: string[] = [];
  let current = parentById.get(id);
  const seen = new Set<string>();
  while (current) {
    if (seen.has(current)) break;
    seen.add(current);
    ids.push(current);
    current = parentById.get(current);
  }
  return ids;
}

/** 归一化 ID 后建立父子索引；子容器缺失或归属冲突视为无效拓扑 */
export function buildHierarchy(data: { combos?: ITopoCombo[]; nodes?: ITopoNode[] }): HierarchyIndex {
  const combos = data.combos ?? [];
  const nodes = data.nodes ?? [];
  const comboById = new Map(combos.map(combo => [comboIdOf(combo.id), combo]));
  const nodeById = new Map(nodes.map(node => [comboIdOf(node.id), node]));
  const parentById = new Map<string, null | string>();
  const childrenById = new Map<string, string[]>();
  const rootIds: string[] = [];

  const addChild = (parentId: null | string, childId: string) => {
    const key = parentId ?? '';
    if (!childrenById.has(key)) childrenById.set(key, []);
    childrenById.get(key)!.push(childId);
  };

  for (const combo of combos) {
    const id = comboIdOf(combo.id);
    const parentId = combo.parentId ? comboIdOf(combo.parentId) : null;
    if (parentId && !comboById.has(parentId)) throw new Error('INVALID_TOPOLOGY_HISTORY');
    parentById.set(id, parentId);
    if (!parentId) rootIds.push(id);
    addChild(parentId, id);
  }

  for (const node of nodes) {
    const id = comboIdOf(node.id);
    if (nodeById.has(id) && parentById.has(id)) throw new Error('INVALID_TOPOLOGY_HISTORY');
    let parentId = '';
    if (hasSubCombo(node, comboById)) {
      parentId = comboIdOf(node.subComboId);
      const sub = comboById.get(parentId);
      const rootId = comboIdOf(node.originComboId || node.comboId);
      if (sub?.parentId && rootId && comboIdOf(sub.parentId) !== rootId && comboIdOf(node.comboId) !== parentId) {
        throw new Error('INVALID_TOPOLOGY_HISTORY');
      }
    } else if (node.subComboId && comboById.has(comboIdOf(node.subComboId))) {
      throw new Error('INVALID_TOPOLOGY_HISTORY');
    } else {
      parentId = comboIdOf(node.comboId);
    }
    if (!parentId || !comboById.has(parentId)) throw new Error('INVALID_TOPOLOGY_HISTORY');
    parentById.set(id, parentId);
    addChild(parentId, id);
  }

  for (const id of parentById.keys()) {
    const seen = new Set<string>();
    let current: null | string | undefined = id;
    while (current) {
      if (seen.has(current)) throw new Error('INVALID_TOPOLOGY_HISTORY');
      seen.add(current);
      current = parentById.get(current);
    }
  }

  const laneIndex = new Map(rootIds.map((id, index) => [id, index]));
  return { childrenById, comboById, laneIndex, nodeById, parentById, rootIds };
}

export function comboOuterRect(combo: ComboBox): Rect {
  return {
    bottom: combo.top + combo.height,
    left: combo.left,
    right: combo.left + combo.width,
    top: combo.top,
  };
}

export function comboPadding(combo: ITopoCombo) {
  return combo.parentId ? SUB_PADDING : ROOT_PADDING;
}

export function containsRect(outer: Rect, inner: Rect, epsilon = 0.5): boolean {
  return (
    inner.left >= outer.left - epsilon &&
    inner.right <= outer.right + epsilon &&
    inner.top >= outer.top - epsilon &&
    inner.bottom <= outer.bottom + epsilon
  );
}

export function expandRect(rect: Rect, padding: number): Rect {
  return {
    bottom: rect.bottom + padding,
    left: rect.left - padding,
    right: rect.right + padding,
    top: rect.top - padding,
  };
}

export function lowestCommonAncestor(
  sourceId: string,
  targetId: string,
  parentById: Map<string, null | string>
): null | string {
  const sourceChain = [sourceId, ...ancestorIds(sourceId, parentById)];
  const targetSet = new Set([targetId, ...ancestorIds(targetId, parentById)]);
  return sourceChain.find(id => targetSet.has(id)) ?? null;
}

/** 以圆心为原点，合并交互框、高亮环、文字、根因标签和角标 */
export function measureNodeBox(node: ITopoNode): NodeBox {
  const showRoot = isRootNode(node);
  const isAggregated = (node.aggregated_nodes?.length ?? 0) > 0;
  const nodeRadius = showRoot ? 28 : 22;
  const labels: Rect[] = [];
  const addLabel = (width: number, y: number) => {
    if (width) labels.push({ left: -width / 2, right: width / 2, top: y - 8, bottom: y + 8 });
  };
  let minX = showRoot ? -36 : -28;
  let minY = showRoot ? -36 : -32;
  let maxX = showRoot ? 36 : 28;
  let maxY = showRoot ? 84 : isAggregated ? 56 : 76;

  const ring = nodeRadius + 8;
  minX = Math.min(minX, -ring);
  minY = Math.min(minY, -ring);
  maxX = Math.max(maxX, ring);
  maxY = Math.max(maxY, ring);

  const typeText = node.entity?.properties?.entity_show_type || node.entity?.entity_type || '';
  const typeWidth = truncatedWidth(String(typeText));
  addLabel(typeWidth, showRoot ? 54 : 44);
  minX = Math.min(minX, -typeWidth / 2);
  maxX = Math.max(maxX, typeWidth / 2);
  maxY = Math.max(maxY, (showRoot ? 54 : 44) + 8);

  if (!isAggregated) {
    const nameWidth = truncatedWidth(String(node.entity?.entity_name || ''));
    addLabel(nameWidth, showRoot ? 74 : 64);
    minX = Math.min(minX, -nameWidth / 2);
    maxX = Math.max(maxX, nameWidth / 2);
    maxY = Math.max(maxY, (showRoot ? 74 : 64) + 8);
  } else if (!showRoot) {
    const halfWidth = Math.max(10, String(node.aggregated_nodes.length + 1).length * 4 + 4);
    minX = Math.min(minX, -halfWidth);
    maxX = Math.max(maxX, halfWidth);
    maxY = Math.max(maxY, nodeRadius + 10);
  }

  if (showRoot) {
    const rootLabel = truncateTextSafe(windowI18n('根因'));
    const tagWidth = Math.max(40, measureTextWidth(rootLabel, 14, 500) + 12);
    minX = Math.min(minX, -tagWidth / 2);
    maxX = Math.max(maxX, tagWidth / 2);
    maxY = Math.max(maxY, 40);
  }

  const badgeOffset = (showRoot ? 28 : 22) - 2;
  maxX = Math.max(maxX, badgeOffset + 10);
  minY = Math.min(minY, -badgeOffset - 10);

  const local = { bottom: maxY, left: minX, right: maxX, top: minY };
  return {
    B: maxY,
    L: -minX,
    R: maxX,
    T: -minY,
    height: maxY - minY,
    labels,
    local,
    showRoot,
    width: maxX - minX,
  };
}

export function nodeBoundsFromPose(x: number, y: number, box: NodeBox): Rect {
  return { bottom: y + box.B, left: x - box.L, right: x + box.R, top: y - box.T };
}

export function preserveTopoGeometry<T extends Record<string, any>>(previous: T, next: Record<string, any>): T {
  const kept: Record<string, any> = {};
  for (const key of GEOMETRY_KEYS) {
    if (previous?.[key] !== undefined) kept[key] = previous[key];
  }
  const merged: T = { ...next, ...kept };
  return merged;
}

export function rectsOverlap(a: Rect, b: Rect): boolean {
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}

export function segmentDistanceSquared(a: Point, b: Point, center: Point) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const t = Math.min(1, Math.max(0, ((center.x - a.x) * dx + (center.y - a.y) * dy) / (dx * dx + dy * dy || 1)));
  return (a.x + t * dx - center.x) ** 2 + (a.y + t * dy - center.y) ** 2;
}

export function siblingOverlapCount(rects: { id: string; parentId: null | string; rect: Rect }[]): number {
  let count = 0;
  for (let i = 0; i < rects.length; i++) {
    for (let j = i + 1; j < rects.length; j++) {
      if (rects[i].parentId !== rects[j].parentId) continue;
      if (rectsOverlap(rects[i].rect, rects[j].rect)) count += 1;
    }
  }
  return count;
}

export function titleBand(combo: ComboBox): Rect {
  return combo.title;
}

export function unionRect(a: Rect, b: Rect): Rect {
  return {
    bottom: Math.max(a.bottom, b.bottom),
    left: Math.min(a.left, b.left),
    right: Math.max(a.right, b.right),
    top: Math.min(a.top, b.top),
  };
}

function comboIdOf(value: unknown): string {
  return value == null ? '' : String(value);
}

function hasSubCombo(node: ITopoNode, comboById: Map<string, ITopoCombo>): boolean {
  const subId = comboIdOf(node.subComboId);
  return Boolean(subId && comboById.has(subId) && comboById.get(subId)?.parentId);
}

function isRootNode(node: ITopoNode): boolean {
  return Boolean(node?.is_feedback_root || node?.entity?.is_feedback_root || checkIsRoot(node?.entity));
}

function measureTextWidth(text: string, fontSize = 12, fontWeight: number | string = 400): number {
  try {
    if (typeof document !== 'undefined') return measureTopoText(text, fontSize, fontWeight);
  } catch {
    // Node 测试环境没有 Canvas，退回等宽估计
  }
  return (text || '').length * fontSize * 0.6;
}

function truncatedWidth(text: string, maxWidth = TEXT_MAX_WIDTH): number {
  const raw = text || '';
  const width = measureTextWidth(raw);
  if (width <= maxWidth) return width;
  // createTruncateByTextWidth 在截断后的文本之外追加三个点。
  return maxWidth + measureTextWidth('...');
}

function truncateTextSafe(text: string): string {
  try {
    if (typeof document !== 'undefined') return truncateText(text, 80, 14, TOPO_NODE_FONT);
  } catch {
    // ignore
  }
  return text;
}

function windowI18n(key: string): string {
  try {
    return (globalThis as any).window?.i18n?.t?.(key) || key;
  } catch {
    return key;
  }
}
