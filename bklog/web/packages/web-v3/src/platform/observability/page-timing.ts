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

import type { Router } from 'vue-router';

const STORAGE_KEY = 'bklog:slow-pages:v1';
const HISTORY_TTL = 24 * 60 * 60 * 1000;
const CAPACITY = 200;
const thresholds = {
  entry: 3000,
  preload: 3000,
  mount: 3000,
  fcp: 3000,
  'manage-shell': 3000,
  'manage-layout': 2000,
  'manage-content': 2000,
  route: 2000,
  'route-cleanup': Infinity,
  longtask: 500,
  api: 5000,
  asset: 2000,
};
type Phase = keyof typeof thresholds;
type Area = 'manage' | 'retrieve' | 'client-log-search' | 'other';
type Sample = {
  phase: Phase;
  area: Area;
  start: number;
  duration: number;
  requestStart?: number;
  responseStart?: number;
  unfinished?: boolean;
  inFlight?: number;
  cancelled?: number;
};
type Incident = { at: number; trigger: Sample; requests: number; recent: Sample[] };

// 仅保留固定分类。不要把 URL、路由参数、资源名或 PerformanceEntry 对象放进记录。
function areaOf(path: string): Area {
  const area = path.split(/[/?]/, 3)[1];
  return area === 'manage' || area === 'retrieve' || area === 'client-log-search' ? area : 'other';
}

export function createPageTiming(host: Window & typeof globalThis) {
  const { performance } = host;
  const ring: Sample[] = [];
  const observers: PerformanceObserver[] = [];
  const unbind: Array<() => void> = [];
  const loading = new Map<'manage-layout' | 'manage-content', Set<number>>();
  let preloadStart: number | undefined;
  let area = areaOf(host.location.hash.slice(1));
  let cursor = 0;
  let requests = 0;
  let pending: Sample | undefined;
  let timer: number | undefined;
  let history: Incident[] | undefined;

  const recent = () => ring.slice(cursor).concat(ring.slice(0, cursor));
  const incidents = () => {
    if (!history) {
      try {
        const saved = JSON.parse(host.sessionStorage.getItem(STORAGE_KEY) || '[]');
        history = Array.isArray(saved) ? saved.slice(-5) : [];
      } catch {
        history = [];
      }
    }
    const now = Date.now();
    history = history.filter(item => item?.at <= now && now - item.at < HISTORY_TTL);
    return history;
  };

  // 同一阻塞可能同时触发多条慢资源和长任务。合并写入，刷新时同步收尾。
  const flush = () => {
    if (!pending) return;
    host.clearTimeout(timer);
    const item = { at: Date.now(), trigger: pending, requests, recent: recent().slice(-24) };
    pending = undefined;
    history = [...incidents().slice(-4), item];
    try {
      host.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(history));
    } catch {
      // 禁用存储或配额耗尽时，仅保留当前页面的内存记录。
    }
  };

  const record = (phase: Phase, start: number, duration: number, resource?: PerformanceResourceTiming) => {
    const sample: Sample = {
      phase,
      area: phase.startsWith('manage-') ? 'manage' : area,
      start: Math.round(start),
      duration: Math.round(duration),
    };
    if (resource?.requestStart) sample.requestStart = Math.round(resource.requestStart);
    if (resource?.responseStart) sample.responseStart = Math.round(resource.responseStart);
    ring[cursor] = sample;
    cursor = (cursor + 1) % CAPACITY;
    if (duration > thresholds[phase]) {
      if (!pending) timer = host.setTimeout(flush, 500);
      if (!pending || duration > pending.duration) pending = sample;
    }
    return sample;
  };

  const consumeMark = ({ name, startTime, detail }: PerformanceMark) => {
    if (name === 'bklog:manage-shell') {
      record('manage-shell', 0, startTime);
    } else {
      const match = /^bklog:(manage-layout|manage-content)-(start|end)$/.exec(name);
      if (!match) return;
      const phase = match[1] as 'manage-layout' | 'manage-content';
      const starts = loading.get(phase) ?? new Set<number>();
      if (match[2] === 'start') {
        if (starts.size >= CAPACITY) starts.clear();
        starts.add(startTime);
        loading.set(phase, starts);
      } else {
        // 老浏览器没有 mark.detail，退回按开始顺序匹配。
        const start = Number.isFinite(detail) ? detail : starts.values().next().value;
        if (start !== undefined && start <= startTime) {
          starts.delete(start);
          record(phase, start, startTime - start);
        }
      }
    }
    performance.clearMarks?.(name);
  };

  const consume = (entries: PerformanceEntry[]) => {
    for (const entry of entries) {
      const { entryType, startTime, duration } = entry;
      if (entryType === 'resource') {
        const resource = entry as PerformanceResourceTiming;
        const type = resource.initiatorType;
        if (type === 'fetch' || type === 'xmlhttprequest') {
          requests++;
          record('api', startTime, duration, resource);
        } else if (type === 'script' || type === 'link' || type === 'css') {
          record('asset', startTime, duration, resource);
        }
      } else if (entryType === 'longtask') {
        record('longtask', startTime, duration);
      } else if (entryType === 'paint' && entry.name === 'first-contentful-paint') {
        record('fcp', 0, startTime);
      } else if (entryType === 'mark') {
        consumeMark(entry as PerformanceMark);
      }
    }
  };

  // buffered 补回入口模块执行前的资源和首绘。独立注册，老浏览器不支持某一类时不影响其他类别。
  record('entry', 0, performance.now());
  for (const type of ['resource', 'longtask', 'paint', 'mark']) {
    try {
      if (!host.PerformanceObserver?.supportedEntryTypes?.includes(type)) continue;
      const observer = new host.PerformanceObserver(list => consume(list.getEntries()));
      observer.observe({ type, buffered: true });
      observers.push(observer);
    } catch {
      // 浏览器可能支持 entryType 但不支持 buffered。
    }
  }
  const drain = () => observers.forEach(observer => consume(observer.takeRecords()));
  const onPageHide = () => {
    drain();
    // 用户可能在慢加载结束前就强刷，此时还没有资源结束事件。
    const now = performance.now();
    const capturePending = (phase: Phase, start: number) => {
      if (now - start > thresholds[phase]) record(phase, start, now - start).unfinished = true;
    };
    if (preloadStart !== undefined) capturePending('preload', preloadStart);
    loading.forEach((starts, phase) => starts.forEach(start => capturePending(phase, start)));
    flush();
  };
  host.addEventListener('pagehide', onPageHide);

  const api = {
    snapshot() {
      drain();
      return structuredClone({ recent: recent(), requests, pending, incidents: incidents() });
    },
    clear() {
      observers.forEach(observer => observer.takeRecords());
      ring.length = cursor = requests = 0;
      loading.clear();
      preloadStart = undefined;
      pending = undefined;
      history = [];
      host.clearTimeout(timer);
      try {
        host.sessionStorage.removeItem(STORAGE_KEY);
      } catch {
        // 仅清理内存。
      }
    },
  };
  return {
    api,
    recordCleanup(inFlight: number, cancelled: number) {
      const sample = record('route-cleanup', performance.now(), 0);
      sample.inFlight = inFlight;
      sample.cancelled = cancelled;
    },
    start(phase: 'preload' | 'mount') {
      const start = performance.now();
      if (phase === 'preload') preloadStart = start;
      return () => {
        if (phase === 'preload') preloadStart = undefined;
        record(phase, start, performance.now() - start);
      };
    },
    bindRouter(router: Router) {
      const starts = new WeakMap<object, number>();
      const before = router.beforeEach(to => {
        starts.set(to, performance.now());
      });
      const after = router.afterEach((to, _, failure) => {
        const start = starts.get(to);
        if (failure || start === undefined) return;
        area = areaOf(to.path);
        record('route', start, performance.now() - start);
      });
      unbind.push(before, after);
    },
    dispose() {
      unbind.splice(0).forEach(remove => remove());
      host.removeEventListener('pagehide', onPageHide);
      observers.forEach(observer => observer.disconnect());
      host.clearTimeout(timer);
    },
  };
}

function install() {
  if (typeof window === 'undefined' || !window.performance?.now) return;
  try {
    const timing = createPageTiming(window);
    Object.defineProperty(window, '__BKLOG_PAGE_TIMING__', { value: timing.api, configurable: true });
    return timing;
  } catch {
    // 诊断能力不可用不得阻塞应用初始化。
  }
}

export const pageTiming = install();
