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
import { getAiWhaleAccessContext, resolveAiWhaleAccess } from 'monitor-common/utils/ai-whale-access';

import type { AiWhaleHandle, AiWhaleInstance } from 'monitor-pc/components/ai-whale/types';

/** 主站提供的小鲸：子应用经 weweb 数据拿到，与主站同页的组件读全局变量 */
export const getHostAiWhale = () => window.__BK_WEWEB_DATA__?.aiWhale || window.__MONITOR_AI_WHALE__;

type LocalWhale = { el: HTMLElement; key: string; whale: Promise<AiWhaleInstance | null> };
let local: LocalWhale | null = null;
const localSubscribers = new Set<symbol>();

function disposeLocalWhale() {
  const previous = local;
  if (!previous) return;
  local = null;
  previous.el.remove();
  void previous.whale.then(whale => whale?.unmount());
}

const getLocalContext = () => {
  const context = getHostAiWhale() || window.__POWERED_BY_BK_WEWEB__ || window.__BK_WEWEB_DATA__?.enableAiAssistant === false
    ? null
    : getAiWhaleAccessContext(window.cc_biz_id || window.bk_biz_id);
  if (local && (!local.el.isConnected || local.key !== context?.key)) disposeLocalWhale();
  return context;
};

/** 跨应用开关由宿主通知。独立页先隐藏入口，基本上下文及两份名单均就绪后再显示。 */
export const subscribeAiWhaleEntryEnabled = (listener: (enabled: boolean) => void) => {
  const host = getHostAiWhale();
  if (host?.subscribeEntryEnabled) return host.subscribeEntryEnabled(listener);
  if (host || window.__POWERED_BY_BK_WEWEB__) {
    listener(Boolean(host && window.__BK_WEWEB_DATA__?.enableAiAssistant === true));
    return;
  }

  listener(false);
  const context = getLocalContext();
  if (!context) return;
  const token = Symbol();
  localSubscribers.add(token);
  void resolveAiWhaleAccess(context).then(allowed => {
    if (!localSubscribers.has(token) || !allowed || context.key !== getLocalContext()?.key) return;
    // 先注册共享实例，让首次划词和首次诊断都能拿到同一份侧栏及会话。
    mountLocalWhale(context);
    listener(true);
  });
  return () => {
    localSubscribers.delete(token);
    if (!localSubscribers.size) disposeLocalWhale();
  };
};

const mountLocalWhale = (context: NonNullable<ReturnType<typeof getLocalContext>>) => {
  if (local) return local.whale;

  const el = document.createElement('div');
  document.body.appendChild(el);
  const whale = import('./mount-ai-whale').then(({ mountAiWhale }) => {
    if (!el.isConnected || getLocalContext()?.key !== context.key) return null;
    return mountAiWhale(el, {
      entryEnabled: true,
      standalone: true,
      canToggle: () => el.isConnected && getLocalContext()?.key === context.key,
      getBizId: () => context.bizId,
    });
  }).catch(() => {
    if (local?.el === el) local = null;
    el.remove();
    return null;
  });
  local = { el, key: context.key, whale };
  return whale;
};

const getLocalWhale = async (mount: boolean): Promise<AiWhaleInstance | null> => {
  const context = getLocalContext();
  if (!context || (!mount && !local) || !(await resolveAiWhaleAccess(context))) return null;
  if (getLocalContext()?.key !== context.key) return null;
  return local?.whale ?? (mount ? mountLocalWhale(context) : null);
};

const availableHost = (host: AiWhaleHandle) =>
  host.subscribeEntryEnabled || window.__BK_WEWEB_DATA__?.enableAiAssistant === true ? host : null;

export const getAiWhale = (): Promise<AiWhaleHandle | null> => {
  const host = getHostAiWhale();
  return host ? Promise.resolve(availableHost(host)) : getLocalWhale(true);
};

/** 已有的小鲸实例；应用内还没挂载时返回 null，不触发挂载 */
export const getExistingAiWhale = (): null | Promise<AiWhaleHandle | null> => {
  const host = getHostAiWhale();
  if (host) return Promise.resolve(availableHost(host));
  return local ? getLocalWhale(false) : null;
};
