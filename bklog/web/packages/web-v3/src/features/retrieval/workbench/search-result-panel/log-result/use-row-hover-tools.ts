/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { shallowRef, watch, type Ref } from 'vue';

type Point = { x: number; y: number };
type Row<T> = { key: string; data: T };
type HoveredRow<T> = Row<T> & { element: HTMLElement; index: number; anchorX: number };

const LEAVE_DELAY = 80;
const SCROLL_SETTLE_DELAY = 120;
const VIEWPORT_INSET = 8;
const ROW_SELECTOR = '.bklog-row-container[data-row-index]';

export function getHorizontalWheelDelta(event: Pick<WheelEvent, 'ctrlKey' | 'deltaX' | 'deltaY' | 'shiftKey'>) {
  if (event.ctrlKey) return 0;
  if (event.shiftKey) return event.deltaY || event.deltaX;
  return Math.abs(event.deltaX) > Math.abs(event.deltaY) ? event.deltaX : 0;
}

export default function useRowHoverTools<T>({
  root,
  rowBox,
  toolbar,
  enabled,
  resolveRow,
}: {
  root: Ref<HTMLElement | undefined>;
  rowBox: Ref<HTMLElement | undefined>;
  toolbar: Ref<HTMLElement | null>;
  enabled: () => boolean;
  resolveRow: (index: number) => Row<T> | undefined;
}) {
  const active = shallowRef<HoveredRow<T> | null>(null);
  const position = shallowRef({ top: 0, left: 0, below: false });
  let pointer: Point | null = null;
  let task: ReturnType<typeof setTimeout> | undefined;
  let scrolling = false;

  const cancelTask = () => {
    clearTimeout(task);
    task = undefined;
  };

  // Don't select an outer row by accidentally hitting a nested table's row.
  const findRow = (target: EventTarget | null) => {
    const element = (target as Element | null)?.closest?.<HTMLElement>(ROW_SELECTOR);
    if (!element || element.parentElement !== rowBox.value || !element.isConnected) return null;

    const index = Number(element.dataset.rowIndex);
    const row = resolveRow(index);
    return row ? { ...row, index, element } : null;
  };

  const getActive = () => {
    const current = active.value;
    if (scrolling || !current || !enabled()) return null;

    const live = findRow(current.element);
    return live?.key === current.key && live.index === current.index && live.data === current.data ? current : null;
  };

  const updatePosition = (row: HoveredRow<T>) => {
    const rect = row.element.getBoundingClientRect();
    // 横滚时日志行会移出可见区域，固定定位的工具栏应以结果区和视口的交集为界。
    const box = rowBox.value?.getBoundingClientRect();
    const viewportWidth = row.element.ownerDocument.defaultView?.innerWidth ?? 0;
    const left = Math.max(0, box?.left ?? 0);
    const right = Math.min(viewportWidth, box?.right ?? viewportWidth);
    const halfWidth = (toolbar.value?.offsetWidth || 160) / 2;
    const height = toolbar.value?.offsetHeight || 32;
    const inset = Math.min(VIEWPORT_INSET, Math.max(0, (right - left) / 2 - halfWidth));
    const minLeft = left + halfWidth + inset;
    const maxLeft = Math.max(minLeft, right - halfWidth - inset);
    const below = rect.top - height < VIEWPORT_INSET;
    position.value = {
      left: Math.max(minLeft, Math.min(row.anchorX, maxLeft)),
      top: below ? rect.bottom : rect.top,
      below,
    };
  };

  const showRow = (row: NonNullable<ReturnType<typeof findRow>>, point: Point) => {
    cancelTask();
    const current = active.value;
    if (current?.element === row.element && current.key === row.key && current.index === row.index && current.data === row.data) {
      return;
    }
    const next = { ...row, anchorX: point.x };
    updatePosition(next);
    active.value = next;
  };

  const hitTest = (point: Point) => {
    const box = rowBox.value;
    if (!box) return null;
    const tree = box.getRootNode() as Document | ShadowRoot;
    return tree.elementFromPoint(point.x, point.y);
  };

  const scheduleLeave = (focusIsLeaving = false) => {
    if (scrolling || !active.value || task !== undefined) return;
    if (!focusIsLeaving && toolbar.value?.matches(':focus-within')) return;
    task = setTimeout(() => {
      task = undefined;
      if (!toolbar.value?.matches(':focus-within')) active.value = null;
    }, LEAVE_DELAY);
  };

  const suspendUntilStill = () => {
    if (!enabled()) return;

    // Drop both the highlight and the action target immediately. The next scroll event owns the same task.
    scrolling = true;
    active.value = null;
    cancelTask();
    task = setTimeout(() => {
      task = undefined;
      scrolling = false;
      if (!pointer || !enabled()) return;

      const row = findRow(hitTest(pointer));
      if (row) showRow(row, pointer);
    }, SCROLL_SETTLE_DELAY);
  };

  const onPointerMove = (event: PointerEvent) => {
    if (event.pointerType === 'touch') return;
    pointer = { x: event.clientX, y: event.clientY };
    if (scrolling || !enabled()) return;

    if (toolbar.value?.contains(event.target as Node)) {
      cancelTask();
      return;
    }

    const row = findRow(event.target);
    if (row) showRow(row, pointer);
    else scheduleLeave();
  };

  const onPointerLeave = (event: PointerEvent) => {
    if (event.pointerType === 'touch') return;
    pointer = null;
    scheduleLeave();
  };

  const onWheel = (event: WheelEvent) => {
    if (event.ctrlKey || (!event.deltaX && !event.deltaY)) return;
    pointer = { x: event.clientX, y: event.clientY };
    suspendUntilStill();
  };

  const refresh = () => {
    if (active.value && !getActive()) {
      cancelTask();
      active.value = null;
    }
  };

  const onToolbarFocusIn = () => {
    if (!scrolling) cancelTask();
  };

  const onToolbarFocusOut = (event: FocusEvent) => {
    if (toolbar.value?.contains(event.relatedTarget as Node | null)) return;
    const target = pointer && hitTest(pointer);
    if (!toolbar.value?.contains(target) && findRow(target)?.element !== active.value?.element) scheduleLeave(true);
  };

  const reposition = () => {
    const current = getActive();
    if (current && toolbar.value) updatePosition(current);
  };

  watch([active, toolbar], reposition, { flush: 'post' });

  watch([rowBox, toolbar], ([box, tools], _, onCleanup) => {
    const Observer = box?.ownerDocument.defaultView?.ResizeObserver;
    if (!box || !tools || !Observer) return;

    const observer = new Observer(reposition);
    observer.observe(box);
    observer.observe(tools);
    onCleanup(() => observer.disconnect());
  }, { flush: 'post' });

  watch([root, rowBox], ([container, box], _, onCleanup) => {
    if (!container || !box) return;

    // Native scroll does not bubble or cross a shadow boundary. Observe the result box and its
    // scroll ancestors only, including the viewport; sidebars and nested controls don't count.
    const scrollTargets: Node[] = [];
    for (let node: Node | null = box; node; node = node.parentNode ?? (node as ShadowRoot).host ?? null) {
      scrollTargets.push(node);
      node.addEventListener('scroll', suspendUntilStill, { passive: true });
    }
    const capturePassive = { passive: true, capture: true };
    container.addEventListener('wheel', onWheel, capturePassive);
    container.addEventListener('pointermove', onPointerMove, capturePassive);
    container.addEventListener('pointerleave', onPointerLeave, { passive: true });

    onCleanup(() => {
      for (const node of scrollTargets) node.removeEventListener('scroll', suspendUntilStill);
      container.removeEventListener('wheel', onWheel, capturePassive);
      container.removeEventListener('pointermove', onPointerMove, capturePassive);
      container.removeEventListener('pointerleave', onPointerLeave);
      cancelTask();
      pointer = null;
      scrolling = false;
      active.value = null;
    });
  }, { flush: 'post' });

  return { active, position, getActive, refresh, onToolbarFocusIn, onToolbarFocusOut };
}
