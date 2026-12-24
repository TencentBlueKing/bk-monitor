/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { ServicesInstance } from '@/platform/services';
import { checkPermissionList, permissionScope } from '@/shared/lib/permission-actions';

import { storeCacheService } from '@/platform/persistence/index';

import { formatTimeZoneString } from '@/shared/global/utils/time';
import { isSceneRetrieve } from '../helper.ts';
import { mergeMenuWithDefaultConfig } from '../menu-config.ts';

const cacheApi = (name, scope, data, meta = {}) => {
  storeCacheService.setApiCache(name, scope || 'default', data, meta).catch((error) => {
    console.warn('[store-cache] cache api failed', name, error);
  });
};

export function userInfoAction(application, params, config = {}) {
  const state = application;
  const getters = application;

  return ServicesInstance.userInfo.getUserInfo({ query: params, config }).then((response) => {
    const userData = response.data || {};
    application.updateState({ user: userData });
    cacheApi('userInfo/getUserInfo', 'current', userData);
    return userData;
  });
}

export function getMenuListAction(application, spaceUid) {
  const state = application;
  const getters = application;

  return ServicesInstance.meta
    .menu({
      query: {
        space_uid: spaceUid,
      },
    })
    .then((res) => {
      cacheApi('meta/menu/raw', spaceUid || 'default', res.data || []);
      return res;
    });
}

export function requestMenuListAction(application, spaceUid) {
  const state = application;
  const getters = application;

  if (!spaceUid) {
    return Promise.resolve([]);
  }

  const routeMap = {
    search: 'retrieve',
    manage_access: 'manage',
    manage_index_set: 'indexSet',
    manage_data_link: 'linkConfiguration',
    manage_user_group: 'permissionGroup',
    manage_migrate: 'migrate',
    manage_extract: 'manageExtract',
  };

  const replaceMenuId = (list) => {
    list.forEach((item) => {
      if (item.id === 'search') {
        item.id = 'retrieve';
      }
      item.id = item.id.replace(/_/g, '-');
      if (item.children) {
        replaceMenuId(item.children);
      }
    });
    return list;
  };

  const deepUpdateMenu = (oldMenu, resMenu) => {
    resMenu.name = oldMenu.name;
    resMenu.dropDown = oldMenu.dropDown;
    resMenu.dropDown = oldMenu.dropDown;
    resMenu.level = oldMenu.level;
    resMenu.isDashboard = oldMenu.isDashboard;
    if (resMenu.children) {
      if (oldMenu.children) {
        resMenu.children.forEach((item) => {
          item.id = routeMap[item.id] || item.id;
          const menu = oldMenu.children.find((menuItem) => menuItem.id === item.id);
          if (menu) {
            deepUpdateMenu(menu, item);
          }
        });
      }
    } else if (oldMenu.children) {
      resMenu.children = oldMenu.children;
    }
  };

  return ServicesInstance.meta
    .menu({
      query: {
        space_uid: spaceUid,
      },
    })
    .then((res) => {
      const rawMenu = res.data || [];
      const menuList = replaceMenuId(rawMenu);

      mergeMenuWithDefaultConfig(menuList, routeMap, deepUpdateMenu);

      application.updateState({ topMenu: menuList });
      application.updateState({ menuProject: rawMenu });
      cacheApi('meta/menu', spaceUid, { topMenu: menuList, menuProject: rawMenu });

      return menuList;
    });
}

export function getGlobalsDataAction(application) {
  const state = application;
  const getters = application;

  return ServicesInstance.collect.globals({ query: {} }).then((response) => {
    const globalsData = response.data || {};
    application.updateGlobalsData(globalsData);
    cacheApi('collect/globals', 'default', globalsData);
    return globalsData;
  });
}

export async function checkAllowedAction(application, paramData) {
  const current = permissionScope(application);
  const { data } = await checkPermissionList(ServicesInstance.auth, { data: paramData });
  if (!current()) throw new DOMException('Permission scope changed', 'AbortError');
  cacheApi('auth/checkAllowed', JSON.stringify(paramData || {}), data);
  return { isAllowed: data.every(item => item.is_allowed) };
}

export async function getApplyDataAction(application, paramData) {
  const current = permissionScope(application);
  const res = await ServicesInstance.auth.getApplyData({
    data: paramData,
  });
  if (!current()) throw new DOMException('Permission scope changed', 'AbortError');
  // 无权限页以申请数据是否存在决定是否显示业务表单，缺少申请详情不能变成放行。
  const data = res.data ?? {};
  cacheApi('auth/getApplyData', JSON.stringify(paramData || {}), data);
  return { ...res, data };
}

export async function checkAndGetDataAction(application, paramData) {
  const current = permissionScope(application);
  const check = await checkAllowedAction(application, paramData);
  if (!current()) throw new DOMException('Permission scope changed', 'AbortError');
  if (check.isAllowed) return check;
  const { data } = await getApplyDataAction(application, paramData);
  if (!current()) throw new DOMException('Permission scope changed', 'AbortError');
  return { ...check, data };
}

export function requestFavoriteListAction(application, payload) {
  const state = application;
  const getters = application;

  application.updateFavoriteList([]);
  const favoriteSortType = payload?.sort ?? (localStorage.getItem('favoriteSortType') || 'NAME_ASC');
  storeCacheService.setLocalStorageMirror('favoriteSortType', favoriteSortType).catch(() => {});
  const timeZone = state.userMeta.time_zone || 'Asia/Shanghai';
  const query = {
    space_uid: payload?.spaceUid ?? state.spaceUid,
    order_type: favoriteSortType,
    source_type: isSceneRetrieve(state) ? 'scene' : 'index_set',
  };
  if (window.__IS_MONITOR_APM__) {
    Object.assign(query, {
      scope: JSON.stringify({
        app_name: window.MONITOR_APM_APP_NAME,
        service_name: window.MONITOR_APM_SERVICE_NAME,
      }),
    });
  }
  return ServicesInstance.favorite.getFavoriteByGroupList({ query }).then((resp) => {
    const results = (resp.data || []).map((item) => {
      item.favorites?.forEach((sub) => {
        sub.full_name = `${item.group_name}/${sub.name}`;
        sub.created_at = formatTimeZoneString(sub.created_at, timeZone);
        sub.updated_at = formatTimeZoneString(sub.updated_at, timeZone);
      });
      return item;
    });
    application.updateFavoriteList(results);
    cacheApi(
      'favorite/getFavoriteByGroupList',
      `${payload?.spaceUid ?? state.spaceUid}:${payload?.sort ?? 'NAME_ASC'}`,
      results,
    );
    return resp;
  });
}
