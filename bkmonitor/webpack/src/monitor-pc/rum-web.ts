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

import { BkRumWeb } from '@blueking/rum-web';

import type VueRouter from 'vue-router';
import type { Store } from 'vuex';

/** 机器人信息轮询接口：不采集、不计入页面活动窗口 */
const ROBOT_INFO_URL = 'commons/fetch_robot_info/';

/**
 * 按 pathname 末尾排除轮询请求。host、静态资源前缀、query、hash 不影响判断。
 * 新增排除项时只追加路径，并同时作用于请求采集与页面活动窗口。
 */
const IGNORED_POLLING_PATHS = ['/static_version.txt', '/notice/announcements'];
const SHARE_TOKEN_PATH = /(\/share\/)[^/]+/gi;

const isIgnoredPollingUrl = (url: string): boolean => {
  try {
    const pathname = new URL(url, window.location.href).pathname.replace(/\/+$/, '');
    return IGNORED_POLLING_PATHS.some(path => pathname.endsWith(path));
  } catch {
    return false;
  }
};

const redactRumUrl = (url: string): string => {
  if (!url) return '';
  try {
    const parsed = new URL(url, window.location.href);
    parsed.username = '';
    parsed.password = '';
    parsed.search = '';
    // 分享凭据既可能在 pathname 中，也可能在 hash 路由中。
    parsed.pathname = parsed.pathname.replace(SHARE_TOKEN_PATH, '$1***');
    // 分开处理 hash 路径和原始 query，保留重复参数及编码，丢弃页内锚点。
    const hashRoute = parsed.hash.match(/^(#!?\/[^?#]*)(\?[^#]*)?/);
    parsed.hash = hashRoute ? hashRoute[1].replace(SHARE_TOKEN_PATH, '$1***') + (hashRoute[2] || '') : '';
    return parsed.href;
  } catch {
    return '';
  }
};

export let rumWeb: BkRumWeb | undefined;

const getComponentStack = (vm: null | Vue) => {
  const names: string[] = [];
  for (let component = vm; component && names.length < 20; component = component.$parent) {
    names.push(component.$options.name || 'AnonymousComponent');
  }
  return names.join('\n');
};

// 初始化蓝鲸 RUM 上报 SDK，仅在后端下发 window.rum.enabled 且提供 endpoint 时启用
export const initRumWeb = (router: VueRouter, store: Store<unknown>, apiBaseUrl?: string): BkRumWeb | undefined => {
  if (rumWeb) return rumWeb;
  if (!window.rum?.enabled || !window.rum.endpoint?.trim()) return;

  const cleanupCallbacks: Array<() => void> = [];
  const apiBase = apiBaseUrl ? new URL(apiBaseUrl, window.location.href) : undefined;
  const apiPath = apiBase?.pathname.replace(/\/+$/, '');
  let appReadyReported = false;

  // 构造后默认 autoStart；session.sampleRate 默认 1（全量）
  const instance: BkRumWeb = new BkRumWeb({
    application: {
      name: 'bk-monitor',
      environment: process.env.NODE_ENV,
      version: window.footer_version,
    },
    transport: {
      endpoint: window.rum.endpoint,
      token: window.rum.token,
    },
    privacy: {
      redactUrl: redactRumUrl,
    },
    tracking: {
      view: {
        // SDK 会分别查询本次与上次导航的 URL，按传入的 hash 匹配路由记录。
        getUrlTemplate(url) {
          const { hash, pathname } = new URL(url, window.location.href);
          const path = hash.match(/^#!?(\/[^?#]*)/)?.[1] || pathname;
          const { matched } = router.match(path);
          return matched[matched.length - 1]?.path || '/';
        },
        // 轮询类请求不延长 View Loading Time
        excludedActivityUrls: [ROBOT_INFO_URL, isIgnoredPollingUrl],
      },
      request: {
        excludedUrls: [ROBOT_INFO_URL, isIgnoredPollingUrl],
        // 复用 Axios 的实际 API 基地址，跨域仅放行该路径及其子路径。
        allowedTracingUrls(url) {
          try {
            const { origin, pathname } = new URL(url, window.location.href);
            if (origin === window.location.origin) return true;
            return origin === apiBase?.origin && (pathname === apiPath || pathname.startsWith(`${apiPath}/`));
          } catch {
            return false;
          }
        },
        // 请求模板取自原始 URL，需单独屏蔽分享凭据。
        getUrlTemplate(url) {
          const { pathname } = new URL(url, window.location.href);
          const template = pathname.replace(SHARE_TOKEN_PATH, '$1:token');
          return template !== pathname ? template : undefined;
        },
      },
      blankScreen: {
        // Vue 2 挂载后会替换 #app，只检查路由内容，避免常驻导航掩盖白屏。
        rootSelector: '.bk-monitor .page-container',
      },
      longTask: true,
      cspViolation: true,
      websocket: true,
    },
    context: {
      user: { id: window.username },
    },
    extensions: {
      plugins: [
        {
          name: 'monitor-vue-context',
          init() {
            let active = true;
            let previousBizId: number | undefined;
            const trackBusinessSwitch = (reportSwitch = false) => {
              const rawBizId = store.getters.bizId;
              const bizId =
                rawBizId !== '' && rawBizId != null && Number.isFinite(Number(rawBizId)) ? Number(rawBizId) : undefined;
              if (reportSwitch && previousBizId !== undefined && bizId !== undefined && bizId !== previousBizId) {
                instance.reportAction({
                  name: 'switch_business',
                  attributes: { 'bk.previous_biz_id': previousBizId, 'bk.target_biz_id': bizId },
                });
              }
              previousBizId = bizId;
            };
            trackBusinessSwitch();
            cleanupCallbacks.push(
              store.subscribe(mutation => {
                if (mutation.type === 'app/SET_BIZ_ID' || mutation.type === 'app/SET_APP_STATE') {
                  trackBusinessSwitch(mutation.type === 'app/SET_BIZ_ID');
                }
              })
            );

            const previousErrorHandler = Vue.config.errorHandler;
            const errorHandler: typeof Vue.config.errorHandler = (error, vm, info) => {
              try {
                instance.reportCustomEvent({
                  name: 'vue_error',
                  error: error instanceof Error ? error : new Error(String(error)),
                  attributes: {
                    'error.framework': 'vue',
                    'vue.info': info,
                    'vue.component_stack': getComponentStack(vm),
                  },
                });
              } finally {
                if (previousErrorHandler) previousErrorHandler.call(null, error, vm, info);
                else window.console.error(error);
              }
            };
            Vue.config.errorHandler = errorHandler;
            cleanupCallbacks.push(() => {
              active = false;
              if (Vue.config.errorHandler === errorHandler) Vue.config.errorHandler = previousErrorHandler;
            });

            // 首次导航完成且 Vue 更新 DOM 后记录里程碑；撤权/卸载后的回调不补报。
            router.onReady(() => {
              void Vue.nextTick(() => {
                if (!active || appReadyReported || !instance.isViewActive()) return;
                appReadyReported = true;
                instance.reportCustomEvent({ name: 'app_ready' });
              });
            });
          },
          shutdown() {
            while (cleanupCallbacks.length) cleanupCallbacks.pop()?.();
          },
        },
      ],
    },
  });
  rumWeb = instance;
  return instance;
};
