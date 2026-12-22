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

import type { ResultRenderSettings } from '@/shared/composables/result-render-settings';

type RenderTask = () => void;
const FRAME_BUDGET_MS = 6;

// 整张表共用一个时间片。按行轮转，视口内没有待办时才消费上下缓冲区。
function createRenderScheduler() {
  const visible = new Set<RenderTask>();
  const buffer = new Set<RenderTask>();
  let frame: number | undefined;
  let disposed = false;

  const requestFlush = () => {
    if (!disposed && frame === undefined && (visible.size || buffer.size)) {
      frame = requestAnimationFrame(flush);
    }
  };
  function flush() {
    const deadline = performance.now() + FRAME_BUDGET_MS;
    try {
      do {
        const lane = visible.size ? visible : buffer;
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
    let lane: Set<RenderTask> | undefined;
    const schedule = () => {
      if (tasks.size && lane && !disposed) {
        lane.add(run);
        requestFlush();
      }
    };
    function run() {
      const task = tasks.values().next().value;
      if (!task) return;
      tasks.delete(task);
      schedule();
      task();
    }
    return {
      add(task: RenderTask) {
        tasks.add(task);
        schedule();
      },
      delete(task: RenderTask) {
        tasks.delete(task);
        if (!tasks.size) lane?.delete(run);
      },
      update(inView: boolean, nearby: boolean) {
        lane?.delete(run);
        lane = inView ? visible : nearby ? buffer : undefined;
        schedule();
      },
      dispose() {
        lane?.delete(run);
        lane = undefined;
        tasks.clear();
      },
    };
  }

  return {
    createQueue,
    dispose() {
      disposed = true;
      if (frame !== undefined) cancelAnimationFrame(frame);
      visible.clear();
      buffer.clear();
    },
  };
}

export function useResultSettingsViewport(settings: Readonly<Ref<ResultRenderSettings>>) {
  type ApplySettings = (snapshot: ResultRenderSettings) => void;
  const scheduler = createRenderScheduler();
  type Row = {
    apply: ApplySettings;
    queue: ReturnType<typeof scheduler.createQueue>;
    visible: boolean;
    nearby: boolean;
  };
  const rows = new Map<Element, Row>();
  const active = new Set<Row>();

  const updateVisibility = (entries: IntersectionObserverEntry[], key: 'visible' | 'nearby', applyOnEnter = true) => {
    // Only the last record for a row matters if it crossed the edge more than once.
    const visibility = new Map<Row, boolean>();
    for (const { target, isIntersecting } of entries) {
      const row = rows.get(target);
      if (row) visibility.set(row, isIntersecting);
    }
    for (const [row, intersects] of visibility) {
      row[key] = intersects;
      row.queue.update(row.visible, row.nearby);
      if (row.visible || row.nearby) {
        const entering = !active.has(row);
        active.add(row);
        if (entering && applyOnEnter) row.apply(settings.value);
      } else {
        active.delete(row);
      }
    }
  };

  // scrollMargin 同时扩展嵌套滚动容器的裁剪区域；旧浏览器忽略它时仍按真实视口渲染。
  const observer = typeof IntersectionObserver === 'undefined'
    ? undefined
    : new IntersectionObserver(entries => updateVisibility(entries, 'visible'));
  const margins = { rootMargin: '160px 0px', scrollMargin: '160px 0px' };
  const prefetch = observer && new IntersectionObserver(entries => updateVisibility(entries, 'nearby'), margins);
  const stop = watch(settings, snapshot => {
    if (observer) updateVisibility(observer.takeRecords(), 'visible', false);
    if (prefetch) updateVisibility(prefetch.takeRecords(), 'nearby', false);
    for (const row of active) row.apply(snapshot);
  });

  return {
    settings,
    createQueue: scheduler.createQueue,
    observe(target: Element, apply: ApplySettings, queue = scheduler.createQueue()) {
      const row = { apply, queue, visible: !observer, nearby: false };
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
      };
    },
    dispose() {
      stop();
      observer?.disconnect();
      prefetch?.disconnect();
      scheduler.dispose();
      rows.clear();
      active.clear();
    },
  };
}

export type ResultSettingsViewport = ReturnType<typeof useResultSettingsViewport>;
