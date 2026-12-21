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

import { computed, ref } from 'vue';
import type { RouteLocationRaw } from 'vue-router';

import * as authorityMap from '@/shared/lib/authority-map';
import useRoute from '@/shared/composables/use-route';
import useRouter from '@/shared/composables/use-router';
import { pageHasChanges } from '@/shared/composables/use-page-change-detector';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';

import { getExternalDefaultRoute, routeNameToExternalMenu } from '@/app/router/helper';
import reportLogStore from '@/app/state/modules/report-log';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';

export function useNavMenu(options: { t: (_msg: string) => string }) {
  const { t } = options;
  const store = useApplicationStore();
  const route = useRoute();
  const router = useRouter();
  const isFirstLoad = ref(true);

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
    if (space.permission?.[authorityMap.VIEW_BUSINESS]) return null;
    const res = await store.getApplyData({
      action_ids: [authorityMap.VIEW_BUSINESS],
      resources: [{ type: 'space', id: space.space_uid }],
    });
    return res.data;
  };

  const getExternalMenu = (externalPermissions: string[]) => {
    const list: string[] = [];
    for (const permission of externalPermissions) {
      if (permission === 'log_search') {
        list.push('retrieve');
      } else if (permission === 'log_extract') {
        list.push('manage');
      } else if (permission === 'client_log') {
        list.push('client-log-search');
      }
    }
    return { externalMenu: list, externalPermissions };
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
    // 重选检索页当前空间不能清除路径中的索引集或场景查询参数。
    if (source.name === 'retrieve' && !store.spaceResolveFailed && source.query.spaceUid === uid &&
        source.query.bizId === String(space.bk_biz_id) && store.spaceUid === uid) return;
    const needsConfirmation = !externalAuth && !isFirstLoad.value && route.meta.needBack && pageHasChanges(route);
    pending = true;
    let switching = false;
    const switchSpace = async () => {
      if (!pending || switching) return false;
      switching = true;
      try {
        if (router.currentRoute !== source) return;
        const auth = externalAuth ? null : await getSpaceAuth(space);
        if (router.currentRoute !== source) return;
        const menu = !externalAuth && isExternal.value ? getExternalMenu(space.external_permission || []) : undefined;
        const target = externalAuth ? location : getTarget(uid, menu?.externalMenu, location);
        const commit = () => {
          store.updateSpace(uid);
          store.updateStorage({
            [BK_LOG_STORAGE.BK_SPACE_UID]: uid,
            [BK_LOG_STORAGE.BK_BIZ_ID]: space.bk_biz_id,
          });
          if (menu) store.updateState(menu);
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
        if (router.resolve(target).fullPath === source.fullPath) {
          if (source.query.spaceUid === uid) commit();
          return;
        }
        // afterEach 在目标页挂载前执行；取消、加载失败和重定向到其他空间均不写入。
        const removeHook = router.afterEach((to, from, failure) => {
          if (!failure && from === source && to.query.spaceUid === uid) commit();
        });
        try {
          if (needsConfirmation) store.updateState({ showRouterLeaveTip: true });
          await router.push(target);
        } finally {
          removeHook();
          if (needsConfirmation) store.updateState({ showRouterLeaveTip: false });
        }
      } catch (error) {
        console.warn(error);
      } finally {
        pending = false;
      }
    };
    if (!needsConfirmation) return switchSpace();
    showConfirmation({
      title: t('是否放弃本次操作？'),
      confirmFn: switchSpace,
      cancelFn: () => {
        if (!switching) pending = false;
      },
    });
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
    isFirstLoad,
  };
}
