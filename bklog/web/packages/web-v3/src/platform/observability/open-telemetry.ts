/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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
import type { BkRumWeb, BkRumWebPrivacyConfig, BkRumWebUserContext } from '@blueking/rum-web';
import type { App, ComponentPublicInstance } from 'vue';
import type { Router } from 'vue-router';

import { parseRuntimeBoolean, readRuntimeFlag } from '@/shared/utils/runtime-flags';

/** 日志提取任务轮询：不采集、不计入页面活动窗口 */
const EXTRACT_POLLING_URL = 'log_extract/tasks/polling/';
const NOTICE_ANNOUNCEMENTS_URL = '/notice/announcements';
const SHARE_SEGMENT = /(\/share\/)(?!(?:create_or_update_token|get_share_params)(?=\/|$))[^/]+/g;
const SENSITIVE_QUERY = /([?&](?:token|bk_ticket|access_token)=)[^&#\s]+/gi;
const ERROR_ATTRIBUTES = [
  'error.message',
  'exception.message',
  'exception.stacktrace',
  'error.component_stack',
  'error.fingerprint',
  'long_task.script.invoker',
];

const normalizeEndpoint = (endpoint?: string) =>
  typeof endpoint === 'string' ? endpoint.trim().replace(/\/+$/, '').replace(/\/v1\/rum$/i, '') : '';

function parseUrl(url: string) {
  if (!url) return;
  try {
    return new URL(url, window.location.href);
  } catch {
    return undefined;
  }
}

const normalizePath = (path: string, shareSegment = ':linkId') =>
  path
    .replace(SHARE_SEGMENT, `$1${shareSegment}`)
    .replace(/\/[0-9a-f]{8}-[0-9a-f-]{27,}/gi, '/:id')
    .replace(/\/[0-9a-f]{16,}(?=\/|$)/gi, '/:id')
    .replace(/\/\d+(?=\/|$)/g, '/:id');

let attachedRouter: Router | undefined;

// Router 4 的 resolve 不执行重定向。只解析入口的默认目标，不触发导航或其他业务守卫。
function matchRoute(path: string) {
  const router = attachedRouter;
  if (!router) return;
  try {
    const route = router.resolve(path);
    let record = route.matched.at(-1);
    if (path === '/' && record?.redirect) {
      const target =
        typeof record.redirect === 'function' ? record.redirect(route, router.currentRoute.value) : record.redirect;
      record = router.resolve(target).matched.at(-1);
    }
    const template = record?.path;
    if (!template || template.includes(':pathMatch(.*)')) return;
    return template.length > 1 ? template.replace(/\/+$/, '') : template;
  } catch {
    return undefined;
  }
}

/** 开发态环境变量接口只下发 BKLOG_RUM_*，生产态 HTML 已注入 window.BKLOG_RUM */
export const hydrateRumWindow = () => {
  if (typeof window === 'undefined' || window.BKLOG_RUM) {
    return;
  }

  window.BKLOG_RUM = {
    enabled: readRuntimeFlag('BKLOG_RUM_ENABLED'),
    sdk: window.BKLOG_RUM_SDK || 'otlp',
    endpoint: window.BKLOG_RUM_ENDPOINT || '',
    token: window.BKLOG_RUM_TOKEN || '',
  };
};

/** 路由就绪前用低基数路径兜底；就绪后沿用 SDK 自动视图追踪，不再重复注册 afterEach。 */
export const getUrlTemplate = (url: string): string => {
  const parsed = parseUrl(url);
  if (!parsed) return '';
  const hashLocation = parsed.hash.replace(/^#!?/, '');
  const path = hashLocation.startsWith('/') ? parseUrl(hashLocation)?.pathname : parsed.pathname;
  return path ? matchRoute(path) || normalizePath(path) : '';
};

export const redactRumUrl = (url: string): string => {
  const parsed = parseUrl(url);
  if (!parsed || !['http:', 'https:'].includes(parsed.protocol)) return '';
  parsed.username = '';
  parsed.password = '';
  parsed.search = '';
  parsed.hash = '';
  parsed.pathname = normalizePath(parsed.pathname, '***');
  return parsed.href;
};

export const redactRumAttributes: NonNullable<BkRumWebPrivacyConfig['redactAttributes']> = attributes => {
  const result = { ...attributes };
  for (const key of ERROR_ATTRIBUTES) {
    const value = result[key];
    if (typeof value === 'string') result[key] = value.replace(SENSITIVE_QUERY, '$1***');
  }
  return result;
};

export const canStartRum = (): boolean => {
  if (typeof window === 'undefined' || window.__IS_MONITOR_COMPONENT__) return false;
  hydrateRumWindow();
  return parseRuntimeBoolean(window.BKLOG_RUM?.enabled) && !!normalizeEndpoint(window.BKLOG_RUM?.endpoint);
};

export let bkOTInstance: BkRumWeb | undefined;
let pendingInstance: Promise<BkRumWeb | undefined> | undefined;
let detachApp: (() => void) | undefined;

export function setRumUser(user: BkRumWebUserContext) {
  try {
    bkOTInstance?.setUser({ id: user.id || undefined });
  } catch {
    // 遥测不可用时仍要继续创建路由和挂载应用。
  }
}

function componentStack(vm: ComponentPublicInstance | null) {
  const stack: string[] = [];
  for (let current = vm; current && stack.length < 16; current = current.$parent) {
    const { name, __name } = current.$options;
    stack.push(`<${name || __name || (current.$parent ? 'Anonymous' : 'Root')}>`);
  }
  return stack.join(' <- ') || undefined;
}

/** 仅主应用安装，不能改写 APM、Trace 或其他 Vue 应用的错误处理器。 */
export function attachRumApp(app: App, router: Router) {
  const instance = bkOTInstance;
  if (!instance) return;
  detachApp?.();
  attachedRouter = router;
  const previous = app.config.errorHandler;
  const handler: NonNullable<App['config']['errorHandler']> = (error, vm, info) => {
    try {
      if (instance === bkOTInstance && instance.isViewActive() && instance.isSampled()) {
        instance.reportError(error, {
          attributes: { 'error.framework': 'vue', 'vue.info': info },
          componentStack: componentStack(vm),
        });
      }
    } catch {
      // 采集错误不能替代原始异常。
    }
    if (previous) previous(error, vm, info);
    else console.error(error);
  };
  app.config.errorHandler = handler;
  const detach = () => {
    if (app.config.errorHandler === handler) app.config.errorHandler = previous;
    attachedRouter = undefined;
  };
  detachApp = detach;
  app.onUnmount(() => {
    if (detachApp === detach) void shutdownOpenTelemetry();
  });
}

export async function shutdownOpenTelemetry() {
  detachApp?.();
  detachApp = undefined;
  pendingInstance = undefined;
  const instance = bkOTInstance;
  bkOTInstance = undefined;
  try {
    await instance?.shutdown();
  } catch {
    // SDK 清理失败不阻塞应用卸载。
  }
}

// 初始化蓝鲸 RUM 上报 SDK，仅在后端下发 window.BKLOG_RUM.enabled 且提供 endpoint 时启用
export const initOpenTelemetry = async (): Promise<BkRumWeb | undefined> => {
  if (!canStartRum()) {
    return;
  }

  if (bkOTInstance) {
    return bkOTInstance;
  }

  // Disabled and Monitor hosts never request the SDK. Concurrent starts share
  // one import/instance; bootstrap waits before issuing the tracked API calls.
  if (pendingInstance) return pendingInstance;
  const pending: Promise<BkRumWeb | undefined> = import('@blueking/rum-web').then(({ BkRumWeb }) => {
    // 懒加载期间可能已卸载或重新初始化，旧请求不得接管新实例。
    if (pendingInstance !== pending || !canStartRum()) return;
    const config = window.BKLOG_RUM;
    if (!config) return;
    // 构造后默认 autoStart；session.sampleRate 默认 1（全量）
    bkOTInstance = new BkRumWeb({
      application: {
        name: 'bk-log',
        environment: process.env.NODE_ENV,
        version: window.VERSION,
      },
      transport: {
        endpoint: normalizeEndpoint(config.endpoint),
        token: config.token,
      },
      privacy: {
        redactUrl: redactRumUrl,
        redactAttributes: redactRumAttributes,
      },
      tracking: {
        view: {
          getUrlTemplate,
          excludedActivityUrls: [EXTRACT_POLLING_URL, NOTICE_ANNOUNCEMENTS_URL],
        },
        request: {
          excludedUrls: [EXTRACT_POLLING_URL],
          allowedTracingUrls: [url => parseUrl(url)?.origin === window.location.origin],
          getUrlTemplate: url => {
            const path = parseUrl(url)?.pathname;
            return path && path.search(SHARE_SEGMENT) >= 0 ? normalizePath(path) : undefined;
          },
        },
        blankScreen: {
          rootSelector: '.log-search-container',
          ignoreSelectors: ['.bklog-bootstrap-loading', '.skeleton-table'],
        },
        longTask: true,
      },
    });
    return bkOTInstance;
  });
  pendingInstance = pending;
  try {
    return await pending;
  } finally {
    if (pendingInstance === pending) pendingInstance = undefined;
  }
};
