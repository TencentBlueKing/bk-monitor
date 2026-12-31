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
import Vue from 'vue';

import { unload } from '@blueking/bk-weweb';
import { devAppOrigins, fetchDevAppOrigin } from 'monitor-common/utils/app-origin';

import type DevAppWaiting from '../components/dev-app-waiting/dev-app-waiting';
import type { DevApp } from 'monitor-common/utils/app-origin';

/** 等待当前工作区的目标应用。只有未启动时才展示提示并轮询，离开页面立即取消。 */
export function waitForDevApp(vm: Vue, app: DevApp, id?: string): Promise<boolean> {
  if (process.env.NODE_ENV !== 'development') return Promise.resolve(true);
  // Vue2 的 host/url computed 在 keep-alive 和手动重试时也要能读到最新端口。
  const origins = Vue.observable(devAppOrigins);
  return new Promise(resolve => {
    let waiting: DevAppWaiting;
    let timer: number;
    let request: AbortController;
    let finished = false;
    function finish(ready: boolean) {
      finished = true;
      window.clearTimeout(timer);
      request?.abort();
      vm.$off('hook:beforeDestroy', cancel);
      vm.$off('hook:deactivated', cancel);
      waiting?.$destroy();
      waiting?.$el.remove();
      resolve(ready);
    }
    function cancel() {
      finish(false);
    }
    async function check() {
      if (finished || request) return;
      window.clearTimeout(timer);
      request = new AbortController();
      const timeout = window.setTimeout(() => request.abort(), 4000);
      let host: string;
      try {
        host = await fetchDevAppOrigin(app, request.signal);
      } catch {
        // 服务查询失败与单个子应用未启动要给出不同的提示。
      } finally {
        window.clearTimeout(timeout);
      }
      if (finished) return;
      if (host) {
        origins[app] = host;
        // bk-weweb 会按 id 复用已卸载的实例，换端口时仅移除该实例原来的 URL 缓存。
        const cached = id && window.__getAppOrInstance__?.(id);
        if (cached && 'url' in cached && new URL(cached.url, location.href).origin !== host) unload(cached.url);
        finish(true);
        return;
      }
      if (!waiting) {
        vm.$store.commit('app/SET_ROUTE_CHANGE_LOADING', false);
        const Waiting = await import('../components/dev-app-waiting/dev-app-waiting')
          .then(module => module.default)
          .catch(() => null);
        if (finished) return;
        // 主站热重启期间提示组件也可能暂时不可用，下一次检测继续尝试。
        if (Waiting) {
          waiting = new Waiting({ parent: vm, propsData: { app, retry: check } });
          vm.$el.prepend(waiting.$mount().$el);
        }
      }
      if (waiting) waiting.failed = host === undefined;
      request = undefined;
      timer = window.setTimeout(check, 2000);
    }
    vm.$on('hook:beforeDestroy', cancel);
    vm.$on('hook:deactivated', cancel);
    check();
  });
}
