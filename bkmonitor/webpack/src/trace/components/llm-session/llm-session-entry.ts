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
import i18n, { isEn } from '../../i18n/i18n';
import { createApp } from 'vue';

import { provideGlobalConfig } from 'bkui-vue';
import { en, zhCn } from 'bkui-vue/lib/locale';

import { applyRuntimeClassPrefix, RUNTIME_CLASS_PREFIX } from '../../common/class-prefix';
import LlmSession from './llm-session';

import type { LlmSessionHandle, LlmSessionMountOptions } from './mount-options';

applyRuntimeClassPrefix();

/** 只读会话没有聊天客户端、路由或全局会话状态，每次打开都从当前应用的接口读取。 */
export function mountLlmSession(el: HTMLElement, { props, onEvent }: LlmSessionMountOptions): LlmSessionHandle {
  const app = createApp(LlmSession, {
    context: props,
    onSessionStatus: status => onEvent('sessionStatus', status),
    onViewTrace: traceId => onEvent('viewTrace', traceId),
  });
  provideGlobalConfig({ prefix: RUNTIME_CLASS_PREFIX, locale: isEn ? en : zhCn }, app);
  app.use(i18n);
  app.mount(el);
  return Object.freeze({ unmount: () => app.unmount() });
}
