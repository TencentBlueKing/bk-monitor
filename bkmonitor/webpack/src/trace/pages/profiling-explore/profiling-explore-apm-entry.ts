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
import { createApp, defineComponent, h, shallowReactive } from 'vue';

import { Message, provideGlobalConfig } from 'bkui-vue';
import { en, zhCn } from 'bkui-vue/lib/locale';
import Api from 'monitor-api/api';
import { userDisplayNameConfigure } from 'monitor-pc/common/user-display-name';
import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';

import { applyRuntimeClassPrefix, RUNTIME_CLASS_PREFIX } from '../../common/class-prefix';
import directives from '../../directive';
import { useAppStore } from '../../store/modules/app';
import { useAppReadonlyProvider } from '../provider';
import ProfilingExploreApm from './profiling-explore-apm';

import type { SelectionRange } from './types';
import type { ProfilingApplicationSnapshot, ProfilingExploreHandle, ProfilingExploreMountOptions } from './types/apm';

import '@blueking/tdesign-ui/vue3/index.css';
import 'monitor-static/icons/monitor-icons.css';
import 'monitor-static/styles/skeleton.scss';

applyRuntimeClassPrefix();

export function mountProfilingExplore(el: HTMLElement, options: ProfilingExploreMountOptions): ProfilingExploreHandle {
  userDisplayNameConfigure();
  const context = shallowReactive({ ...options.props });
  const pinia = createPinia();
  const store = useAppStore(pinia);
  store.bizId = context.bizId;
  let disposed = false;
  const root = defineComponent({
    name: 'ProfilingExploreBridge',
    setup() {
      useAppReadonlyProvider(context.readonly);
      return () =>
        h(ProfilingExploreApm, {
          context,
          onQueryChange: (value: ProfilingApplicationSnapshot) => {
            if (!disposed) options.onEvent('queryChange', value);
          },
          onTimeRangeChange: (range: SelectionRange) => {
            if (!disposed && !context.lockTimeRange) options.onEvent('timeRangeChange', range);
          },
        });
    },
  });
  const app = createApp(root);
  provideGlobalConfig({ prefix: RUNTIME_CLASS_PREFIX, locale: isEn ? en : zhCn }, app);
  // 通用组件需要 router 注入，真实的地址栏只由 APM 的 CommonPage 写入。
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/:pathMatch(.*)*', component: { render: () => null } }],
  });
  app.use(i18n).use(pinia).use(router).use(directives);
  app.config.globalProperties.$api = Api;
  app.config.globalProperties.$Message = Message;
  app.mount(el);

  return Object.freeze({
    update: (props: Partial<ProfilingExploreMountOptions['props']>) => {
      if (disposed) return;
      Object.assign(context, props);
      store.bizId = context.bizId;
    },
    unmount: () => {
      if (disposed) return;
      disposed = true;
      app.unmount();
    },
  });
}
