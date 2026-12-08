/* eslint-disable perfectionist/sort-imports */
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

import './public-path';
import { initRumWeb } from './rum-web';
import 'monitor-common/polyfill';

import i18n from './i18n/i18n';
import Vue from 'vue';

import './common/import-magicbox-ui';
import 'monitor-static/svg-icons';
import 'monitor-ui/directive/index';

import Api from 'monitor-api/api';
import Axios from 'monitor-api/axios/axios';
import { type VueInstance, setVue } from 'monitor-api/utils/index';
import { immediateRegister } from 'monitor-common/service-worker/service-worker';
import { getUrlParam, parseBizId } from 'monitor-common/utils';
import { isAidevEmbed } from 'monitor-common/utils/global-feature-map';
import {
  applyBasicSpaceContext,
  assignWindowField,
  getBasicSpaceContext,
  hydrateSpaceDirectory,
  initializeSpaceEntry,
  isAidevPermissionPending,
} from 'monitor-common/utils/space-entry';
import { initIframeBroadcast } from 'monitor-common/utils/iframe-bridge';

import './common/global-login';
import { userDisplayNameConfigure } from './common/user-display-name';
import AidevPermissionPending from './components/aidev-permission-pending/aidev-permission-pending';
import { updateTimezone } from './i18n/dayjs';
import App from './pages/app';
import router from './router/router';
import Authority from './store/modules/authority';
import store from './store/store';

import './static/css/global.scss';
import './static/css/reset.scss';
import 'monitor-static/icons/monitor-icons.css';
// import './tailwind.css';
// todo: 子应用externals
// import './common/externals';
// 复用已创建的 Router，在首个上下文请求与 Vue 挂载前启动 RUM。
const rumWeb = initRumWeb(router, store, Axios.defaults.baseURL);

// app 标识
window.source_app = 'monitor';
// 全局图表数量变量
window.slimit = 500;
window.AJAX_URL_PREFIX = '/apm_log_forward/bklog/api/v1';
Vue.config.ignoredElements = ['custom-incident-detail'];
setVue(Vue as VueInstance);
// 被第三方 iframe 嵌入时向父页面广播路由变化；微前端子应用与主壳共享 history，只需在顶层注册一次
if (!window.__POWERED_BY_BK_WEWEB__) {
  initIframeBroadcast();
}
const hasRouteHash = getUrlParam('routeHash');
const spaceUid = getUrlParam('space_uid');
const bizId = parseBizId(getUrlParam('bizId'));
if (process.env.NODE_ENV === 'development') {
  window.site_url = '/';
}
// 通知人可无权限进入事件详情 / 告警中心详情
if (hasRouteHash) {
  let url = `${location.origin}${location.pathname}?bizId=${bizId}${
    hasRouteHash.match(/^#/) ? hasRouteHash : `#/${hasRouteHash}`
  }`;
  /* 如果包含批量操作则需要将batchAction带过去 */
  const hasBatchAction = getUrlParam('batchAction');
  if (hasBatchAction) {
    url = `${url}&batchAction=${hasBatchAction}`;
  }
  location.href = url;
} else {
  const pathname = `${window.location.pathname}`;
  if (process.env.APP !== 'external' && !window.__POWERED_BY_BK_WEWEB__ && pathname !== window.site_url) {
    location.pathname = window.site_url || '/';
  } else {
    const appLoadingNode: HTMLDivElement = document.body.querySelector('#__app_loading__');
    getBasicSpaceContext()
      .then(data => {
        if (appLoadingNode) {
          appLoadingNode.style.display = 'none';
        }
        applyBasicSpaceContext(data);
        // username 异步就绪后补充到 RUM 上报的 user.id
        rumWeb?.setUser({ id: window.username });

        updateTimezone(data.USER_TIME_ZONE);
        // 空间初始化会改写无权限入口的 hash，提前保留 APM 深链供用户刷新重试。
        if (
          isAidevEmbed() &&
          router.match(location.hash.slice(1)).meta?.navId === 'apm-home' &&
          isAidevPermissionPending(data)
        ) {
          new Vue({
            el: '#app',
            i18n,
            render: h => h(AidevPermissionPending),
          });
          return;
        }
        const bizId = initializeSpaceEntry(data);
        if (bizId === false) return;
        userDisplayNameConfigure();
        window.enable_ai_assistant = true;
        // document.title = window.page_title;
        store.commit('app/SET_APP_STATE', {
          userName: window.user_name,
          isSuperUser: window.is_superuser,
          bizId: window.cc_biz_id,
          bizList: window.space_list,
          csrfCookieName: window.csrf_cookie_name || [],
          siteUrl: window.site_url,
          maxAvailableDurationLimit: window.max_available_duration_limit,
          cmdbUrl: window.bk_cc_url,
          bkLogSearchUrl: window.bk_log_search_url,
          bkUrl: window.bk_url,
          bkNodeManHost: window.bk_nodeman_host,
          enable_cmdb_level: !!window.enable_cmdb_level,
          bkPaasHost: window.bk_paas_host,
          jobUrl: window.bk_job_url,
          k8sV2EnableList: (!data.K8S_V2_BIZ_LIST?.length ? [] : data.K8S_V2_BIZ_LIST).slice(),
          defaultBizId: window.default_biz_id || '',
        });
        const { $el: root } = new Vue({
          el: '#app',
          router,
          store,
          i18n,
          beforeDestroy() {
            void rumWeb?.shutdown();
          },
          render: h => h(App),
        });
        Vue.prototype.$bus = new Vue();
        Vue.prototype.$platform = window.platform;
        Vue.prototype.$api = Api;
        Vue.prototype.$http = Axios;
        Vue.prototype.$ELEMENT = { size: '', zIndex: 3000 };
        Vue.prototype.$authorityStore = Authority;
        hydrateSpaceDirectory(
          bizList => store.commit('app/SET_APP_STATE', { bizList }),
          window,
          window.__POWERED_BY_BK_WEWEB__ ? () => root.isConnected : undefined
        );
        Api.model
          .enhancedContext({
            space_uid: spaceUid || undefined,
            bk_biz_id: bizId,
            context_type: 'extra',
          })
          .then(data => {
            assignWindowField(data);
            store.commit('app/SET_APP_STATE', {
              collectingConfigFileMaxSize: data.COLLECTING_CONFIG_FILE_MAXSIZE,
            });
          });
      })
      .catch(e => console.error(e))
      .finally(() => {
        immediateRegister();
        appLoadingNode?.remove();
      });
  }
}
