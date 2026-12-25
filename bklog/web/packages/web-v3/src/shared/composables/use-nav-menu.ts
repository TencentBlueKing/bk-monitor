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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';
import { includesValue } from '@/shared/utils/typed-record';

import { computed } from 'vue';
import { isNavigationFailure, NavigationFailureType, type RouteLocationNormalized, type RouteLocationRaw, type Router } from 'vue-router';

import * as authorityMap from '@/shared/lib/authority-map';
import { loadPermission } from '@/shared/lib/permission-actions';
import useRoute from '@/shared/composables/use-route';
import useRouter from '@/shared/composables/use-router';

import { getExternalDefaultRoute, routeNameToExternalMenu } from '@/app/router/helper';
import reportLogStore from '@/app/state/modules/report-log';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';

type AppStore = ReturnType<typeof useApplicationStore>;
type Space = AppStore['mySpaceList'][number];

function getExternalMenu(externalPermissions: string[]) {
  const list: string[] = [];
  for (const permission of externalPermissions) {
    if (permission === 'log_search') list.push('retrieve');
    else if (permission === 'log_extract') list.push('manage');
    else if (permission === 'client_log') list.push('client-log-search');
  }
  return { externalMenu: list, externalPermissions };
}

function commitSpace(store: AppStore, space: Space, menu?: ReturnType<typeof getExternalMenu>) {
  store.updateSpace(space.space_uid);
  store.updateStorage({
    [BK_LOG_STORAGE.BK_SPACE_UID]: space.space_uid,
    [BK_LOG_STORAGE.BK_BIZ_ID]: space.bk_biz_id,
  });
  if (menu) store.updateState(menu);
}

type RestoreHistory = (to: RouteLocationNormalized, from: RouteLocationNormalized, changedSpace: boolean) => void;
const retrieveHistory = new WeakMap<Router, RestoreHistory>();

export function onRetrieveHistory(router: Router, restore: RestoreHistory) {
  retrieveHistory.set(router, restore);
  return () => {
    if (retrieveHistory.get(router) === restore) retrieveHistory.delete(router);
  };
}

/** 历史跳转由应用壳统一校验，不能依赖检索页是否挂载。主动切换由 checkSpaceChange 提交。 */
export function bindSpaceHistory(router: Router, store: AppStore) {
  const { history } = router.options;
  let pending: {
    path: string;
    previous: string;
    delta: number;
    total: number;
    route?: RouteLocationNormalized;
    space?: Space;
  } | undefined;
  let stopRollback: (() => void) | undefined;
  const stopHistory = history.listen((path, previous, info) => {
    // 手工修改 hash 时 delta 为 0，但浏览器已增加一个历史项。
    const delta = info.delta || 1;
    const offset = pending?.path === previous ? pending.total : 0;
    pending = { path, previous, delta, total: offset + delta };
  });
  const stopGuard = router.beforeEach((to, from) => {
    if (!pending || (pending.path !== to.fullPath && pending.path !== to.redirectedFrom?.fullPath)) return;
    pending.route = to;
    const { spaceUid, bizId } = to.query;
    if (spaceUid == null && bizId == null) {
      if (from.query.spaceUid && from.name === 'retrieve' && to.name === 'retrieve') return false;
      return;
    }
    // URL 不能作为权限和业务 ID 的来源。无法确认目标时让 Router 回滚这次历史跳转。
    if (Array.isArray(spaceUid) || Array.isArray(bizId)) return false;
    const matches = store.mySpaceList.filter(item =>
      spaceUid != null ? item.space_uid === spaceUid : String(item.bk_biz_id) === bizId,
    );
    if (matches.length !== 1) return false;
    const space = matches[0];
    if (!space?.permission?.[authorityMap.VIEW_BUSINESS] ||
        (bizId != null && bizId !== String(space.bk_biz_id)) ||
        (store.isExternal && !canAccessExternalRoute(to, space))) return false;
    if (space.space_uid !== store.spaceUid) pending.space = space;
  });
  const stopRestore = router.afterEach((to, from, failure) => {
    const pop = pending;
    if (!pop || pop.route !== to) {
      if (!failure) pending = undefined;
      return;
    }
    pending = undefined;
    if (isNavigationFailure(failure, NavigationFailureType.aborted)) {
      // 记录重定向走 replace，Router 不回滚；普通 pop 仅回滚最后一次位移。
      if (to.redirectedFrom) {
        if (pop.total) history.go(-pop.total, false);
      } else if (pop.total !== pop.delta) {
        const rollback = () => {
          if (history.location === pop.previous && router.currentRoute.value === from) {
            history.go(pop.delta - pop.total, false);
          }
        };
        // 内存历史同步回滚；浏览器要等 Router 发起的第一次回滚完成。
        if (history.location === pop.previous) rollback();
        else if (typeof window !== 'undefined') {
          stopRollback?.();
          window.addEventListener('popstate', rollback, { once: true });
          stopRollback = () => window.removeEventListener('popstate', rollback);
        }
      }
      return;
    }
    if (failure) return;
    const { space } = pop;
    if (space) {
      commitSpace(store, space, store.isExternal ? getExternalMenu(space.external_permission) : undefined);
      useGlobalsStore().updateAuthContainerInfo(null);
    }
    if (from.name === 'retrieve' && to.name === 'retrieve') retrieveHistory.get(router)?.(to, from, !!space);
  });
  return () => {
    stopRollback?.();
    stopHistory();
    stopGuard();
    stopRestore();
  };
}

function canAccessExternalRoute(to: RouteLocationNormalized, space: Space) {
  const menu = routeNameToExternalMenu(to.name as string);
  return menu !== null && includesValue(getExternalMenu(space.external_permission ?? []).externalMenu, menu);
}

export function useNavMenu() {
  const store = useApplicationStore();
  const route = useRoute();
  const router = useRouter();

  // computed
  const topMenu = computed(() => store.topMenu);
  const menuList = computed(() => store.menuList);
  const spaceUid = computed(() => store.spaceUid);
  const bkBizId = computed(() => store.storage[BK_LOG_STORAGE.BK_BIZ_ID]);
  const mySpaceList = computed(() => store.mySpaceList);
  const isExternal = computed(() => store.isExternal);
  const externalMenu = computed(() => store.externalMenu);

  // methods
  const getDemoProjectUrl = (id: string) => {
    let siteUrl = (window as any).SITE_URL;
    if (!siteUrl.startsWith('/')) {
      siteUrl = `/${siteUrl}`;
    }
    if (!siteUrl.endsWith('/')) {
      siteUrl += '/';
    }
    return `${window.location.origin + siteUrl}#/retrieve?spaceUid=${id}`;
  };

  const getSpaceAuth = async (space: any) => {
    if (space?.permission?.[authorityMap.VIEW_BUSINESS]) return null;
    const res = await loadPermission(store, {
      action_ids: [authorityMap.VIEW_BUSINESS],
      resources: [{ type: 'space', id: space.space_uid }],
    });
    return res.data;
  };

  const getTarget = (spaceUid: string, menu: string[] | undefined, fallback: RouteLocationRaw): RouteLocationRaw => {
    if (store.spaceResolveFailed) return fallback;
    if (menu) {
      const currentMenu = routeNameToExternalMenu(route.name as string);
      if (currentMenu !== null && !includesValue(menu, currentMenu)) {
        const targetRoute = getExternalDefaultRoute(menu);
        return { name: targetRoute === 'manage' ? 'extract-home' : targetRoute, query: { spaceUid } };
      }
    }
    if (route.meta.needBack && route.meta.backName) {
      const { bizId: _bizId, ...query } = route.query;
      const { indexId: _indexId, ...params } = route.params;
      return { name: route.meta.backName as string, params, query: { ...query, spaceUid } };
    }
    return fallback;
  };

  let pending = false;
  const checkSpaceChange = (
    space: any,
    location: RouteLocationRaw,
    onSwitched: () => void,
    externalAuth = false,
  ) => {
    if (pending || !space?.space_uid) return;
    const source = router.currentRoute;
    const uid = space.space_uid;
    // 深链可能省略业务参数。重选当前空间时保留表单、索引及场景；异常恢复和外部授权仍需执行。
    if (
      !externalAuth && !store.spaceResolveFailed && source.name !== 'un-authorized' &&
      store.spaceUid === uid &&
      (source.query.spaceUid == null || source.query.spaceUid === uid) &&
      (source.query.bizId == null || String(source.query.bizId) === String(space.bk_biz_id))
    ) return;
    pending = true;
    const switchSpace = async () => {
      try {
        if (router.currentRoute !== source) return;
        const auth = externalAuth ? null : await getSpaceAuth(space);
        if (router.currentRoute !== source) return;
        const menu = !externalAuth && isExternal.value ? getExternalMenu(space.external_permission || []) : undefined;
        const target = externalAuth ? location : getTarget(uid, menu?.externalMenu, location);
        const commit = () => {
          commitSpace(store, space, menu);
          if (!externalAuth) useGlobalsStore().updateAuthContainerInfo(auth);
          onSwitched();
          if (!externalAuth && store.isAppFirstLoad) {
            reportLogStore.reportRouteLog({
              route_id: route.name,
              nav_id: route.meta.navId,
              external_menu: externalMenu.value,
            });
          }
        };
        const targetPath = router.resolve(target).fullPath;
        if (targetPath === source.fullPath) {
          if (source.query.spaceUid === uid) commit();
          return;
        }
        // afterEach 在目标页挂载前执行；取消、加载失败和重定向到其他空间均不写入。
        const removeHook = router.afterEach((to, from, failure) => {
          if (!failure && from === source && to.query.spaceUid === uid &&
              (to.fullPath === targetPath || to.redirectedFrom?.fullPath === targetPath)) commit();
        });
        try {
          if (source.name === 'retrieve' && !store.spaceResolveFailed && !externalAuth) {
            await router.replace(target);
          } else {
            await router.push(target);
          }
        } finally {
          removeHook();
        }
      } catch (error) {
        console.warn(error);
      } finally {
        pending = false;
      }
    };
    return switchSpace();
  };

  return {
    // state
    topMenu,
    menuList,
    spaceUid,
    bkBizId,
    mySpaceList,
    isExternal,
    externalMenu,
    getDemoProjectUrl,
    checkSpaceChange,
  };
}
