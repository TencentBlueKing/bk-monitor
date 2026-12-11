/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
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
    const viewportWidth = row.element.ownerDocument.defaultView?.innerWidth ?? 0;
    const halfWidth = (toolbar.value?.offsetWidth || 160) / 2;
    const height = toolbar.value?.offsetHeight || 32;
    const minLeft = halfWidth + VIEWPORT_INSET;
    const maxLeft = Math.max(minLeft, viewportWidth - minLeft);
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

  watch([active, toolbar], () => {
    const current = getActive();
    if (current && toolbar.value) updatePosition(current);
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
