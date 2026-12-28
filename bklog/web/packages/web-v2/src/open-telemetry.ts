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
import { BkRumWeb, type BkRumWebOptions, type BkRumWebPlugin, type BkRumWebUserContext } from '@blueking/rum-web';
import Vue from 'vue';

/** 日志提取任务轮询：不采集、不计入页面活动窗口 */
const EXTRACT_POLLING_URL = 'log_extract/tasks/polling/';
/** 公告栏初始化请求：不计入页面活动窗口 */
const NOTICE_ANNOUNCEMENTS_URL = '/notice/announcements';

const SENSITIVE_QUERY_RE = /([?&](?:token|bk_ticket|access_token)=)[^&#\s]+/gi;
const SHARE_TOKEN_SEGMENT_RE = /(\/share\/)(?!(?:create_or_update_token|get_share_params)(?=\/|$))[^/]+/g;
const SENSITIVE_ATTRIBUTE_KEYS = [
  'error.message',
  'exception.message',
  'exception.stacktrace',
  'error.component_stack',
  'error.fingerprint',
  'long_task.script.invoker',
] as const;

type RumAttributes = Parameters<NonNullable<NonNullable<BkRumWebOptions['privacy']>['redactAttributes']>>[0];

export interface RumVueRouterLike {
  match: (location: string) => {
    matched?: Array<{ path?: string }>;
  };
}

let attachedRouter: RumVueRouterLike | undefined;

const getBaseHref = (): string => {
  if (typeof window !== 'undefined' && window.location?.href) {
    return window.location.href;
  }
  return 'http://localhost/';
};

const isRumEnabled = (value: unknown): boolean =>
  value === true || (typeof value === 'string' && value.trim().toLowerCase() === 'true');

const normalizeRumEndpoint = (endpoint?: string): string =>
  typeof endpoint === 'string'
    ? endpoint
        .trim()
        .replace(/\/+$/, '')
        .replace(/\/v1\/rum$/i, '')
    : '';

const normalizeUrlTemplate = (pathname: string): string =>
  pathname
    .replace(SHARE_TOKEN_SEGMENT_RE, '$1:linkId')
    .replace(/\/[0-9a-f]{8}-[0-9a-f-]{27,}/gi, '/:id')
    .replace(/\/[0-9a-f]{16,}(?=\/|$)/gi, '/:id')
    .replace(/\/\d+(?=\/|$)/g, '/:id');

const extractLogicalPath = (url: string): string => {
  if (!url || typeof url !== 'string') {
    return '';
  }
  try {
    const parsed = new URL(url, getBaseHref());
    const hashLocation = parsed.hash.replace(/^#!?/, '');
    return hashLocation.startsWith('/') ? new URL(hashLocation, parsed.origin).pathname : parsed.pathname;
  } catch {
    return '';
  }
};

const matchRouterTemplate = (logicalPath: string): string | undefined => {
  if (!attachedRouter || typeof attachedRouter.match !== 'function') {
    return undefined;
  }
  try {
    const matched = attachedRouter.match(logicalPath)?.matched;
    if (!Array.isArray(matched)) {
      return undefined;
    }
    const matchedPath = [...matched]
      .reverse()
      .find(record => typeof record?.path === 'string' && record.path.length > 0 && record.path !== '*')?.path;
    if (!matchedPath) {
      return undefined;
    }
    return matchedPath.length > 1 ? matchedPath.replace(/\/+$/, '') : matchedPath;
  } catch {
    return undefined;
  }
};

const getVueComponentName = (vm: any): string => {
  if (!vm) {
    return '<Anonymous>';
  }
  const options = typeof vm === 'function' ? vm.cid && vm.options : vm.$options;
  const name = options?.name || options?._componentTag;
  if (name) {
    return `<${name}>`;
  }
  return vm.$root === vm ? '<Root>' : '<Anonymous>';
};

const formatVueComponentStack = (vm: any): string | undefined => {
  if (!vm) {
    return undefined;
  }
  const stack: string[] = [];
  let current = vm;
  let depth = 0;
  while (current && depth < 16) {
    stack.push(getVueComponentName(current));
    current = current.$parent;
    depth += 1;
  }
  return stack.length ? stack.join(' <- ') : undefined;
};

const createVueErrorPlugin = (getInstance: () => BkRumWeb | undefined): BkRumWebPlugin => {
  let installedHandler: typeof Vue.config.errorHandler | undefined;
  let previousHandler: typeof Vue.config.errorHandler | undefined;
  let active = false;

  return {
    name: 'bklog-vue-context',
    init(context) {
      active = true;
      previousHandler = Vue.config.errorHandler;
      installedHandler = (error, vm, info) => {
        try {
          const instance = getInstance();
          if (active && instance?.isViewActive() && context.isSampled()) {
            instance.reportError(error, {
              attributes: {
                'error.framework': 'vue',
                ...(info ? { 'vue.info': info } : {}),
              },
              componentStack: formatVueComponentStack(vm),
            });
          }
        } catch {
          // 遥测上报异常不得阻断业务原有错误处理流程
        } finally {
          if (typeof previousHandler === 'function') {
            previousHandler.call(Vue, error, vm, info);
          } else if (typeof window !== 'undefined' && typeof window.console?.error === 'function') {
            window.console.error(error);
          }
        }
      };
      Vue.config.errorHandler = installedHandler;
    },
    shutdown() {
      active = false;
      if (installedHandler && Vue.config.errorHandler === installedHandler) {
        Vue.config.errorHandler = previousHandler as typeof Vue.config.errorHandler;
      }
      installedHandler = undefined;
      previousHandler = undefined;
    },
  };
};

/** 开发态环境变量接口只下发 BKLOG_RUM_*，生产态 HTML 已注入 window.BKLOG_RUM */
export const hydrateRumWindow = () => {
  if (typeof window === 'undefined' || window.BKLOG_RUM) {
    return;
  }

  window.BKLOG_RUM = {
    enabled: isRumEnabled(window.BKLOG_RUM_ENABLED),
    sdk: window.BKLOG_RUM_SDK || 'otlp',
    endpoint: window.BKLOG_RUM_ENDPOINT || '',
    token: window.BKLOG_RUM_TOKEN || '',
  };
};

/** hash / history 路由统一归一为低基数 path group；router 就绪后优先匹配路由模板 */
export const getUrlTemplate = (url: string): string => {
  const logicalPath = extractLogicalPath(url);
  if (!logicalPath) {
    return '';
  }
  return matchRouterTemplate(logicalPath) || normalizeUrlTemplate(logicalPath);
};

/** 遵循 @blueking/rum-web URL 脱敏规范：清除凭据、query 与 fragment，并脱敏路径敏感段与动态 ID */
export const redactRumUrl = (url: string): string => {
  if (!url || typeof url !== 'string') {
    return '';
  }
  try {
    const parsed = new URL(url, getBaseHref());
    if (!['http:', 'https:'].includes(parsed.protocol)) return '';
    parsed.username = '';
    parsed.password = '';
    parsed.search = '';
    parsed.hash = '';
    parsed.pathname = parsed.pathname
      .replace(SHARE_TOKEN_SEGMENT_RE, '$1***')
      .replace(/\/[0-9a-f]{8}-[0-9a-f-]{27,}/gi, '/:id')
      .replace(/\/[0-9a-f]{16,}(?=\/|$)/gi, '/:id')
      .replace(/\/\d+(?=\/|$)/g, '/:id');
    return parsed.href;
  } catch {
    return '';
  }
};

/** 对异常消息、堆栈及脚本来源中的敏感查询参数执行幂等脱敏 */
export const redactRumAttributes = <T extends RumAttributes>(attributes: T): T => {
  const next = { ...attributes } as Record<string, any>;
  for (const key of SENSITIVE_ATTRIBUTE_KEYS) {
    if (typeof next[key] === 'string') {
      next[key] = next[key].replace(SENSITIVE_QUERY_RE, '$1***');
    }
  }
  return next as T;
};

export const canStartRum = (): boolean => {
  if (typeof window === 'undefined' || window.__IS_MONITOR_COMPONENT__) {
    return false;
  }
  hydrateRumWindow();
  return isRumEnabled(window.BKLOG_RUM?.enabled) && !!normalizeRumEndpoint(window.BKLOG_RUM?.endpoint);
};

// eslint-disable-next-line import/no-mutable-exports
export let bkOTInstance: BkRumWeb | undefined;

export const attachRumRouter = (router?: RumVueRouterLike): void => {
  attachedRouter = router;
};

export const setRumUser = (user: BkRumWebUserContext): void => {
  try {
    bkOTInstance?.setUser({ id: user?.id || undefined });
  } catch {
    // 遥测用户上下文更新失败不阻断业务启动
  }
};

export const shutdownOpenTelemetry = async (): Promise<void> => {
  const current = bkOTInstance;
  bkOTInstance = undefined;
  attachedRouter = undefined;
  if (!current) {
    return;
  }
  try {
    await current.shutdown();
  } catch {
    // 忽略清理阶段的遥测异常
  }
};

// 初始化蓝鲸 RUM 上报 SDK，仅在后端下发 window.BKLOG_RUM.enabled 且提供 endpoint 时启用
export const initOpenTelemetry = (): BkRumWeb | undefined => {
  if (!canStartRum()) {
    return;
  }

  if (bkOTInstance) {
    return bkOTInstance;
  }

  const endpoint = normalizeRumEndpoint(window.BKLOG_RUM?.endpoint);
  if (!endpoint) {
    return;
  }

  try {
    // 构造后默认 autoStart；session.sampleRate 默认 1（全量）
    bkOTInstance = new BkRumWeb({
      application: {
        name: 'bk-log',
        environment: process.env.NODE_ENV,
        version: window.VERSION,
      },
      transport: {
        endpoint,
        token: window.BKLOG_RUM?.token,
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
          allowedTracingUrls: [
            url => {
              if (!url) return false;
              try {
                const baseHref = getBaseHref();
                return new URL(url, baseHref).origin === new URL(baseHref).origin;
              } catch {
                return false;
              }
            },
          ],
          getUrlTemplate: url => {
            try {
              const { pathname } = new URL(url, getBaseHref());
              if (pathname.search(SHARE_TOKEN_SEGMENT_RE) >= 0) {
                return normalizeUrlTemplate(pathname);
              }
            } catch {
              return undefined;
            }
            return undefined;
          },
        },
        blankScreen: {
          rootSelector: '.log-search-container',
          ignoreSelectors: ['.bklog-bootstrap-loading', '.skeleton-table'],
        },
        longTask: true,
      },
      extensions: {
        plugins: [createVueErrorPlugin(() => bkOTInstance)],
      },
    });
  } catch (err) {
    bkOTInstance = undefined;
    if (typeof window !== 'undefined' && typeof window.console?.warn === 'function') {
      window.console.warn('[bk-rum-web] init failed:', err);
    }
    return undefined;
  }

  return bkOTInstance;
};

export const initRumWeb = initOpenTelemetry;
