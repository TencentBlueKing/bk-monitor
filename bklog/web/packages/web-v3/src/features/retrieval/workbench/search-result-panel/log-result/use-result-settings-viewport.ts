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

import { type Ref, watch } from 'vue';

import type { ResultRenderQueue, ResultRenderSettings } from '@/shared/composables/result-render-settings';

type RenderTask = () => void;
type Cell = Parameters<ResultRenderQueue['registerCell']>[0];
const FRAME_BUDGET_MS = 4;
const RETAINED_ROWS = 24;
const SCROLL_SETTLE_MS = 100;

function documentRange() {
  const selection = document.getSelection();
  return selection?.rangeCount ? selection.getRangeAt(0) : null;
}

// 整张表共用一个时间片。按行轮转，视口内没有待办时才消费上下缓冲区。
function createRenderScheduler(readSelection = documentRange) {
  const visible = new Set<RenderTask>();
  const buffer = new Set<RenderTask>();
  const trailing = new Set<RenderTask>();
  const cleanup = new Set<RenderTask>();
  let frame: number | undefined;
  let disposed = false;
  // Chromium 读取 Selection.isCollapsed 会同步更新布局，不能在逐格写 DOM 的循环中检查。
  let selection: Range | undefined;
  const selectionWaiters = new Set<RenderTask>();
  const trackSelection = () => {
    const range = readSelection();
    // Shadow DOM 内输入框的光标可能被映射为包住整个 input 的非折叠 Range。
    // 仅在两种选区状态冲突时核对文本，避免失焦后仍阻止回收，也不误伤真实划选。
    selection = range && !range.collapsed && (!document.getSelection()?.isCollapsed || range.toString().length > 0)
      ? range
      : undefined;
    for (const resume of selectionWaiters) resume();
  };
  if (typeof document !== 'undefined') document.addEventListener('selectionchange', trackSelection);

  const requestFlush = () => {
    if (!disposed && frame === undefined && (visible.size || buffer.size || trailing.size || cleanup.size)) {
      frame = requestAnimationFrame(flush);
    }
  };
  function flush() {
    const deadline = performance.now() + FRAME_BUDGET_MS;
    try {
      do {
        const lane = visible.size ? visible : buffer.size ? buffer : trailing.size ? trailing : cleanup;
        const run = lane.values().next().value;
        if (!run) break;
        lane.delete(run);
        run();
      } while (performance.now() < deadline);
    } finally {
      frame = undefined;
      requestFlush();
    }
  }

  function createQueue() {
    const tasks = new Set<RenderTask>();
    const structures = new Set<RenderTask>();
    const details = new Set<RenderTask>();
    let held: Map<RenderTask, Element> | undefined;
    const cells = new Set<Cell>();
    let fast = false;
    let columns: ReadonlySet<string> | undefined;
    let painting = false;
    let evictionTarget: Element | undefined;
    let lane: Set<RenderTask> | undefined;
    const nextTasks = () => {
      if (tasks.size) return tasks;
      if (structures.size && (!fast || lane === visible)) return structures;
      return fast ? undefined : details;
    };
    const schedule = () => {
      if (lane && !disposed && nextTasks()?.size) {
        lane.add(run);
        requestFlush();
      } else {
        lane?.delete(run);
      }
    };
    // 只在选区变化时唤醒被保护的内容，避免每帧重试或把其余单元格一起暂停。
    const resumeSelection = () => {
      if (!held) return;
      for (const [task, target] of held) {
        if (selection?.intersectsNode(target)) continue;
        held.delete(task);
        details.add(task);
      }
      if (!held.size) selectionWaiters.delete(resumeSelection);
      schedule();
    };
    const cancelHeld = (task: RenderTask) => {
      if (held?.delete(task) && !held.size) selectionWaiters.delete(resumeSelection);
    };
    function run() {
      const pending = nextTasks();
      if (!pending) return;
      const task = pending.values().next().value;
      if (!task) return;
      pending.delete(task);
      schedule();
      task();
    }
    const syncPaint = (cell: Cell) => cell.paint(painting && (!columns || columns.has(cell.column())));
    const release = () => {
      const row = evictionTarget;
      evictionTarget = undefined;
      if (!row || lane || selection?.intersectsNode(row)) return;
      const root = row.getRootNode() as Document | ShadowRoot;
      if (row.contains(root.activeElement)) return;
      for (const cell of cells) cell.release();
    };
    return {
      registerCell(cell: Cell) {
        cells.add(cell);
        syncPaint(cell);
        return () => { cells.delete(cell); };
      },
      paint(enabled: boolean, next?: ReadonlySet<string>) {
        if (enabled === painting && columns === next) return;
        painting = enabled;
        columns = next;
        for (const cell of cells) syncPaint(cell);
      },
      evict(target: Element) {
        evictionTarget = target;
        cleanup.add(release);
        requestFlush();
      },
      add(task: RenderTask) {
        cancelHeld(task);
        details.delete(task);
        tasks.add(task);
        schedule();
      },
      addStructure(task: RenderTask) {
        structures.add(task);
        schedule();
      },
      addDetail(task: RenderTask) {
        cancelHeld(task);
        tasks.delete(task);
        details.add(task);
        schedule();
      },
      deferIfSelected(target: Element, task: RenderTask) {
        if (!selection?.intersectsNode(target)) return false;
        held ??= new Map();
        held.set(task, target);
        selectionWaiters.add(resumeSelection);
        return true;
      },
      delete(task: RenderTask) {
        cancelHeld(task);
        tasks.delete(task);
        structures.delete(task);
        details.delete(task);
        if (!nextTasks()?.size) lane?.delete(run);
      },
      update(inView: boolean, nearby: boolean, ahead = true, movingFast = false) {
        const next = inView ? visible : nearby ? (ahead ? buffer : trailing) : undefined;
        if (lane === next && fast === movingFast) return;
        const entering = !lane && next;
        lane?.delete(run);
        lane = next;
        fast = movingFast;
        if (entering) {
          cleanup.delete(release);
          evictionTarget = undefined;
          for (const cell of cells) cell.resume();
        }
        schedule();
      },
      dispose() {
        cleanup.delete(release);
        lane?.delete(run);
        lane = undefined;
        tasks.clear();
        structures.clear();
        details.clear();
        selectionWaiters.delete(resumeSelection);
        held?.clear();
        cells.clear();
      },
    };
  }

  return {
    createQueue,
    dispose() {
      disposed = true;
      selectionWaiters.clear();
      if (typeof document !== 'undefined') document.removeEventListener('selectionchange', trackSelection);
      if (frame !== undefined) cancelAnimationFrame(frame);
      visible.clear();
      buffer.clear();
      trailing.clear();
      cleanup.clear();
    },
  };
}

export function useResultSettingsViewport(settings: Readonly<Ref<ResultRenderSettings>>, readSelection?: () => Range | null) {
  type ApplySettings = (snapshot: ResultRenderSettings) => void;
  const scheduler = createRenderScheduler(readSelection);
  type Row = {
    target: Element;
    apply: ApplySettings;
    queue: ReturnType<typeof scheduler.createQueue>;
    visible: boolean;
    nearby: boolean;
  };
  const rows = new Map<Element, Row>();
  const active = new Set<Row>();
  const retained = new Set<Row>();
  let columns: ReadonlySet<string> | undefined;
  let previousFirst: number | undefined;
  let previousTime = 0;
  let direction = 1;
  let stride = 0;
  let settle: ReturnType<typeof setTimeout> | undefined;
  const indexOf = (row: Row) => Number(row.target.getAttribute?.('data-row-index'));

  // 预绘和建树分开：近屏可见列先解除内层跳过，重任务按本帧跨过的行数分配。
  const prioritize = (trackMovement: boolean) => {
    let first = Infinity;
    let last = -Infinity;
    for (const row of active) {
      if (!row.visible) continue;
      const index = indexOf(row);
      if (!Number.isFinite(index)) continue;
      first = Math.min(first, index);
      last = Math.max(last, index);
    }
    if (trackMovement && Number.isFinite(first) && first !== previousFirst) {
      const now = performance.now();
      const delta = first - (previousFirst ?? first);
      previousFirst = first;
      if (delta) {
        direction = Math.sign(delta);
        stride = Math.ceil(Math.abs(delta) * Math.min(1, 80 / Math.max(1, now - previousTime)));
        // 单次大跳转也要抢占，即使在此之前用户已停留很久。
        if (Math.abs(delta) >= 4) stride = Math.max(stride, Math.abs(delta));
        clearTimeout(settle);
        settle = setTimeout(() => {
          stride = 0;
          prioritize(false);
        }, SCROLL_SETTLE_MS);
      }
      previousTime = now;
    }
    const json = settings.value.parseJson;
    for (const row of active) {
      const index = indexOf(row);
      const ahead = direction > 0 ? index > last : index < first;
      const distance = Math.max(first - index, index - last, 0);
      const depth = json ? (ahead ? Math.min(20, 10 + stride) : 5) : 3;
      row.queue.paint(json, columns);
      row.queue.update(row.visible, row.nearby && (!Number.isFinite(distance) || distance <= depth), ahead, json && stride >= 4);
    }
  };

  const updateVisibility = (entries: IntersectionObserverEntry[], key: 'visible' | 'nearby', applyOnEnter = true) => {
    // Only the last record for a row matters if it crossed the edge more than once.
    const visibility = new Map<Row, boolean>();
    for (const { target, isIntersecting } of entries) {
      const row = rows.get(target);
      if (row) visibility.set(row, isIntersecting);
    }
    for (const [row, intersects] of visibility) {
      row[key] = intersects;
      if (row.visible || row.nearby) {
        const entering = !active.has(row);
        active.add(row);
        retained.delete(row);
        if (entering && applyOnEnter) row.apply(settings.value);
      } else if (active.delete(row)) {
        row.queue.update(false, false);
        row.queue.paint(false);
        retained.add(row);
        if (retained.size > RETAINED_ROWS) {
          const oldest = retained.values().next().value!;
          retained.delete(oldest);
          oldest.queue.evict(oldest.target);
        }
      }
    }
    if (applyOnEnter && visibility.size) prioritize(key === 'visible');
  };

  // scrollMargin 同时扩展嵌套滚动容器的裁剪区域；旧浏览器忽略它时仍按真实视口渲染。
  const observer = typeof IntersectionObserver === 'undefined'
    ? undefined
    : new IntersectionObserver(entries => updateVisibility(entries, 'visible'));
  const margins = { rootMargin: '1200px 0px', scrollMargin: '1200px 0px' };
  const prefetch = observer && new IntersectionObserver(entries => updateVisibility(entries, 'nearby'), margins);
  const stop = watch(settings, snapshot => {
    if (observer) updateVisibility(observer.takeRecords(), 'visible', false);
    if (prefetch) updateVisibility(prefetch.takeRecords(), 'nearby', false);
    for (const row of active) row.apply(snapshot);
    prioritize(true);
  });

  return {
    settings,
    setVisibleColumns(next: ReadonlySet<string>) {
      if (columns?.size === next.size && [...next].every(name => columns?.has(name))) return;
      columns = next;
      if (settings.value.parseJson) {
        for (const row of active) row.queue.paint(true, columns);
      }
    },
    createQueue: scheduler.createQueue,
    observe(target: Element, apply: ApplySettings, queue = scheduler.createQueue()) {
      const row = { target, apply, queue, visible: !observer, nearby: false };
      rows.set(target, row);
      if (observer) {
        observer.observe(target);
        prefetch?.observe(target);
      } else {
        queue.update(true, false);
        active.add(row);
        apply(settings.value);
      }
      return () => {
        observer?.unobserve(target);
        prefetch?.unobserve(target);
        queue.dispose();
        rows.delete(target);
        active.delete(row);
        retained.delete(row);
      };
    },
    dispose() {
      stop();
      clearTimeout(settle);
      observer?.disconnect();
      prefetch?.disconnect();
      scheduler.dispose();
      rows.clear();
      active.clear();
      retained.clear();
    },
  };
}

export type ResultSettingsViewport = ReturnType<typeof useResultSettingsViewport>;
