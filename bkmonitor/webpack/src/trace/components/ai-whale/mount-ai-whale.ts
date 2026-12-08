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
import i18n from '../../i18n/i18n';
import { createApp } from 'vue';

import { Message, provideGlobalConfig } from 'bkui-vue';
import Api from 'monitor-api/api';
import { createPinia, getActivePinia, setActivePinia } from 'pinia';

import directives from '../../directive/index';
import AiWhale, { type AiWhaleExposed } from './ai-whale';

import type { AiWhaleInstance, AiWhaleMountOptions } from 'monitor-pc/components/ai-whale/types';

/**
 * 在指定节点挂载小鲸。整个页面只应有一个实例，对话历史由它统一持有。
 */
export function mountAiWhale(el: HTMLElement, options: AiWhaleMountOptions): AiWhaleInstance {
  const app = createApp(AiWhale, {
    entryEnabled: options.entryEnabled,
    getBizId: options.getBizId,
    getRouteName: options.getRouteName,
    onVisibleChange: options.onVisibleChange,
  });
  if (options.prefix) provideGlobalConfig({ prefix: options.prefix }, app);
  // 在页面里再起一个应用会切走全局 activePinia，挂载完换回页面原有的
  const pagePinia = getActivePinia();
  app.use(i18n);
  app.use(createPinia());
  app.use(directives);
  app.config.globalProperties.$api = Api;
  app.config.globalProperties.$Message = Message;
  // 临时诊断：打印小鲸内部最初的异常和组件链路，定位后移除
  const nameOf = (options: { __name?: string; name?: string }) => options.name || options.__name || '匿名组件';
  const findUnmounted = (vnode: any, trail: string[], found: string[]) => {
    if (!vnode || typeof vnode !== 'object') return found;
    if (vnode.component) {
      const next = [...trail, nameOf(vnode.component.type)];
      if (!vnode.component.update) found.push(next.join(' > '));
      findUnmounted(vnode.component.subTree, next, found);
    } else if (Array.isArray(vnode.children)) {
      for (const child of vnode.children) findUnmounted(child, trail, found);
    }
    return found;
  };
  app.config.errorHandler = (error, vm, info) => {
    const path: string[] = [];
    for (let current = vm; current; current = current.$parent) path.unshift(nameOf(current.$options));
    console.error(`[ai-whale] ${info} @ ${path.join(' > ')}`, error);
    if (String(error).includes('instance.update')) {
      console.error(`[ai-whale] 未挂载完成: ${findUnmounted((el as any)._vnode, [], []).join(' | ')}`);
    }
  };
  const whale = app.mount(el) as unknown as AiWhaleExposed;
  setActivePinia(pagePinia);

  const instance: AiWhaleInstance = {
    close: () => whale.close(),
    diagnoseAlert: alertOptions => whale.diagnoseAlert(alertOptions),
    dock: dockOptions => whale.dock(dockOptions),
    open: () => whale.open(),
    registerSidebar: target => whale.registerSidebar(target),
    reset: () => whale.reset(),
    sendMessage: content => whale.sendMessage(content),
    sendShortcut: shortcut => whale.sendShortcut(shortcut),
    setEntryEnabled: enabled => whale.setEntryEnabled(enabled),
    toggle: () => whale.toggle(),
    unmount: () => app.unmount(),
  };
  return Object.freeze(instance);
}
