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

import { usePointerDrag } from './use-pointer-drag';

import type { AiWhaleFrameEvent, AiWhaleRect as Rect } from 'monitor-pc/components/ai-whale/types';

export const RESIZE_EDGES = [
  'top',
  'right',
  'bottom',
  'left',
  'top-left',
  'top-right',
  'bottom-left',
  'bottom-right',
] as const;
type ResizeEdge = (typeof RESIZE_EDGES)[number];

const DEFAULT_WIDTH = 416;
const DEFAULT_TOP = 56;
const MIN_HEIGHT = 400;
const DOCK_MIN_WIDTH = 360;
const DOCK_CONTENT_MIN_WIDTH = 400;
/** 占位区左侧单独留出拖拽热区，避免遮住详情滚动条或侵入聊天框。 */
const DOCK_RESIZE_WIDTH = 12;
/** 对话侧栏展开时主聊天区的最小宽度，与 ai-blueking 一致 */
const MAIN_MIN_WIDTH = 400;
/** 对话侧栏默认宽度，与 ai-blueking 一致 */
const DEFAULT_ASIDE_WIDTH = 560;
/** 浮窗最大宽度占视口的比例 */
const MAX_WIDTH_RATIO = 0.8;
const EDGE_GAP = 8;
/** 侧栏展开、收起的过渡时长，与样式里的 transition 一致 */
const ANIMATION_DURATION = 300;
/** 拖动、缩放偏移小于该值视为手抖，不算用户调整过窗口 */
const USER_MOVE_EPSILON = 4;
/**
 * 用户调整后的窗口位置与尺寸，刷新或下次进入时恢复。
 * 不能以 bk- 开头：库构建会把源码里的 bk- 改写成类名前缀，主站和 trace 站点会读到不同的 key
 */
const STORAGE_KEY = 'monitor-ai-whale-frame';

interface StoredFrame {
  /** 用户拖过的对话侧栏宽度 */
  asideWidth?: number;
  /** 内嵌到告警详情时的主聊天区宽度 */
  dockWidth?: number;
  /** 浮窗位置与尺寸，按对话侧栏收起时的状态保存 */
  rect?: Rect;
  /** 保存时的视口尺寸，视口没变就原样恢复 */
  viewport?: { height: number; width: number };
}

// 视口小于最小尺寸时，以可见性为先，不能把输入框或标题栏挤到屏幕外。
const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);
const maxFloatWidth = (width = window.innerWidth) => Math.min(width, Math.max(DEFAULT_WIDTH, width * MAX_WIDTH_RATIO));
const viewportSize = () => ({ height: window.innerHeight, width: window.innerWidth });

const isFiniteNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);

const isRect = (value: unknown): value is Rect => {
  if (!value || typeof value !== 'object') return false;
  const { left, top, width, height } = value as Rect;
  return [left, top, width, height].every(isFiniteNumber);
};

const readStoredFrame = (): StoredFrame => {
  try {
    const value = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || 'null');
    return value && typeof value === 'object' ? value : {};
  } catch {
    return {};
  }
};

const writeStoredFrame = (frame: StoredFrame) => {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(frame));
  } catch {
    // 存储不可用（隐私模式、配额已满）时只是不记忆，不影响使用
  }
};

const fitViewport = ({ left, top, width, height }: Rect, minWidth = MAIN_MIN_WIDTH): Rect => {
  const nextWidth = clamp(width, minWidth, maxFloatWidth());
  const nextHeight = clamp(height, MIN_HEIGHT, window.innerHeight);
  return {
    height: nextHeight,
    left: clamp(left, 0, window.innerWidth - nextWidth),
    top: clamp(top, 0, window.innerHeight - nextHeight),
    width: nextWidth,
  };
};

const defaultRect = () =>
  fitViewport({
    height: window.innerHeight - DEFAULT_TOP - EDGE_GAP,
    left: window.innerWidth - DEFAULT_WIDTH - EDGE_GAP,
    top: DEFAULT_TOP,
    width: DEFAULT_WIDTH,
  });

/** 换屏时尽量保留用户设置的右边距和纵向位置。 */
const reflow = (rect: Rect, previousWidth: number, minWidth?: number) => {
  const next = fitViewport(rect, minWidth);
  const right = Math.max(0, previousWidth - rect.left - rect.width);
  return { ...next, left: Math.max(0, window.innerWidth - next.width - right) };
};

const restoreRect = ({ rect, viewport }: StoredFrame) => {
  if (!isRect(rect) || rect.width <= 0 || rect.height <= 0) return defaultRect();
  if (
    isFiniteNumber(viewport?.width) &&
    viewport.width > 0 &&
    (viewport.width !== window.innerWidth || viewport.height !== window.innerHeight)
  ) {
    return reflow(rect, viewport.width);
  }
  return fitViewport(rect);
};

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

/** 小鲸浮窗支持拖动缩放，内嵌时贴合占位节点。 */
export const useWindowFrame = (onFrame?: (event: AiWhaleFrameEvent) => void) => {
  const pointer = usePointerDrag();
  const stored = readStoredFrame();
  const viewport = shallowRef(viewportSize());
  const floatRect = shallowRef<Rect>(restoreRect(stored));
  const fullScreen = shallowRef(false);
  const dockRect = shallowRef<null | Rect>(null);
  const dockLayer = shallowRef(0);
  const docked = shallowRef(false);
  /** 展开、收起侧栏时开启过渡 */
  const animating = shallowRef(false);
  /** 当前对话侧栏宽度，收起时为 0 */
  const asideWidth = shallowRef(0);
  /** 下次展开侧栏使用的宽度，用户拖过侧栏后记住 */
  const preferredAsideWidth = shallowRef(
    isFiniteNumber(stored.asideWidth) ? Math.max(MAIN_MIN_WIDTH, stored.asideWidth) : DEFAULT_ASIDE_WIDTH
  );
  // 不改变用户的宽度偏好。窄屏暂时压缩两栏，回到宽屏后继续用拖过的分隔线位置。
  const resizeProps = computed(() => {
    const total = docked.value
      ? dockRect.value?.width
      : fullScreen.value
        ? viewport.value.width
        : maxFloatWidth(viewport.value.width);
    const min = Math.min(MAIN_MIN_WIDTH, Math.floor((total ?? viewport.value.width) / 2));
    return { initialDivide: preferredAsideWidth.value, min, mainMin: min };
  });
  /** 仅在浮窗实际展开过侧栏后才回收宽度，避免停靠或全屏期间误改浮窗。 */
  let collapsedRect: null | Rect = null;
  let committedRect: null | Rect = null;
  let widenedForAside = false;
  let animationTimer = 0;
  let dockAnimationTimer = 0;
  let frame = 0;
  let layerTimer = 0;
  /** 当前停靠的占位节点 */
  let dockElement: HTMLElement | null = null;
  /** 内嵌时主聊天区的宽度（不含对话侧栏），用户拖过后再次内嵌沿用 */
  let dockWidth = isFiniteNumber(stored.dockWidth) ? Math.max(DOCK_MIN_WIDTH, stored.dockWidth) : DEFAULT_WIDTH;

  const stopFollow = () => {
    pointer.stop();
    window.cancelAnimationFrame(frame);
    window.clearTimeout(layerTimer);
    window.clearTimeout(dockAnimationTimer);
    if (dockElement) dockElement.style.transition = '';
    docked.value = false;
    dockRect.value = null;
    dockElement = null;
  };

  /**
   * 计算聊天窗口宽度（含对话侧栏，不含把手），为详情和把手预留空间。
   * 对话侧栏展开时尽量给主聊天区留出 MAIN_MIN_WIDTH，空间不够时优先保证详情内容
   */
  const fitDockTotal = (element: HTMLElement, total: number) => {
    const containerWidth = element.parentElement?.clientWidth || window.innerWidth;
    const max = Math.max(DOCK_MIN_WIDTH, containerWidth - DOCK_CONTENT_MIN_WIDTH - DOCK_RESIZE_WIDTH);
    const min = Math.min(asideWidth.value ? MAIN_MIN_WIDTH + asideWidth.value : DOCK_MIN_WIDTH, max);
    return clamp(total, min, max);
  };

  /**
   * 内嵌时窗口和把手共同占满占位节点，展开对话侧栏就加宽占位节点，
   * 详情内容通过 flex 自适应收窄，不会被小鲸盖住
   */
  const applyDockWidth = (element: HTMLElement, animate = false) => {
    window.clearTimeout(dockAnimationTimer);
    if (animate) {
      element.style.transition = `flex-basis ${ANIMATION_DURATION}ms cubic-bezier(0.4, 0, 0.2, 1)`;
      dockAnimationTimer = window.setTimeout(() => {
        element.style.transition = '';
      }, ANIMATION_DURATION);
    } else {
      element.style.transition = '';
    }
    element.style.flexBasis = `${fitDockTotal(element, dockWidth + asideWidth.value) + DOCK_RESIZE_WIDTH}px`;
  };

  /** 逐帧贴合占位节点；节点被隐藏或随页面缓存暂时移出时窗口跟着隐藏，回来后继续贴合 */
  const follow = (element: HTMLElement) => {
    stopFollow();
    docked.value = true;
    dockElement = element;
    applyDockWidth(element);
    const updateLayer = () => {
      dockLayer.value = getLayer(element) + 1;
    };
    updateLayer();
    // 侧栏弹出动画结束后层级可能变化
    layerTimer = window.setTimeout(updateLayer, 400);
    const update = () => {
      const { left: start, top, width: total, height } = element.getBoundingClientRect();
      const left = start + DOCK_RESIZE_WIDTH;
      const width = Math.max(0, total - DOCK_RESIZE_WIDTH);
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
      return {
        '--ai-whale-dock-resize-width': `${DOCK_RESIZE_WIDTH}px`,
        height: `${rect.height}px`,
        left: `${rect.left}px`,
        top: `${rect.top}px`,
        width: `${rect.width}px`,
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

  const playAnimation = () => {
    window.clearTimeout(animationTimer);
    animating.value = true;
    animationTimer = window.setTimeout(() => {
      animating.value = false;
    }, ANIMATION_DURATION);
  };

  const stopAnimation = () => {
    window.clearTimeout(animationTimer);
    animating.value = false;
  };

  // 高度调整不影响主栏宽度。真正移动或横向缩放后，按当前分隔线计算主栏，不回跳到原位置。
  const collapsedFloatRect = (): Rect => {
    const current = floatRect.value;
    if (!committedRect || !widenedForAside) return current;
    if (collapsedRect) return fitViewport({ ...current, left: collapsedRect.left, width: collapsedRect.width });
    return fitViewport({ ...current, width: current.width - asideWidth.value });
  };

  let persistTimer = 0;
  const saveFrame = () => {
    window.clearTimeout(persistTimer);
    persistTimer = 0;
    writeStoredFrame({
      asideWidth: preferredAsideWidth.value,
      dockWidth,
      rect: collapsedFloatRect(),
      viewport: viewport.value,
    });
  };

  const minFloatWidth = () => Math.min(maxFloatWidth(), MAIN_MIN_WIDTH + asideWidth.value);
  const applyUserFrame = (next: Rect) => {
    floatRect.value = fitViewport(next, minFloatWidth());
    if (
      committedRect &&
      (Math.abs(next.left - committedRect.left) > USER_MOVE_EPSILON ||
        Math.abs(next.width - committedRect.width) > USER_MOVE_EPSILON)
    )
      collapsedRect = null;
  };

  const updateFrame = (change: Partial<Rect>) => {
    if (docked.value || !Object.values(change).every(isFiniteNumber)) return;
    stopAnimation();
    applyUserFrame({ ...floatRect.value, ...change });
    saveFrame();
  };

  const trackFrame = (event: PointerEvent, edge?: ResizeEdge) => {
    if (docked.value || fullScreen.value) return;
    stopAnimation();
    const origin = floatRect.value;
    const bottom = origin.top + origin.height;
    const right = origin.left + origin.width;
    let moved = false;
    pointer.start(
      event,
      (dx, dy) => {
        const next = { ...origin };
        if (!edge) {
          next.left += dx;
          next.top += dy;
        } else {
          // 拖动左边或上边时固定对边，即使碰到最小尺寸或视口边界也不会漂移。
          if (edge.includes('left')) {
            next.width = clamp(origin.width - dx, minFloatWidth(), Math.min(right, maxFloatWidth()));
            next.left = right - next.width;
          } else if (edge.includes('right')) {
            next.width = clamp(origin.width + dx, minFloatWidth(), window.innerWidth - origin.left);
          }
          if (edge.includes('top')) {
            next.height = clamp(origin.height - dy, MIN_HEIGHT, bottom);
            next.top = bottom - next.height;
          } else if (edge.includes('bottom')) {
            next.height = clamp(origin.height + dy, MIN_HEIGHT, window.innerHeight - origin.top);
          }
        }
        applyUserFrame(next);
        moved = true;
        onFrame?.({ type: edge ? 'resizing' : 'dragging', rect: { ...floatRect.value } });
      },
      () => {
        if (!moved) return;
        saveFrame();
        onFrame?.({ type: edge ? 'resize-stop' : 'drag-stop', rect: { ...floatRect.value } });
      }
    );
  };

  const startDrag = (event: PointerEvent) => {
    if (!(event.target as Element).closest('button, input, [data-no-drag]')) trackFrame(event);
  };
  const startResize = (edge: ResizeEdge, event: PointerEvent) => trackFrame(event, edge);

  const startDockResize = (event: PointerEvent) => {
    const element = dockElement;
    if (!element) return;
    const originWidth = element.getBoundingClientRect().width - DOCK_RESIZE_WIDTH;
    pointer.start(
      event,
      dx => {
        const total = fitDockTotal(element, originWidth - dx);
        dockWidth = Math.max(DOCK_MIN_WIDTH, total - asideWidth.value);
        applyDockWidth(element);
      },
      saveFrame
    );
  };

  const widenFloatForAside = () => {
    if (committedRect) return;
    const current = floatRect.value;
    collapsedRect = current;
    widenedForAside = current.width < minFloatWidth();
    if (widenedForAside) {
      playAnimation();
      floatRect.value = fitViewport({ ...current, width: current.width + asideWidth.value });
    }
    committedRect = floatRect.value;
  };

  const expandAside = (apply: () => void) => {
    if (asideWidth.value) return;
    asideWidth.value = preferredAsideWidth.value;
    apply();
    if (dockElement) applyDockWidth(dockElement, true);
    else if (!fullScreen.value) widenFloatForAside();
  };

  const collapseAside = (apply: () => void) => {
    if (!asideWidth.value) return;
    const target = collapsedFloatRect();
    asideWidth.value = 0;
    apply();
    if (dockElement) applyDockWidth(dockElement, true);
    collapsedRect = null;
    committedRect = null;
    if (target.width !== floatRect.value.width || target.left !== floatRect.value.left) {
      playAnimation();
      floatRect.value = target;
    }
    saveFrame();
  };

  const setAsideWidth = (width: number) => {
    if (!asideWidth.value || !Number.isFinite(width) || width <= 0) return;
    asideWidth.value = width;
    if (width < MAIN_MIN_WIDTH || width === preferredAsideWidth.value) return;
    preferredAsideWidth.value = width;
    // chat-x 在分隔线拖动期间连续上报，只在停止后持久化。
    window.clearTimeout(persistTimer);
    persistTimer = window.setTimeout(saveFrame, 150);
  };

  /** 关闭仅还原布局，不销毁 ChatContainer、会话或正在接收的回复。 */
  const hide = () => {
    pointer.stop();
    stopAnimation();
    if (asideWidth.value) {
      floatRect.value = collapsedFloatRect();
      asideWidth.value = 0;
      collapsedRect = null;
      committedRect = null;
      saveFrame();
    }
  };
  const restore = () => {
    if (docked.value) return;
    const cached = readStoredFrame();
    if (!isRect(cached.rect)) return;
    floatRect.value = restoreRect(cached);
    if (isFiniteNumber(cached.asideWidth)) preferredAsideWidth.value = Math.max(MAIN_MIN_WIDTH, cached.asideWidth);
  };

  watch(
    () => !docked.value && !fullScreen.value,
    floating => {
      pointer.stop();
      if (floating && asideWidth.value) widenFloatForAside();
    }
  );

  const handleViewportResize = () => {
    pointer.stop();
    const previousWidth = viewport.value.width;
    viewport.value = viewportSize();
    floatRect.value = reflow(floatRect.value, previousWidth, committedRect ? minFloatWidth() : MAIN_MIN_WIDTH);
    if (collapsedRect) collapsedRect = reflow(collapsedRect, previousWidth);
    if (committedRect) committedRect = floatRect.value;
    if (dockElement) applyDockWidth(dockElement);
    saveFrame();
  };
  window.addEventListener('resize', handleViewportResize);
  onScopeDispose(() => {
    stopFollow();
    stopAnimation();
    if (persistTimer) saveFrame();
    window.removeEventListener('resize', handleViewportResize);
  });

  return {
    animating,
    collapseAside,
    docked,
    expandAside,
    follow,
    hide,
    restore,
    resizeProps,
    setAsideWidth,
    startDockResize,
    updateFrame,
    fullScreen,
    startDrag,
    startResize,
    stopFollow,
    style,
  };
};
