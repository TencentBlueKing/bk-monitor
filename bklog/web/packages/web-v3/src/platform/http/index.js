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

/**
 * @file axios 封装
 * @author  <>
 */



import { useApplicationStore } from '@/app/state/domains/application-store';
import { messageWarn } from '@/shared/lib/message';
import { bus } from '@/shared/lib/bus';
import { showCaughtApiError } from '@/shared/lib/collector-api-error';
import { permissionDescription, permissionScope, presentPermission } from '@/shared/lib/permission-actions';
import {
  installPermissionReporter, isLegacyPermissionCode, parsePermissionFailure, permissionEvent, reportPermissionFailure,
  shouldRejectPermission,
} from '@/platform/http/permission';
import { makeMessage, readBlobRespToJson } from '@/shared/lib/util';
import i18n from '@/platform/i18n/i18n';
import serviceList from '@/platform/http/service-registry.ts';
import { installServiceTransport } from '@/platform/services/runtime/service-client';
import { resolveTenantMismatchPayload } from '@/features/authorization/denied/tenant-mismatch';
import { showLoginModal } from '@blueking/login-modal';
import axios from 'axios';

import { random } from '../../shared/lib/util';
import HttpRequst from './_httpRequest';
import CachedPromise from './cached-promise';
import RequestQueue from './request-queue';


const baseURL = window.AJAX_URL_PREFIX || '/api/v1';
installPermissionReporter(failure => presentPermission(useApplicationStore(), failure));

// 用于防止 租户不一致(3641001) 错误弹窗重复显示
let hasShownTenantMismatchWarning = false;
// axios 实例
export const axiosInstance = axios.create({
  headers: { 'X-Requested-With': 'XMLHttpRequest' },
  xsrfCookieName: 'bklog_csrftoken',
  xsrfHeaderName: 'X-CSRFToken',
  withCredentials: true,
  baseURL,
});

function getRequestContext() {
  const store = useApplicationStore();
  const isRetrievePage = /^#\/retrieve(?:\/|\?|$)/.test(window.location.hash);
  return {
    spaceUid: store.spaceUid,
    timezone: isRetrievePage ? store.indexItem?.timezone : store.userMeta?.time_zone,
  };
}

/**
 * request interceptor
 */
axiosInstance.interceptors.request.use(
  config => {
    const context = config.fromCache && config.cacheContext ? config.cacheContext : getRequestContext();
    config.isCurrentPermissionScope ??= permissionScope(useApplicationStore());
    const isRelativeUrl = !/^(https?:)?\/\//.test(config.url || '');
    if (isRelativeUrl && !config.headers['X-Bk-Language-Code']) {
      config.headers['X-Bk-Language-Code'] = context.locale ?? i18n.getLocale();
    }
    // 平台级索引集的所有检索子接口都需要请求空间，统一通过 header 传递
    if (context.spaceUid) {
      config.headers['X-Bk-Space-Uid'] = context.spaceUid;
    }
    // if (window.__IS_MONITOR_COMPONENT__) {
    // 监控上层并没有使用 OT 这里直接自己生成traceparent id
    const traceparent = `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`;
    config.headers.Traceparent = traceparent;
    // }
    if (context.timezone) {
      config.headers['X-BKLOG-TIMEZONE'] = context.timezone;
    }
    return config;
  },
  error => Promise.reject(error),
);

/**
 * response interceptor
 *
 * @returns {Object|Promise} - 如果数据是 Blob 类型，则直接返回响应对象；否则返回处理后的响应数据。
 */
axiosInstance.interceptors.response.use(
  async response => {
    const responsePromise = (respData = undefined, cfg = undefined) => {
      const config = response.config;
      return new Promise((resolve, reject) => {
        try {
          handleResponse({
            config: { ...config, ...(cfg ?? {}) },
            response: respData ?? response.data,
            resolve,
            reject,
            status: response.status,
          });
        } catch (error) {
          handleReject(error, { ...config, ...(cfg ?? {}) }, reject);
        }
      });
    };
    if (response.data instanceof Blob) {
      if (response.status !== 200) {
        return readBlobRespToJson(response.data).then(resp => {
          return responsePromise(resp, { globalError: true });
        });
      }
      // File-only exports otherwise save a JSON rejection as a file. Query blobs have their own
      // lossless JSON reader; do not read them here or touch successful attachments.
      const contentType = response.data.type || response.headers?.['content-type'] || '';
      if (response.config.permissionMode === 'global' && /\bjson\b/i.test(contentType) &&
          !response.headers?.['content-disposition']) {
        const body = await readBlobRespToJson(response.data).catch(() => undefined);
        if (parsePermissionFailure(body)) return responsePromise(body);
      }
      return response;
    }

    return responsePromise();
  },
  error => {
    const reject = e => {
      if (typeof e === 'object' && e !== null) {
        return Promise.reject(e);
      }

      return Promise.reject(new Error(`${e}`));
    };
    if (error?.response?.data instanceof Blob) {
      return readBlobRespToJson(error.response.data).catch(() => ({})).then(resp => {
        return handleReject(
          {
            ...(error ?? {}),
            message: error.message,
            response: { ...error.response, data: resp },
          },
          { globalError: true, catchIsShowMessage: true, ...error.config },
          reject,
        );
      });
    }

    return handleReject(error, { globalError: true, catchIsShowMessage: true, ...error.config }, reject);
  },
);

/** @type {import('./types').HttpClient} */
const http = {
  $request: new HttpRequst(axiosInstance, { serviceList }),
  queue: new RequestQueue(),
  cache: new CachedPromise(),
  cancelRequest: requestId => http.queue.cancel(requestId),
  cancelCache: requestId => http.cache.delete(requestId),
  cancel: requestId => {
    // abort 监听器可能同步发起同 ID 的新请求，须先移除旧缓存。
    const cleared = http.cancelCache(requestId);
    return Promise.all([http.cancelRequest(requestId), cleared]);
  },
};

Object.defineProperty(http, 'request', {
  get() {
    return getRequest('request');
  },
});

installServiceTransport(http);

/**
 * 获取 http 不同请求方式对应的函数
 *
 * @param {string} http method 与 axios 实例中的 method 保持一致
 *
 * @return {Function} 实际调用的请求函数
 */
function getRequest(method) {
  return (url, data, config) => getPromise(method, url, data, config);
}

// 每个 requestId 仍只保留最近一份缓存，按 ID 清理的契约不变。请求参数不进入队列或诊断 ID。
const cacheScopes = new WeakMap();
function getCacheScope(method, url, data, config) {
  // 私有取消、请求头和自定义传输不能与其他调用方共享。
  if (config.signal || config.cancelToken || config.headers || config.auth || data?.ext) return;
  const { bkBizId, userMeta } = useApplicationStore();
  try {
    return JSON.stringify([
      method, url, bkBizId, userMeta?.bk_tenant_id, window.space_uid, window.bk_biz_id,
      data, { ...config, clearCache: false },
    ], (_, value) => {
      if (typeof value === 'function' || typeof value === 'symbol' ||
        (typeof value === 'number' && !Number.isFinite(value)) ||
        (value && typeof value === 'object' && !Array.isArray(value) && Object.getPrototypeOf(value) !== Object.prototype)) {
        throw new TypeError('Unsupported cache value');
      }
      return value;
    });
  } catch {
    // 非普通参数（如 FormData、循环引用）无法可靠比较，仍按正常请求发送。
    return undefined;
  }
}

/**
 * 实际发起 http 请求的函数，根据配置调用缓存的 promise 或者发起新的请求
 *
 * @param {method} http method 与 axios 实例中的 method 保持一致
 * @param {string} 请求地址
 * @param {Object} 需要传递的数据, 仅 post/put/patch 三种请求方式可用
 * @param {Object} 用户配置，包含 axios 的配置与本系统自定义配置
 *
 * @return {Promise} 本次http请求的Promise
 */
function getPromise(method, url, data, userConfig = {}) {
  const config = initConfig(method, url, userConfig);
  const { requestId, fromCache } = config;
  // Axios 拦截器在微任务中执行，必须使用与缓存判定相同的空间、时区和语言。
  if (fromCache) config.cacheContext = { ...getRequestContext(), locale: i18n.getLocale() };
  const scope = fromCache && getCacheScope(method, url, data, config);
  if (config.clearCache) {
    http.cache.delete(requestId);
  } else if (scope) {
    const cached = http.cache.get(requestId);
    if (cached && cacheScopes.get(cached) === scope) return cached;
  }

  // 默认 ID 只是服务操作名，不代表同一组参数或同一个调用方。
  const cancelPrevious = !!userConfig?.requestId && config.cancelPrevious === true && !fromCache;
  if (cancelPrevious) {
    http.queue.cancelPrevious(requestId);
  }

  // 队列独占自己的取消能力，不覆盖调用方的 CancelToken，也不反向取消其共享 signal。
  const controller = new AbortController();
  const signal = config.signal ?? data?.ext?.signal;
  const abort = () => controller.abort();
  if (signal?.aborted) abort();
  else signal?.addEventListener?.('abort', abort, { once: true });
  config.signal = controller.signal;
  // Capture before Axios schedules its interceptors, but after computing the serializable cache key.
  config.isCurrentPermissionScope = permissionScope(useApplicationStore());

  const promise = new Promise((resolve, reject) => {
    http.$request
      .request(url, data, config)
      .then(response => {
        Object.assign(config, response.config || {});
        handleResponse({ config, response, resolve, reject });
      })
      .catch(reject);
  });

  const evict = () => {
    if (fromCache && http.cache.get(requestId) === promise) http.cache.delete(requestId);
  };
  const request = {
    requestId,
    fromCache,
    cancelPrevious,
    cancelWhenRouteChange: config.cancelWhenRouteChange,
    cancelExcutor() {
      evict();
      abort();
    },
  };
  http.queue.set(request);
  if (scope) {
    cacheScopes.set(promise, scope);
    http.cache.set(requestId, promise);
  }

  // Axios 拦截器拿到的是配置副本，且组合服务会触发多次；只在外层 Promise 结束时收尾。
  const finish = () => {
    signal?.removeEventListener?.('abort', abort);
    http.queue.delete(request);
  };
  promise.then(finish, () => {
    evict();
    finish();
  });
  return promise;
}

function ownsGlobalPermission(config) {
  return (config.permissionMode ?? 'global') === 'global' && !config.signal?.aborted &&
    (config.isCurrentPermissionScope?.() ?? true);
}

// A request has one presentation owner. Local consumers still receive the structured rejection.
function rejectPermission(failure, body, config, reject, original) {
  const message = i18n.t(permissionDescription(failure));
  // Callers may render error.message directly. Keep the server diagnostic out of UI state.
  const cause = typeof body?.message === 'string' ? { message: body.message } : undefined;
  const error = Object.assign(new Error(message, { cause }), {
    code: body?.code ?? failure.code,
    status: failure.status,
    data: body?.data ?? {},
    permission: failure.apply_data,
    permissionFailure: failure,
    response: original?.response,
  });
  if (ownsGlobalPermission(config)) {
    const showMessage = config.globalError !== false && config.catchIsShowMessage !== false;
    if (/\/iam\/meta\/(?:check_allowed|get_apply_data)\/?(?:\?|$)/.test(config.url ?? '')) {
      // An unavailable IAM service is not a negative authorization decision.
      const lookupMessage = i18n.t('permission_lookup_failed');
      if (showMessage) showCaughtApiError(lookupMessage, config.headers?.Traceparent, { catchIsShowMessage: true });
      return reject(new Error(lookupMessage));
    }
    if (failure.kind === 'restricted') {
      if (showMessage) showCaughtApiError(message, config.headers?.Traceparent);
      return reject(error);
    }
    // Legacy events and the IAM dialog are not ordinary error toasts. A declared local/silent
    // owner still takes precedence, and the fallback only runs when nobody handled the event.
    const event = config.globalError !== false && permissionEvent(failure.code);
    const legacyDialog = !original && isLegacyPermissionCode(body?.code) && failure.subject === 'current';
    if (event && bus.events?.[event]?.length) bus.$emit(event, body?.data);
    else if (legacyDialog || showMessage) reportPermissionFailure(failure);
  }
  return reject(error);
}

/**
 * 处理 http 请求成功结果
 *
 * @param {Object} 请求配置
 * @param {Object} cgi 原始返回数据
 * @param {Function} promise 完成函数
 * @param {Function} promise 拒绝函数
 */
function handleResponse({ config, response, resolve, reject, status }) {
  const { code } = response;
  if (code !== 0 && shouldRejectPermission(code, config.globalError)) {
    const failure = parsePermissionFailure(response, { source: config.url, status });
    if (failure) return rejectPermission(failure, response, config, reject);
  }
  if (code === undefined) {
    if (status === 200) {
      resolve(response, config);
    } else {
      reject({ message: response.message, code, data: response.data || {} });
    }
  } else {
    if (code !== 0 && config.globalError) {
      handleReject({ message: response.message, code, data: response.data || {} }, config, reject);
    } else {
      resolve(config.originalResponse ? response : response.data, config);
    }
  }
}

/**
 * 处理 http 请求失败结果
 *
 * @param {Object} Error 对象
 * @param {config} 请求配置
 *
 * @return {Promise} promise 对象
 */
function handleReject(error, config, reject) {
  if (axios.isCancel(error)) {
    return reject(error);
  }

  const traceparent = config?.headers?.Traceparent;
  // Business envelopes were already classified in handleResponse before projecting their fields.
  if (error.response) {
    const { status, data } = error.response;
    const failure = parsePermissionFailure(error, { source: config.url });
    if (failure) return rejectPermission(failure, data, config, reject, error);
    if (status === 403) {
      const message = data?.message || error.message || i18n.t('permission_access_restricted');
      if (config.globalError !== false && config.catchIsShowMessage !== false && config.permissionMode !== 'silent' &&
          !config.signal?.aborted && (config.isCurrentPermissionScope?.() ?? true)) {
        showCaughtApiError(message, traceparent);
      }
      return reject(Object.assign(new Error(message), {
        code: data?.code ?? error.code, status, data: data?.data, response: error.response,
      }));
    }
  }

  // 捕获 http status 错误
  if (config.globalError && error.response) {
    // status 是 httpStatus
    const { status, data } = error.response;
    const nextError = {
      message: data?.message ?? error.message ?? '401 Authorization Required',
      response: error.response,
      status,
    };
    // 弹出登录框不需要出 MessagePlugin 提示
    if (status === 401) {
      // 窗口登录，页面跳转交给平台返回302
      const handleLoginExpire = () => {
        window.location.href = `${window.BK_PLAT_HOST.replace(/\/$/g, '')}/login/`;
      };
      const loginData = error.response.data;
      if (loginData?.has_plain) {
        try {
          const { login_url: loginUrl } = loginData;
          showLoginModal({ loginUrl });
        } catch (e) {
          console.error('登录框弹出失败', e);
          handleLoginExpire();
        }
      } else {
        handleLoginExpire();
      }
      return reject(nextError);
    }
    if (status === 500) {
      nextError.message = i18n.t('系统出现异常');
    } else if (data?.message) {
      nextError.message = data.message;
    }

    showCaughtApiError(nextError.message, traceparent, {
      catchIsShowMessage: config.catchIsShowMessage,
    });
  }

  // 捕获业务 code 错误
  const { code } = error;

  if (config.globalError && code !== 0) {
    const message = error.response?.data?.message || error.message || i18n.t('系统出现异常');
    if (code !== 0 && code !== '0000' && code !== '00') {
      if (code === '3621602') {
        return 1;
      } else if (code === 3641001) {
        const tenantMismatch = resolveTenantMismatchPayload({
          message,
          data: error.data,
          userTenantId: useApplicationStore().userMeta?.bk_tenant_id,
        });
        useApplicationStore().updateState({ tenantMismatch });
        const displayMessage =
          tenantMismatch.current_tenant_id && tenantMismatch.target_tenant_id
            ? i18n.t(
                '您当前登录的企业空间是【{current}】，无法访问【{target}】企业空间的资源。请返回登录页或切换企业空间后重试。',
                {
                  current: tenantMismatch.current_tenant_id,
                  target: tenantMismatch.target_tenant_id,
                },
              )
            : message;
        const resMessage = makeMessage(displayMessage, traceparent);
        if (config.catchIsShowMessage && !hasShownTenantMismatchWarning) {
          hasShownTenantMismatchWarning = true;
          messageWarn(resMessage);
          // 3秒后重置标志位，允许下次再显示
          setTimeout(() => {
            hasShownTenantMismatchWarning = false;
          }, 3000);
        }
      } else if (!error.response) {
        showCaughtApiError(message, traceparent, {
          catchIsShowMessage: config.catchIsShowMessage,
        });
      }
    }
    return reject(message);
  }

  showCaughtApiError(error.response?.data?.message || error.message, traceparent, {
    catchIsShowMessage: config.catchIsShowMessage,
  });
  return reject(error);
}

/**
 * 初始化本系统 http 请求的各项配置
 *
 * @param {string} http method 与 axios 实例中的 method 保持一致
 * @param {string} 请求地址, 结合 method 生成 requestId
 * @param {Object} 用户配置，包含 axios 的配置与本系统自定义配置
 *
 * @return {Promise} 本次 http 请求的 Promise
 */
function initConfig(method, url, userConfig) {
  // const traceparent = `00-${random(32, 'abcdef0123456789')}-${random(16, 'abcdef0123456789')}-01`;
  const copyUserConfig = Object.assign({}, userConfig ?? {});
  // copyUserConfig.headers = {
  //   ...(userConfig.headers ?? {}),
  //   traceparent,
  // };
  const defaultConfig = {
    // http 请求默认 id
    requestId: `${method}_${url}`,
    // 是否全局捕获异常
    globalError: true,
    // 是否直接复用缓存的请求
    fromCache: false,
    // 是否在请求发起前清楚缓存
    clearCache: false,
    // 响应结果是否返回原始数据
    originalResponse: true,
    // GET 也可能由菜单、空间下拉等跨页共享。仅页面独占且能处理取消的查询显式开启。
    cancelWhenRouteChange: false,
    // 仅显式指定 requestId 和 cancelPrevious 的请求互相替换
    cancelPrevious: false,
    // 接口报错是否弹出 MessagePlugin
    catchIsShowMessage: true,
  };
  return { ...defaultConfig, ...copyUserConfig, requestId: copyUserConfig.requestId || defaultConfig.requestId };
}

// function getHttpService(url, serverList) {
//   const splitor = url.split('/').filter(f => f);

//   let _service = splitor[1]
//     ? serverList[splitor[0]][splitor[1]]
//     : serverList[splitor[0]];
//   if (typeof _service === 'function') {
//     _service = _service(url, serverList);
//   }
//   return _service;
// }

export function installHttp(app) {
  app.config.globalProperties.$http = http;
}

export default http;
