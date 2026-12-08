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
import { computed, onScopeDispose, shallowRef, watch } from 'vue';

import { CHAT_Z_INDEX } from '@blueking/chat-x';

export type ResizeEdge = 'bottom' | 'bottom-left' | 'bottom-right' | 'left' | 'right';

interface Rect {
  height: number;
  left: number;
  top: number;
  width: number;
}

const DEFAULT_WIDTH = 416;
const DEFAULT_TOP = 56;
const MIN_WIDTH = 360;
const MIN_HEIGHT = 420;
/** 拖动时至少保留在视口内的高度 */
const MIN_VISIBLE = 48;
/** 内嵌时给告警详情内容至少保留的宽度 */
const DOCK_CONTENT_MIN_WIDTH = 400;

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), Math.max(min, max));

const fitViewport = ({ left, top, width, height }: Rect): Rect => {
  const nextWidth = clamp(width, MIN_WIDTH, window.innerWidth);
  const nextHeight = clamp(height, MIN_HEIGHT, window.innerHeight);
  return {
    height: nextHeight,
    left: clamp(left, 0, window.innerWidth - nextWidth),
    top: clamp(top, 0, window.innerHeight - MIN_VISIBLE),
    width: nextWidth,
  };
};

const defaultRect = () =>
  fitViewport({
    height: window.innerHeight - DEFAULT_TOP - 8,
    left: window.innerWidth - DEFAULT_WIDTH - 8,
    top: DEFAULT_TOP,
    width: DEFAULT_WIDTH,
  });

/** 占位节点所在的最高层级，跨 shadow root 向上查找 */
const getLayer = (element: Element) => {
  let layer = 0;
  let node: Element | null = element;
  while (node) {
    const zIndex = Number(window.getComputedStyle(node).zIndex);
    if (Number.isFinite(zIndex)) layer = Math.max(layer, zIndex);
    node = node.parentElement || (node.getRootNode() as ShadowRoot).host || null;
  }
  return layer;
};

const trackPointer = (event: PointerEvent, onMove: (dx: number, dy: number) => void) => {
  if (event.button !== 0) return;
  event.preventDefault();
  const { clientX, clientY } = event;
  const handleMove = (moveEvent: PointerEvent) => onMove(moveEvent.clientX - clientX, moveEvent.clientY - clientY);
  const handleUp = () => {
    window.removeEventListener('pointermove', handleMove);
    window.removeEventListener('pointerup', handleUp);
    window.removeEventListener('pointercancel', handleUp);
  };
  window.addEventListener('pointermove', handleMove);
  window.addEventListener('pointerup', handleUp);
  window.addEventListener('pointercancel', handleUp);
};

/** 小鲸窗口的位置：浮动时可拖动缩放，内嵌时贴合占位节点 */
export const useWindowFrame = () => {
  const floatRect = shallowRef<Rect>(defaultRect());
  const fullScreen = shallowRef(false);
  const dockRect = shallowRef<null | Rect>(null);
  const dockLayer = shallowRef(0);
  const docked = shallowRef(false);
  /** 对话侧栏展开时窗口额外需要的宽度 */
  const asideWidth = shallowRef(0);
  /** 浮窗为侧栏加宽、左移的量，收起时还原 */
  let asideExpansion: null | { shift: number; width: number } = null;
  let frame = 0;
  let layerTimer = 0;
  /** 当前停靠的占位节点 */
  let dockElement: HTMLElement | null = null;
  /** 用户拖出来的内嵌宽度，再次内嵌时沿用 */
  let dockWidth = 0;

  const stopFollow = () => {
    window.cancelAnimationFrame(frame);
    window.clearTimeout(layerTimer);
    docked.value = false;
    dockRect.value = null;
    dockElement = null;
  };

  /** 占位节点的宽度不超过容器减去详情内容的最小宽度 */
  const fitDockWidth = (element: HTMLElement, width: number) => {
    const containerWidth = element.parentElement?.clientWidth || window.innerWidth;
    return clamp(width, MIN_WIDTH, containerWidth - DOCK_CONTENT_MIN_WIDTH);
  };

  const applyDockWidth = (element: HTMLElement, width: number) => {
    element.style.flexBasis = `${fitDockWidth(element, width)}px`;
  };

  /** 逐帧贴合占位节点；节点被隐藏或随页面缓存暂时移出时窗口跟着隐藏，回来后继续贴合 */
  const follow = (element: HTMLElement) => {
    stopFollow();
    docked.value = true;
    dockElement = element;
    if (dockWidth) applyDockWidth(element, dockWidth);
    const updateLayer = () => {
      dockLayer.value = getLayer(element) + 1;
    };
    updateLayer();
    // 侧栏弹出动画结束后层级可能变化
    layerTimer = window.setTimeout(updateLayer, 400);
    const update = () => {
      const { left, top, width, height } = element.getBoundingClientRect();
      const previous = dockRect.value;
      if (previous?.left !== left || previous.top !== top || previous.width !== width || previous.height !== height) {
        dockRect.value = { height, left, top, width };
      }
      frame = window.requestAnimationFrame(update);
    };
    update();
  };

  const style = computed(() => {
    if (docked.value) {
      const rect = dockRect.value;
      if (!rect?.width || !rect.height) return { display: 'none' };
      // 侧栏展开时向左盖住告警详情内容，右边缘仍与占位节点对齐
      const left = Math.max(0, rect.left - asideWidth.value);
      return {
        height: `${rect.height}px`,
        left: `${left}px`,
        top: `${rect.top}px`,
        width: `${rect.left + rect.width - left}px`,
        zIndex: dockLayer.value,
      };
    }
    if (fullScreen.value) return { height: '100%', left: '0', top: '0', width: '100%', zIndex: CHAT_Z_INDEX };
    const { left, top, width, height } = floatRect.value;
    return {
      height: `${height}px`,
      left: `${left}px`,
      top: `${top}px`,
      width: `${width}px`,
      zIndex: CHAT_Z_INDEX,
    };
  });

  const startDrag = (event: PointerEvent) => {
    if (fullScreen.value || (event.target as Element).closest('button, input, [data-no-drag]')) return;
    const origin = floatRect.value;
    trackPointer(event, (dx, dy) => {
      floatRect.value = fitViewport({ ...origin, left: origin.left + dx, top: origin.top + dy });
    });
  };

  /** 内嵌时拖动左边缘：调整告警详情里占位节点的宽度，窗口随之贴合 */
  const startDockResize = (event: PointerEvent) => {
    const element = dockElement;
    if (!element) return;
    const originWidth = element.getBoundingClientRect().width;
    trackPointer(event, dx => {
      dockWidth = fitDockWidth(element, originWidth - dx);
      applyDockWidth(element, dockWidth);
    });
  };

  const startResize = (edge: ResizeEdge, event: PointerEvent) => {
    const origin = floatRect.value;
    const right = origin.left + origin.width;
    trackPointer(event, (dx, dy) => {
      const next = { ...origin };
      if (edge.includes('left')) {
        next.width = clamp(origin.width - dx, MIN_WIDTH, right);
        next.left = right - next.width;
      }
      if (edge.includes('right')) next.width = clamp(origin.width + dx, MIN_WIDTH, window.innerWidth - origin.left);
      if (edge.includes('bottom')) next.height = clamp(origin.height + dy, MIN_HEIGHT, window.innerHeight - origin.top);
      floatRect.value = next;
    });
  };

  /** 浮窗加宽以容纳侧栏，右侧放不下时向左移 */
  const widenFloat = () => {
    if (asideExpansion || !asideWidth.value) return;
    const origin = floatRect.value;
    const width = Math.min(origin.width + asideWidth.value, window.innerWidth);
    const left = clamp(origin.left, 0, window.innerWidth - width);
    asideExpansion = { shift: origin.left - left, width: width - origin.width };
    floatRect.value = { ...origin, left, width };
  };

  const expandAside = (width: number) => {
    if (asideWidth.value) return;
    asideWidth.value = width;
    // 全屏和内嵌不改浮窗尺寸，回到浮窗时再加宽
    if (!docked.value && !fullScreen.value) widenFloat();
  };

  const collapseAside = () => {
    if (!asideWidth.value) return;
    asideWidth.value = 0;
    const expansion = asideExpansion;
    asideExpansion = null;
    if (!expansion) return;
    const current = floatRect.value;
    floatRect.value = fitViewport({
      ...current,
      left: current.left + expansion.shift,
      width: current.width - expansion.width,
    });
  };

  watch(
    () => !docked.value && !fullScreen.value,
    floating => {
      if (floating) widenFloat();
    }
  );

  const handleViewportResize = () => {
    floatRect.value = fitViewport(floatRect.value);
  };
  window.addEventListener('resize', handleViewportResize);
  onScopeDispose(() => {
    stopFollow();
    window.removeEventListener('resize', handleViewportResize);
  });

  return {
    collapseAside,
    docked,
    expandAside,
    follow,
    startDockResize,
    fullScreen,
    startDrag,
    startResize,
    stopFollow,
    style,
  };
};
