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
 * @file 画布拖拽行为
 * @description 注册 drag-canvas-move：根 combo 区域拖动画布，含边界留白与 combo label 位置同步
 */
import { type IG6GraphEvent, registerBehavior } from '@antv/g6';

import { createDragFrame } from './drag-frame';

import type { DragBehaviorContext } from '../../types/g6';

/** 增加画布离画布上下左右的留白区域 */
const GRAPH_DRAG_MARGIN = 100;

export function registerDragCanvasMove(): void {
  registerBehavior('drag-canvas-move', {
    getEvents() {
      return {
        mouseenter: 'onMouseEnter',
        mousedown: 'onMouseDown',
        mousemove: 'onMouseMove',
        mouseup: 'onMouseUp',
        mouseleave: 'onMouseLeave',
      };
    },
    onMouseEnter(this: DragBehaviorContext, e: IG6GraphEvent) {
      if (!this.drag && canPan(e)) this.graph.get('canvas').get('el').style.cursor = 'grab';
    },
    onMouseDown(this: DragBehaviorContext, e: IG6GraphEvent) {
      finishPan.call(this);
      if (!canPan(e)) return;
      const { graph } = this;
      const boxes = graph
        .getCombos()
        .filter(combo => combo.isVisible() && !combo.getModel().parentId)
        .map(combo => combo.getBBox());
      if (!boxes.length) return;
      const el = graph.get('canvas').get('el') as HTMLElement;
      el.style.cursor = 'grabbing';
      const left = Math.min(...boxes.map(b => b.x));
      const top = Math.min(...boxes.map(b => b.y));
      const right = Math.max(...boxes.map(b => b.x + b.width));
      const bottom = Math.max(...boxes.map(b => b.y + b.height));
      let dx = 0;
      let dy = 0;
      const frame = createDragFrame(graph, () => {
        const min = graph.getCanvasByPoint(left, top);
        const max = graph.getCanvasByPoint(right, bottom);
        const limit = (delta: number, start: number, end: number, size: number) =>
          delta > 0
            ? Math.min(delta, Math.max(0, GRAPH_DRAG_MARGIN - start))
            : Math.max(delta, Math.min(0, size - GRAPH_DRAG_MARGIN - end));
        const x = limit(dx, min.x, max.x, graph.getWidth());
        const y = limit(dy, min.y, max.y, graph.getHeight() + 20);
        dx = 0;
        dy = 0;
        if (x || y) graph.translate(x, y);
      });
      this.drag = {
        move(x, y) {
          dx += x;
          dy += y;
          frame.request();
        },
        finish() {
          el.style.cursor = 'grab';
          frame.finish();
        },
      };
    },
    onMouseMove(this: DragBehaviorContext, e: IG6GraphEvent) {
      if (!this.drag) return;
      const { movementX, movementY } = e.originalEvent as MouseEvent;
      this.drag.move(movementX, movementY);
    },
    onMouseUp: finishPan,
    onMouseLeave: finishPan,
  });
}

function canPan(e: IG6GraphEvent) {
  const type = e.item?.getType();
  return type !== 'node' && type !== 'edge' && !(type === 'combo' && e.item.getModel().parentId);
}

function finishPan(this: DragBehaviorContext) {
  this.drag?.finish();
  this.drag = undefined;
}
