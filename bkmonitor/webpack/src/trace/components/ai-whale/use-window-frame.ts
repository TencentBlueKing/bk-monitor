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
/** 对话侧栏展开时主聊天区的最小宽度，与 ai-blueking 一致 */
const MAIN_MIN_WIDTH = 400;
/** 对话侧栏默认宽度，与 ai-blueking 一致 */
const DEFAULT_ASIDE_WIDTH = 560;
/** 浮窗最大宽度占视口的比例 */
const MAX_WIDTH_RATIO = 0.8;
/** 缩小高度后的窗口高度，与 ai-blueking 一致 */
const COMPRESSED_HEIGHT = 800;
const EDGE_GAP = 8;
/** 展开、收起侧栏与缩小高度的过渡时长，与样式里的 transition 一致 */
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
  /** 是否处于缩小高度状态 */
  compressed?: boolean;
  /** 内嵌到告警详情时的主聊天区宽度 */
  dockWidth?: number;
  /** 浮窗位置与尺寸，按对话侧栏收起时的状态保存 */
  rect?: Rect;
  /** 保存时的视口尺寸，视口没变就原样恢复 */
  viewport?: { height: number; width: number };
}

const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), Math.max(min, max));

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

/**
 * 恢复浮窗位置：视口没变时与上次完全一致；
 * 换了屏幕或缩小了浏览器则挪回可见区域，避免输入框落在屏幕外
 */
const restoreRect = ({ rect, viewport }: StoredFrame): null | Rect => {
  if (!isRect(rect)) return null;
  const sameViewport = viewport?.width === window.innerWidth && viewport?.height === window.innerHeight;
  return sameViewport ? fitViewport(rect) : fitInside(fitViewport(rect));
};

const writeStoredFrame = (frame: StoredFrame) => {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(frame));
  } catch {
    // 存储不可用（隐私模式、配额已满）时只是不记忆，不影响使用
  }
};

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

/** 完整放进视口：尺寸不变时保持原位，只有超出边界才往回挪 */
const fitInside = ({ left, top, width, height }: Rect): Rect => {
  const nextWidth = Math.min(width, window.innerWidth);
  const nextHeight = Math.min(height, window.innerHeight);
  const overflowX = left + nextWidth > window.innerWidth;
  const overflowY = top + nextHeight > window.innerHeight;
  return {
    height: nextHeight,
    left: Math.max(0, overflowX ? window.innerWidth - nextWidth - EDGE_GAP : left),
    top: Math.max(0, overflowY ? window.innerHeight - nextHeight - EDGE_GAP : top),
    width: nextWidth,
  };
};

const defaultRect = (width = DEFAULT_WIDTH) =>
  fitViewport({
    height: window.innerHeight - DEFAULT_TOP - EDGE_GAP,
    left: window.innerWidth - width - EDGE_GAP,
    top: DEFAULT_TOP,
    width,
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

const trackPointer = (event: PointerEvent, onMove: (dx: number, dy: number) => void, onEnd?: () => void) => {
  if (event.button !== 0) return;
  event.preventDefault();
  const { clientX, clientY } = event;
  const handleMove = (moveEvent: PointerEvent) => onMove(moveEvent.clientX - clientX, moveEvent.clientY - clientY);
  const handleUp = () => {
    window.removeEventListener('pointermove', handleMove);
    window.removeEventListener('pointerup', handleUp);
    window.removeEventListener('pointercancel', handleUp);
    onEnd?.();
  };
  window.addEventListener('pointermove', handleMove);
  window.addEventListener('pointerup', handleUp);
  window.addEventListener('pointercancel', handleUp);
};

/**
 * 小鲸窗口的位置：浮动时可拖动缩放，内嵌时贴合占位节点。
 * 对话侧栏的展开收起与缩小高度沿用 ai-blueking 的窗口几何规则。
 */
export const useWindowFrame = () => {
  const stored = readStoredFrame();
  const floatRect = shallowRef<Rect>(restoreRect(stored) ?? defaultRect());
  const fullScreen = shallowRef(false);
  const dockRect = shallowRef<null | Rect>(null);
  const dockLayer = shallowRef(0);
  const docked = shallowRef(false);
  /** 是否处于缩小高度状态，只由「缩小高度 / 恢复默认尺寸」切换 */
  const compressed = shallowRef(stored.compressed === true);
  /** 展开、收起侧栏和缩小高度时开启过渡 */
  const animating = shallowRef(false);
  /** 当前对话侧栏宽度，收起时为 0 */
  const asideWidth = shallowRef(0);
  /** 下次展开侧栏使用的宽度，用户拖过侧栏后记住 */
  let nextAsideWidth = isFiniteNumber(stored.asideWidth)
    ? Math.max(DEFAULT_ASIDE_WIDTH, stored.asideWidth)
    : DEFAULT_ASIDE_WIDTH;
  /** 展开侧栏前的浮窗位置，收起时据此还原；用户展开后又挪过窗口则失效 */
  let collapsedRect: null | Rect = null;
  /** 展开时是否因为右侧放不下而左移了窗口 */
  let shiftedForAside = false;
  /** 上次展开侧栏后的窗口宽度，再次展开时沿用 */
  let expandedWidth: null | number = null;
  /** 本次展开实际加宽的量，未加宽时为 0 */
  let widenedBy = 0;
  /** 最近一次程序调整后的浮窗位置，用来区分手抖和真的挪窗 */
  let committedRect: null | Rect = null;
  let animationTimer = 0;
  let dockAnimationTimer = 0;
  let frame = 0;
  let layerTimer = 0;
  /** 当前停靠的占位节点 */
  let dockElement: HTMLElement | null = null;
  /** 内嵌时主聊天区的宽度（不含对话侧栏），用户拖过后再次内嵌沿用 */
  let dockWidth = isFiniteNumber(stored.dockWidth) ? Math.max(MIN_WIDTH, stored.dockWidth) : DEFAULT_WIDTH;

  const stopFollow = () => {
    window.cancelAnimationFrame(frame);
    window.clearTimeout(layerTimer);
    window.clearTimeout(dockAnimationTimer);
    if (dockElement) dockElement.style.transition = '';
    docked.value = false;
    dockRect.value = null;
    dockElement = null;
  };

  /**
   * 占位节点总宽度：给详情内容至少留 DOCK_CONTENT_MIN_WIDTH；
   * 对话侧栏展开时尽量给主聊天区留出 MAIN_MIN_WIDTH，空间不够时优先保证详情内容
   */
  const fitDockTotal = (element: HTMLElement, total: number) => {
    const containerWidth = element.parentElement?.clientWidth || window.innerWidth;
    const max = Math.max(MIN_WIDTH, containerWidth - DOCK_CONTENT_MIN_WIDTH);
    const min = Math.min(asideWidth.value ? MAIN_MIN_WIDTH + asideWidth.value : MIN_WIDTH, max);
    return clamp(total, min, max);
  };

  /**
   * 内嵌时窗口完全贴合占位节点，展开对话侧栏就加宽占位节点，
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
    element.style.flexBasis = `${fitDockTotal(element, dockWidth + asideWidth.value)}px`;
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
      return {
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

  /** 侧栏展开期间用户真的挪过窗口，收起时就不再归位 */
  const noteUserAdjustment = () => {
    if (!asideWidth.value || !committedRect) return;
    const current = floatRect.value;
    const moved =
      Math.abs(current.left - committedRect.left) > USER_MOVE_EPSILON ||
      Math.abs(current.width - committedRect.width) > USER_MOVE_EPSILON;
    if (!moved) return;
    collapsedRect = null;
    shiftedForAside = false;
  };

  /** 对话侧栏收起后浮窗应在的位置，与 collapseAside 的规则一致 */
  const collapsedFloatRect = (): Rect => {
    const current = floatRect.value;
    if (!asideWidth.value) return current;
    const snapshot = collapsedRect;
    return {
      ...current,
      left: shiftedForAside && snapshot ? snapshot.left : current.left,
      width: snapshot?.width ?? Math.max(MAIN_MIN_WIDTH, current.width - widenedBy),
    };
  };

  /** 用户调整结束后保存；刷新后对话侧栏默认收起，浮窗按收起时的位置保存 */
  const saveFrame = () => {
    writeStoredFrame({
      asideWidth: nextAsideWidth,
      compressed: compressed.value,
      dockWidth,
      rect: fitViewport(collapsedFloatRect()),
      viewport: { height: window.innerHeight, width: window.innerWidth },
    });
  };

  /** 浮窗最小宽度：侧栏展开时要给主聊天区留出 MAIN_MIN_WIDTH */
  const minFloatWidth = () =>
    asideWidth.value ? Math.min(MAIN_MIN_WIDTH + asideWidth.value, window.innerWidth) : MIN_WIDTH;

  const startDrag = (event: PointerEvent) => {
    if (fullScreen.value || (event.target as Element).closest('button, input, [data-no-drag]')) return;
    const origin = floatRect.value;
    trackPointer(
      event,
      (dx, dy) => {
        floatRect.value = fitViewport({ ...origin, left: origin.left + dx, top: origin.top + dy });
        noteUserAdjustment();
      },
      saveFrame
    );
  };

  /** 内嵌时拖动左边缘：调整占位节点宽度，记下除对话侧栏外的主聊天区宽度 */
  const startDockResize = (event: PointerEvent) => {
    const element = dockElement;
    if (!element) return;
    const originWidth = element.getBoundingClientRect().width;
    trackPointer(
      event,
      dx => {
        const total = fitDockTotal(element, originWidth - dx);
        dockWidth = Math.max(MIN_WIDTH, total - asideWidth.value);
        applyDockWidth(element);
      },
      saveFrame
    );
  };

  const startResize = (edge: ResizeEdge, event: PointerEvent) => {
    const origin = floatRect.value;
    const right = origin.left + origin.width;
    const minWidth = minFloatWidth();
    trackPointer(
      event,
      (dx, dy) => {
        const next = { ...origin };
        if (edge.includes('left')) {
          next.width = clamp(origin.width - dx, minWidth, right);
          next.left = right - next.width;
        }
        if (edge.includes('right')) next.width = clamp(origin.width + dx, minWidth, window.innerWidth - origin.left);
        if (edge.includes('bottom')) {
          next.height = clamp(origin.height + dy, MIN_HEIGHT, window.innerHeight - origin.top);
        }
        floatRect.value = next;
        noteUserAdjustment();
      },
      saveFrame
    );
  };

  /**
   * 浮窗加宽以放下侧栏：已经放得下「主聊天区 + 侧栏」就不动；
   * 否则沿用上次展开的宽度，右侧空间不够时向左移。
   */
  const widenFloatForAside = () => {
    const current = floatRect.value;
    collapsedRect = { ...current };
    const minExpandedWidth = MAIN_MIN_WIDTH + asideWidth.value;
    if (current.width >= minExpandedWidth) {
      widenedBy = 0;
      shiftedForAside = false;
      committedRect = { ...current };
      return;
    }
    const viewportWidth = window.innerWidth;
    const maxWidth = Math.max(viewportWidth * MAX_WIDTH_RATIO, current.width);
    let width = expandedWidth ?? current.width + asideWidth.value;
    width = Math.max(Math.min(width, maxWidth, viewportWidth), Math.min(minExpandedWidth, viewportWidth));
    const rightSpace = viewportWidth - (current.left + current.width);
    const shift = Math.max(0, width - current.width - rightSpace);
    const left = Math.max(0, current.left - shift);
    width = Math.min(width, viewportWidth - left);
    widenedBy = Math.max(0, width - current.width);
    shiftedForAside = left !== current.left;
    playAnimation();
    floatRect.value = { ...current, left, width };
    committedRect = { ...floatRect.value };
  };

  /** 展开侧栏；onBeforeSizeChange 在窗口加宽前调用，侧栏和窗口同时出现 */
  const expandAside = (onBeforeSizeChange: () => void) => {
    if (asideWidth.value) return;
    asideWidth.value = nextAsideWidth;
    onBeforeSizeChange();
    if (docked.value) {
      if (dockElement) applyDockWidth(dockElement, true);
      return;
    }
    // 全屏不改浮窗尺寸，回到浮窗时再加宽
    if (!fullScreen.value) widenFloatForAside();
  };

  /** 收起侧栏：先收起侧栏再缩宽；展开时左移过且用户没挪窗，再移回原位 */
  const collapseAside = (onBeforeSizeChange: () => void) => {
    if (!asideWidth.value) return;
    const current = floatRect.value;
    const target = collapsedFloatRect();
    asideWidth.value = 0;
    onBeforeSizeChange();
    if (docked.value && dockElement) applyDockWidth(dockElement, true);
    expandedWidth = current.width;
    collapsedRect = null;
    shiftedForAside = false;
    widenedBy = 0;
    if (target.width === current.width && target.left === current.left) return;
    playAnimation();
    floatRect.value = fitViewport(target);
    committedRect = { ...floatRect.value };
  };

  /** 用户拖动侧栏分隔线后记住宽度，下次展开沿用，并抬高窗口最小宽度 */
  const setAsideWidth = (width: number) => {
    if (!Number.isFinite(width) || width <= 0) return;
    const next = Math.max(DEFAULT_ASIDE_WIDTH, width);
    if (asideWidth.value) asideWidth.value = width;
    // 展开时组件也会回报初始宽度，宽度真的变了才保存
    if (next === nextAsideWidth) return;
    nextAsideWidth = next;
    saveFrame();
  };

  /**
   * 缩小高度与恢复默认尺寸是两个固定尺寸，与用户拖出来的尺寸无关：
   * - 缩小高度：宽 DEFAULT_WIDTH，高 COMPRESSED_HEIGHT，保持当前位置
   * - 恢复默认尺寸：与首次打开一致，宽 DEFAULT_WIDTH，从 DEFAULT_TOP 铺到视口底部，保持横向位置
   * 对话侧栏展开时宽度再加上侧栏宽度；只有超出视口时才往回挪
   */
  const toggleCompression = () => {
    const current = floatRect.value;
    const width = Math.min(DEFAULT_WIDTH + asideWidth.value, window.innerWidth);
    const defaultHeight = defaultRect().height;
    // 视口太矮时不超过默认高度，避免「缩小」后反而变高、盖住顶部导航
    const next = compressed.value
      ? { ...current, height: defaultHeight, top: DEFAULT_TOP, width }
      : { ...current, height: Math.min(COMPRESSED_HEIGHT, defaultHeight), width };
    playAnimation();
    floatRect.value = fitInside(next);
    compressed.value = !compressed.value;
    if (asideWidth.value) {
      // 侧栏收起时回到 DEFAULT_WIDTH，且不再按展开前的位置归位
      collapsedRect = null;
      shiftedForAside = false;
      widenedBy = Math.max(0, floatRect.value.width - DEFAULT_WIDTH);
      committedRect = { ...floatRect.value };
    }
    saveFrame();
  };

  // 在全屏或内嵌时展开了侧栏，回到浮窗后补上加宽
  watch(
    () => !docked.value && !fullScreen.value,
    floating => {
      if (floating && asideWidth.value && floatRect.value.width < MAIN_MIN_WIDTH + asideWidth.value) {
        widenFloatForAside();
      }
    }
  );

  const handleViewportResize = () => {
    floatRect.value = fitViewport(floatRect.value);
    if (dockElement) applyDockWidth(dockElement);
  };
  window.addEventListener('resize', handleViewportResize);
  onScopeDispose(() => {
    stopFollow();
    window.clearTimeout(animationTimer);
    window.clearTimeout(dockAnimationTimer);
    window.removeEventListener('resize', handleViewportResize);
  });

  return {
    animating,
    collapseAside,
    compressed,
    docked,
    expandAside,
    follow,
    setAsideWidth,
    startDockResize,
    toggleCompression,
    fullScreen,
    startDrag,
    startResize,
    stopFollow,
    style,
  };
};