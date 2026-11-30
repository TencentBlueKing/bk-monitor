/* eslint-disable perfectionist/sort-imports */
/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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

import './public-path';
import 'monitor-common/polyfill';

import i18n from './i18n/i18n';
import { createApp } from 'vue';

import Api from 'monitor-api/api';
import { type VueInstance, setVue } from 'monitor-api/utils/index';
import { immediateRegister } from 'monitor-common/service-worker/service-worker';
import { getUrlParam } from 'monitor-common/utils';
import {
  applyBasicSpaceContext,
  assignWindowField,
  getBasicSpaceContext,
  hydrateSpaceDirectory,
  initializeSpaceEntry,
} from 'monitor-common/utils/space-entry';

import { bkUiMessage } from './common/message';
import directives from './directive/index';
import App from './pages/app';
import router from './router/router';
import { useAppStore } from './store/modules/app';
import { useAuthorityStore } from './store/modules/authority';
import store from './store/store';
import 'monitor-pc/common/global-login';
import 'monitor-pc/common/user-display-name';

import './static/scss/global.scss';
import 'monitor-pc/static/css/reset.scss';
import 'monitor-static/icons/monitor-icons.css';
import '@blueking/tdesign-ui/vue3/index.css';
import { userDisplayNameConfigure } from 'monitor-pc/common/user-display-name';

// import 'monitor-pc/tailwind.css';
window.source_app = 'trace';
const spaceUid = getUrlParam('space_uid');
if (process.env.NODE_ENV === 'development') {
  window.site_url = '/';
}
if (window.__POWERED_BY_BK_WEWEB__) {
  const app = createApp(App);
  setVue(app as VueInstance);
  app.use(store).use(router).use(i18n).use(directives).mount('#app');
  app.config.globalProperties = {
    $api: Api,
    $Message: bkUiMessage,
    $authorityStore: useAuthorityStore(),
  } as any;
  const container = document.getElementById('app');
  const stopDirectory = hydrateSpaceDirectory(
    spaces => {
      useAppStore().bizList = spaces;
    },
    window.rawWindow,
    () => container?.isConnected === true
  );
  // 微前端模式下，主动卸载当前 vue 实例
  window.__BK_WEWEB_DATA__?.setUnmountCallback?.(() => {
    stopDirectory?.();
    app.unmount();
  });
} else {
  getBasicSpaceContext()
    .then(data => {
      applyBasicSpaceContext(data);
      if (initializeSpaceEntry(data) === false) return;
      userDisplayNameConfigure();
      const app = createApp(App);
      setVue(app as VueInstance);
      app.use(store).use(router).use(i18n).use(directives).mount('#app');
      app.config.globalProperties = {
        $api: Api,
        $Message: bkUiMessage,
        $authorityStore: useAuthorityStore(),
      } as any;
      hydrateSpaceDirectory(spaces => {
        useAppStore().bizList = spaces;
      });
      Api.model
        .enhancedContext({
          space_uid: spaceUid || undefined,
          bk_biz_id: window.bk_biz_id,
          context_type: 'extra',
        })
        .then(data => {
          assignWindowField(data);
        });
    })
    .catch(e => console.error(e))
    .finally(() => {
      immediateRegister();
    });
}
