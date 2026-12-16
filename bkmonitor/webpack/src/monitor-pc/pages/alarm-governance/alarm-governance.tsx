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
import { Component, Ref } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { loadApp, mount, unload, unmount } from '@blueking/bk-weweb';

import { getAiWhaleHandle } from '@/components/ai-whale/ai-whale-bridge';
import aiWhaleStore from '@/store/modules/ai-whale';

import type { Vue3WewebData } from '@/types/weweb/weweb';

import './alarm-governance.scss';

const appTag = 'alarm-governance-app';
let mountSequence = 0;
Component.registerHooks(['beforeRouteLeave', 'beforeRouteUpdate']);

@Component
export default class AlarmGovernance extends tsc<object> {
  @Ref('container') container: HTMLElement;
  failed = false;
  disposed = false;
  cleanup?: () => void;
  guard?: (switchingSpace?: boolean) => Promise<boolean>;
  private instanceId = '';
  private entryUrl = '';

  created() {
    if (!customElements.get(appTag)) {
      customElements.define(
        appTag,
        class extends HTMLElement {
          connectedCallback() {
            if (!this.shadowRoot) this.attachShadow({ mode: 'open' });
          }
        }
      );
    }
  }

  mounted() {
    this.load();
  }

  async load() {
    this.failed = false;
    await this.$nextTick();
    if (this.disposed || this.instanceId) return;
    const dev = process.env.NODE_ENV === 'development';
    const host = dev ? `http://${process.env.devHost}:7002` : location.origin;
    const base = dev ? `${host}/` : `${host}${window.site_url}trace/`;
    // 同一业务和路由可以反复进入，用本次挂载的唯一 ID 识别已经过期的异步回调。
    const id = `${appTag}-${++mountSequence}`;
    this.instanceId = id;
    this.entryUrl = `${base}?bizId=${this.$store.getters.bizId}${location.hash}`;
    const current = () => !this.disposed && this.instanceId === id;
    const data: Vue3WewebData = {
      host,
      parentRoute: '/trace/',
      aiWhale: getAiWhaleHandle(),
      get enableAiAssistant() {
        return aiWhaleStore.enableAiAssistant;
      },
      setUnmountCallback: callback => {
        // 注册回调时主站可能已离开该页，此时立即释放迟到的子应用，避免覆盖新实例的清理函数。
        if (current()) this.cleanup = callback;
        else callback?.();
      },
      registerBeforeLeave: guard => {
        if (current()) this.guard = guard;
      },
    };
    try {
      const container = this.container.shadowRoot;
      await loadApp({
        url: this.entryUrl,
        id,
        container,
        data,
        setShadowDom: true,
        showSourceCode: false,
        scopeCss: true,
        scopeJs: true,
        scopeLocation: false,
      });
      if (!current()) return;
      mount(id, container, app => {
        // mount 会延后执行。此时相同 URL 可能已属于新实例，只清理本次回调持有的沙箱。
        if (!current()) app.unmount();
      });
    } catch {
      if (!current()) return;
      this.disposeApp();
      this.failed = true;
    } finally {
      if (!this.disposed) this.$store.commit('app/SET_ROUTE_CHANGE_LOADING', false);
    }
  }

  async beforeRouteLeave(_to, _from, next) {
    if ((await this.guard?.()) === false) next(false);
    else next();
  }

  async beforeSpaceChange() {
    return (await this.guard?.(true)) !== false;
  }

  beforeRouteUpdate(_to, _from, next) {
    this.$store.commit('app/SET_ROUTE_CHANGE_LOADING', false);
    next();
  }

  disposeApp() {
    const { instanceId, entryUrl, cleanup } = this;
    // 先让 current() 失效，再执行子应用清理，避免卸载期间重新注册离开守卫。
    this.instanceId = '';
    this.entryUrl = '';
    this.cleanup = undefined;
    this.guard = undefined;
    if (!instanceId) return;
    try {
      cleanup?.();
    } finally {
      unmount(instanceId);
      // bk-weweb 以 URL 缓存实例。离开本页和失败重试均需释放该实例对页面的引用。
      unload(entryUrl);
    }
  }

  beforeDestroy() {
    this.disposed = true;
    this.disposeApp();
  }

  render() {
    return (
      <div class='alarm-governance-host'>
        {this.failed ? (
          <div class='alarm-governance-failed'>
            <span>{this.$t('告警治理加载失败')}</span>
            <bk-button
              theme='primary'
              text
              onClick={this.load}
            >
              {this.$t('重试')}
            </bk-button>
          </div>
        ) : (
          <alarm-governance-app ref='container' />
        )}
      </div>
    );
  }
}
