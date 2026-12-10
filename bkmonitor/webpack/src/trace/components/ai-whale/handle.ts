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
import type { AiWhaleHandle, AiWhaleInstance } from 'monitor-pc/components/ai-whale/types';

/** 主站提供的小鲸：子应用经 weweb 数据拿到，与主站同页的组件读全局变量 */
export const getHostAiWhale = () => window.__BK_WEWEB_DATA__?.aiWhale || window.__MONITOR_AI_WHALE__;

/** 跨应用的 Vue2 状态不能被 Vue3 直接追踪。独立详情没有宿主，保留本地按需诊断。 */
export const subscribeAiWhaleEntryEnabled = (listener: (enabled: boolean) => void) => {
  const host = getHostAiWhale();
  if (host?.subscribeEntryEnabled) return host.subscribeEntryEnabled(listener);
  const configured = window.__BK_WEWEB_DATA__?.enableAiAssistant;
  listener(configured !== false && (!window.__POWERED_BY_BK_WEWEB__ || Boolean(host && configured)));
};

let local: null | { el: HTMLElement; whale: Promise<AiWhaleInstance> } = null;

/** 没有主站小鲸时（独立访问、分享页等）在当前应用内挂载一个 */
const mountLocalWhale = () => {
  // 子应用卸载后节点会脱离页面，需要重新挂载
  if (local?.el.isConnected) return local.whale;
  local?.whale.then(whale => whale.unmount());
  const el = document.createElement('div');
  document.body.appendChild(el);
  const whale = import('./mount-ai-whale').then(({ mountAiWhale }) =>
    mountAiWhale(el, { getBizId: () => window.cc_biz_id || window.bk_biz_id })
  );
  local = { el, whale };
  return whale;
};

export const getAiWhale = (): Promise<AiWhaleHandle> => {
  const host = getHostAiWhale();
  return host ? Promise.resolve(host) : mountLocalWhale();
};

/** 已有的小鲸实例；应用内还没挂载时返回 null，不触发挂载 */
export const getExistingAiWhale = (): null | Promise<AiWhaleHandle> => {
  const host = getHostAiWhale();
  if (host) return Promise.resolve(host);
  return local?.el.isConnected ? local.whale : null;
};
