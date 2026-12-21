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

import { onActivated, onDeactivated, onScopeDispose } from 'vue';
import useRoute from '@/shared/composables/use-route';

type Detector = { hasChanges: () => boolean };
type Route = ReturnType<typeof useRoute>;

// 导航栏和页面共享同一个 Router 的响应式 route，不跨应用共享表单状态。
const activePages = new WeakMap<Route, Set<Detector>>();

export function usePageChangeDetector(detector: Detector) {
  const route = useRoute();
  const active = activePages.get(route) ?? new Set<Detector>();
  activePages.set(route, active);
  const register = () => active.add(detector);
  const unregister = () => active.delete(detector);
  register();
  onActivated(register);
  onDeactivated(unregister);
  onScopeDispose(unregister);
}

/** 仅供已有的切空间提示读取；页面未加载、未接入或无法判断时不能放弃草稿。 */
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
