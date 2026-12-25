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

import { onActivated, onDeactivated, onScopeDispose, shallowReactive, watch } from 'vue';
import type { RouteLocationNormalized, Router } from 'vue-router';
import useRoute from '@/shared/composables/use-route';

type Detector = { hasChanges: () => boolean };
type Route = ReturnType<typeof useRoute>;

// 导航栏和页面共享同一个 Router 的响应式 route，不跨应用共享表单状态。
const activePages = new WeakMap<Route, Set<Detector>>();

function detectorsFor(route: Route) {
  let active = activePages.get(route);
  if (!active) {
    active = shallowReactive(new Set<Detector>());
    activePages.set(route, active);
  }
  return active;
}

export function usePageChangeDetector(detector: Detector) {
  const active = detectorsFor(useRoute());
  const register = () => active.add(detector);
  const unregister = () => active.delete(detector);
  register();
  onActivated(register);
  onDeactivated(unregister);
  onScopeDispose(unregister);
}

/** 无法可靠比较时保留提示；未注册页面仅在切空间时使用原有的详情页兜底。 */
export function pageHasChanges(route: Route): boolean {
  const active = activePages.get(route);
  if (!active?.size) return route.meta.readOnlyDetail !== true;
  try {
    for (const detector of active) {
      if (detector.hasChanges() !== false) return true;
    }
    return false;
  } catch {
    return true;
  }
}

// 与管理页重建视图使用同一个编辑对象标识。切换存储 tab、补齐 bizId 等不会销毁表单。
export function formRouteKey(route: RouteLocationNormalized) {
  const { type, collectorId, step, typeKey, hl, indexSetId } = route.query;
  const collection = route.name === 'collectAdd' || route.name === 'collectEdit';
  return JSON.stringify([
    route.path, hl === '1',
    ...(collection ? [type, collectorId, indexSetId, step, route.params.collectorId || type === 'clone' ? typeKey : null] : []),
    ...(route.name === 'collectMasking' ? [typeKey] : []),
  ]);
}

type AskLeave = (options: { confirmFn: () => void; cancelFn: () => void }) => { close: () => void };

/** 在懒加载和重定向完成后只决策一次，不把一次同意存成下一次导航可以复用的标志。 */
export function bindPageLeaveGuard(
  router: Router,
  route: Route,
  currentSpace: () => { spaceUid?: string; bkBizId?: string | number },
  ask: AskLeave,
  events: EventTarget = window,
) {
  const active = detectorsFor(route);
  const unload = (event: Event) => {
    if (active.size && pageHasChanges(route)) event.preventDefault();
  };
  const stopUnload = watch(() => active.size > 0, enabled => {
    if (enabled) events.addEventListener('beforeunload', unload);
    else events.removeEventListener('beforeunload', unload);
  }, { immediate: true, flush: 'sync' });

  let cancelPending: ((superseded: boolean) => void) | undefined;
  // 新导航已替换 pendingLocation。让 Router 将旧导航判为 cancelled；
  // 若返回 false，它会按用户拒绝处理，额外回退一次浏览器历史。
  const stopStart = router.beforeEach(() => { cancelPending?.(true); });
  const stopGuard = router.beforeResolve((to, from) => {
    const { spaceUid, bkBizId } = currentSpace();
    const switching = to.query.spaceUid != null
      ? to.query.spaceUid !== spaceUid
      : to.query.bizId != null && String(bkBizId) !== to.query.bizId;
    if (!switching && from.name === to.name && formRouteKey(from) === formRouteKey(to)) return;
    if (!active.size && !(switching && from.meta.needBack)) return;
    if (!pageHasChanges(route)) return;
    return new Promise<boolean>(resolve => {
      const finish = (allowed: boolean) => {
        if (cancelPending !== cancel) return;
        cancelPending = undefined;
        resolve(allowed);
      };
      const cancel = (superseded: boolean) => {
        finish(superseded);
        dialog.close();
      };
      const dialog = ask({ confirmFn: () => finish(true), cancelFn: () => finish(false) });
      cancelPending = cancel;
    });
  });
  return () => {
    cancelPending?.(false);
    stopStart();
    stopGuard();
    stopUnload();
    events.removeEventListener('beforeunload', unload);
  };
}
