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
 * @file 节点拖拽行为
 * @description 注册 drag-node-with-fixed-combo：节点/子 combo 拖拽且限制在父 combo 内
 */
import { type IG6GraphEvent, registerBehavior } from '@antv/g6';

import { stopFrameMotion } from '../frame-alignment';
import { comboOuterRect, nodeBoundsFromPose } from '../topo-geometry';
import { activeNodeDrags, createDragFrame } from './drag-frame';
import { createDragPreview } from './drag-preview';
import { collectCombos, collectDragEdges, collectPoses, refreshDragRoutes } from './drag-routing';

import type { DragBehaviorContext as DragNodeThis } from '../../types/g6';
import type { ITopoNode } from '../../types/topo';

export function registerDragNodeWithFixedCombo(): void {
  registerBehavior('drag-node-with-fixed-combo', {
    getEvents() {
      return {
        'combo:dragstart': 'onDragStart',
        'combo:drag': 'onDrag',
        'combo:dragend': 'onDragEnd',
        'node:dragstart': 'onDragStart',
        'node:drag': 'onDrag',
        'node:dragend': 'onDragEnd',
      };
    },
    onDragStart(this: DragNodeThis, e: IG6GraphEvent) {
      this.drag?.finish();
      stopFrameMotion(this.graph);
      this.drag = startDrag(this.graph, e);
    },
    onDrag(this: DragNodeThis, e: IG6GraphEvent) {
      this.drag?.move(e.x, e.y);
    },
    onDragEnd(this: DragNodeThis, e: IG6GraphEvent) {
      if (Number.isFinite(e?.x) && Number.isFinite(e?.y)) this.drag?.move(e.x, e.y);
      this.drag?.finish();
      this.drag = undefined;
    },
  });
}

function clamp(value: number, min: number, max: number) {
  return Math.min(max, Math.max(min, value));
}

function startDrag(graph: DragNodeThis['graph'], event: IG6GraphEvent): DragNodeThis['drag'] {
  const { item, x: startX, y: startY } = event;
  const id = item.getID();
  const model = item.getModel();
  const parentId = item.get('type') === 'combo' ? model.parentId : model.comboId;
  if (!parentId) return;
  const poses = collectPoses(graph);
  const combos = collectCombos(graph);
  const parent = combos.get(String(parentId));
  if (!parent || (!poses.has(id) && !combos.has(id))) return;
  const outer = comboOuterRect(parent);
  const bounds = poses.get(id)?.bounds ?? comboOuterRect(combos.get(id)!);
  const movedIds = new Set([id]);
  if (combos.has(id)) {
    for (const child of [...combos.values(), ...poses.values()]) {
      let parent = child.parentId;
      while (parent && parent !== id) parent = combos.get(parent)?.parentId;
      if (parent === id) movedIds.add(child.id);
    }
  }
  // G6 中子框与节点使用绝对坐标。缓存各自起点，同步平移一次，避免递归 updateItem 重复刷新关联边。
  const moved = [...movedIds].map(key => {
    const target = graph.findById(key);
    const { x, y } = target.getModel();
    return { target, pose: poses.get(key), x, y };
  });
  const links = collectDragEdges(graph, movedIds, poses);
  const { loops, incident } = links;
  const preview = createDragPreview(graph, [...loops.map(e => e.edge), ...moved.map(m => m.target)], incident, poses);
  let dx = 0;
  let dy = 0;
  let finished = false;
  const active = () => !graph.destroyed && !item.destroyed && graph.findById(id) === item;
  const frame = createDragFrame(graph, () => {
    if (!active()) return;
    for (const { pose, x, y } of moved) {
      if (!pose) continue;
      pose.x = x + dx;
      pose.y = y + dy;
    }
    preview.paint(dx, dy);
  });
  const finish = () => {
    if (finished) return;
    finished = true;
    activeNodeDrags.delete(graph);
    try {
      frame.finish();
      if ((!dx && !dy) || !active()) return;
      for (const { target, pose, x, y } of moved) {
        target.updatePosition({ x: x + dx, y: y + dy });
        if (pose) {
          pose.bounds = nodeBoundsFromPose(pose.x, pose.y, pose.box);
          (target.getModel() as ITopoNode).bounds = pose.bounds;
        }
      }
      refreshDragRoutes(graph, movedIds, poses, links, combos.has(id) ? collectCombos(graph) : combos);
      graph.emit('topo:positions-changed', { movedIds });
    } finally {
      preview.dispose();
    }
  };
  activeNodeDrags.set(graph, finish);
  return {
    move(nextX, nextY) {
      if (finished) return;
      // 手动移动只保留父框硬边界，不应用自动排版的内边距和兄弟碰撞投影。
      dx = clamp(nextX - startX, outer.left - bounds.left, outer.right - bounds.right);
      dy = clamp(nextY - startY, outer.top - bounds.top, outer.bottom - bounds.bottom);
      frame.request();
    },
    finish,
  };
}
