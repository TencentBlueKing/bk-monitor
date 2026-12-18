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
 * @file 路由主配置文件
 * @author  <>
 */


import { useApplicationStore } from '@/app/state/domains/application-store';
import { createRouter, createWebHashHistory } from 'vue-router';

import reportLogStore from '@/app/state/modules/report-log';
import { getExternalDefaultRoute } from '@/app/router/helper';
import exception from '@/app/shell/not-found';
import unAuthorized from '@/features/authorization/denied/index';

import dashboardRoutes from './dashboard';
import monitorRoutes from './monitor';

// 1.导入各业务模块的路由（检索、监控、仪表盘、管理）
import manageRoutes from './manage';
import retrieveRoutes from './retrieve';
import http from '@/platform/http/index';
import { pageTiming } from '@/platform/observability/page-timing';
import { stringifyLegacyQuery } from '@/platform/routing/source-router';
import { toWorkerMessage } from '@/shared/lib/worker-message';
import { readRuntimeFlag } from '@/shared/utils/runtime-flags';


// Vue3 returns navigation failures instead of throwing on duplicate navigation.
// Keep the source's callback and rejection handling on this router instance.
const retainNavigationContract = router => {
  for (const method of ['push', 'replace']) {
    const navigate = router[method].bind(router);
    router[method] = (location, onResolve, onReject) => {
      const result = navigate(location);
      if (onResolve || onReject) {
        result.then(onResolve, onReject);
        return;
      }
      return result.catch(error => error);
    };
  }
};

// 3.动态生成路由表
const getRoutes = (spaceId, bkBizId, externalMenu) => {
  // 获取默认路由名称
  const getDefRouteName = () => {
    if (readRuntimeFlag('IS_EXTERNAL')) {
      return getExternalDefaultRoute(externalMenu || []);
    }
    return 'retrieve';
  };

  return [
    // 当用户访问根路径/时，根据当前环境和参数，自动跳转到检索页or管理页
    {
      path: '/',
      redirect: to => {
        const targetRoute = {
          name: getDefRouteName(),
          query: {
            ...(to?.query || {}),
            spaceUid: spaceId,
            bizId: bkBizId,
          },
        };
        return targetRoute;
      },
      meta: { title: '检索', navId: 'retrieve' },
    },
    // 检索模块路由
    ...retrieveRoutes(),
    // 监控模块路由
    ...monitorRoutes(),
    // 仪表盘模块路由
    ...dashboardRoutes(),
    // 管理模块路由
    ...manageRoutes(),
    {
      path: '/un-authorized',
      name: 'un-authorized',
      component: unAuthorized,
      meta: {
        navId: 'un-authorized',
        title: '无权限页面',
      },
    },
    // 无权限页面路由
    {
      path: '/:pathMatch(.*)*',
      name: 'exception',
      component: exception,
      meta: {
        navId: 'exception',
        title: '无权限页面',
      },
    },
  ];
};

// 4.根据 navId 获取路由配置
export function getRouteConfigById(id, spaceUid, bkBizId, externalMenu) {
  const flatConfig = getRoutes(spaceUid, bkBizId, externalMenu).flatMap(config => {
    if (config.children?.length) {
      return config.children.flatMap(set => {
        if (set.children?.length) {
          return set.children;
        }
        return set;
      });
    }
    return config;
  });

  return flatConfig.find(item => item.meta?.navId === id);
}

// 5.创建并返回 VueRouter 实例，包含路由守卫和路由日志上报
export default (spaceId, bkBizId, externalMenu) => {
  const routes = getRoutes(spaceId, bkBizId, externalMenu);
  const router = createRouter({
    history: createWebHashHistory(),
    routes,
    stringifyQuery: stringifyLegacyQuery,
  });

  retainNavigationContract(router);
  pageTiming?.bindRouter(router);

  // 按导航保存旧请求实例，避免误伤后续守卫中发起的目标页预取。并发导航不能共用快照。
  const departingRequests = new WeakMap();
  router.beforeEach((to, from) => {
    if (!from.matched.length || from.path === to.path) return;
    // 切换索引集时新字段请求先于 URL 更新发出，旧请求由检索自身取消。
    if (from.name === 'retrieve' && to.name === 'retrieve') return;
    departingRequests.set(to, new Set(http.queue.get()));
  });

  router.afterEach((to, from, failure) => {
    const departing = departingRequests.get(to);
    departingRequests.delete(to);
    if (failure || !departing) return;
    const inFlight = http.queue.get().length;
    if (!inFlight) return;
    const cancelled = http.queue.cancelOnRouteChange(departing);
    pageTiming?.recordCleanup(inFlight, cancelled);
  });

  // 路由前置守卫：处理外部跳转和重定向
  router.beforeEach((to, _, next) => {
    if (to.name === 'retrieve') {
      // 路由参数可能包含 Vue Proxy，通知父窗口失败也应继续本次导航。
      try {
        window.parent.postMessage(
          toWorkerMessage({
            _MONITOR_URL_PARAMS_: to.params,
            _MONITOR_URL_QUERY_: to.query,
            _LOG_TO_MONITOR_: true,
            _MONITOR_URL_: window.MONITOR_URL,
          }),
          '*',
        );
      } catch (error) {
        console.warn('Failed to notify parent of retrieval route change', error?.name);
      }
    }
    if (
      readRuntimeFlag('IS_EXTERNAL') &&
      !['retrieve', 'client-log-search', 'extract-home', 'extract-create', 'extract-clone', 'un-authorized'].includes(
        to.name,
      )
    ) {
      // 非外部版路由重定向，保留 query 和 params 参数
      const routeName = getExternalDefaultRoute(useApplicationStore().externalMenu || []);
      next({
        name: routeName,
        query: to.query,
        params: to.params,
      });
    } else {
      next();
    }
  });

  let stringifyExternalMenu = '[]';
  try {
    stringifyExternalMenu = JSON.stringify(externalMenu);
  } catch (e) {
    console.warn('externalMenu JSON.stringify error', e);
  }

  // 路由后置钩子：每次路由切换后上报路由日志
  router.afterEach(to => {
    if (to.name === 'exception') {
      return;
    }
    reportLogStore.reportRouteLog({
      route_id: to.name,
      nav_id: to.meta.navId,
      nav_name: to.meta?.title ?? undefined,
      external_menu: stringifyExternalMenu,
      action: 'route_change',
      trigger_source: to.name,
      tab: to.query?.tab ?? undefined,
    });
  });

  return router;
};
