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

export interface DevManageMenuChildSpec {
  id: string;
  name: string;
  icon: string;
}

export interface DevManageMenuGroupSpec {
  id: string;
  name: string;
  keyword: string;
  children: DevManageMenuChildSpec[];
}

export interface ManageMenuNode {
  id: string;
  name?: string;
  feature?: string;
  icon?: string;
  keyword?: string;
  children?: ManageMenuNode[];
  [key: string]: any;
}

/**
 * 临时本地开发测试用：补齐管理目录下所有受环境 / 开关 / 超管权限过滤的已注册菜单目录。
 * 仅在本地 dev 启动显式传入 BKLOG_DEV_UNLOCK_MANAGE_MENUS=1 时生效，生产构建编译期固定为 false。
 * 测试完成后可直接移除本文件及相关调用。
 */
export const DEV_UNLOCK_MANAGE_MENU_GROUPS: DevManageMenuGroupSpec[] = [
  {
    id: 'manage-access',
    name: '日志接入',
    keyword: '接入',
    children: [
      { id: 'log-collection', name: '日志采集', icon: 'rizhicaiji' },
      { id: 'tgpa-task', name: '客户端日志', icon: 'client-log' },
      // V3 版本移除计算平台、第三方ES、自定义上报三个模块入口，不做渲染
      // { id: 'bk-data-collection', name: '计算平台', icon: 'calculation-fill' },
      // { id: 'es-collection', name: '第三方ES', icon: 'elasticsearch' },
      // { id: 'custom-report', name: '自定义上报', icon: 'menu-custom' },
    ],
  },
  {
    id: 'log-clean',
    name: '日志清洗',
    keyword: '清洗',
    children: [
      { id: 'clean-list', name: '清洗列表', icon: 'info-fill--2' },
      { id: 'clean-templates', name: '清洗模板', icon: 'qingximoban' },
      { id: 'log-desensitize', name: '日志脱敏', icon: 'rizhituomin' },
      { id: 'grok-manage', name: 'Grok管理', icon: 'grok' },
    ],
  },
  {
    id: 'log-archive',
    name: '日志归档',
    keyword: '归档',
    children: [
      { id: 'archive-repository', name: '归档仓库', icon: 'new-_empty-fill' },
      { id: 'archive-list', name: '归档列表', icon: 'guidangliebiao' },
      { id: 'archive-restore', name: '归档回溯', icon: 'guidanghuisu' },
    ],
  },
  {
    id: 'manage-extract-strategy',
    name: '日志提取',
    keyword: '提取',
    children: [
      { id: 'manage-log-extract', name: '日志提取配置', icon: 'cc-log' },
      { id: 'log-extract-task', name: '日志提取任务', icon: 'rizhitiqurenwu' },
      { id: 'extract-link-manage', name: '提取链路管理', icon: 'assembly-line-fill' },
    ],
  },
  {
    id: 'trace-track',
    name: '全链路追踪',
    keyword: 'trace',
    children: [
      { id: 'collection-track', name: '采集接入', icon: 'rizhicaiji' },
      { id: 'bk-data-track', name: '计算平台', icon: 'cc-cabinet' },
      { id: 'sdk-track', name: 'SDK接入', icon: 'sdk' },
    ],
  },
  {
    id: 'es-cluster-status',
    name: 'ES集群',
    keyword: '集群',
    children: [
      { id: 'es-cluster-manage', name: '集群管理', icon: 'cc-influxdb' },
    ],
  },
  {
    id: 'report',
    name: '订阅',
    keyword: '订阅',
    children: [
      { id: 'report-manage', name: '订阅管理', icon: 'email-shape' },
    ],
  },
  {
    id: 'manage-data-link',
    name: '设置',
    keyword: '设置',
    children: [
      { id: 'manage-data-link-conf', name: '采集链路管理', icon: 'log-setting' },
    ],
  },
];

export const isDevUnlockManageMenusEnabled = (override?: boolean): boolean => {
  if (typeof override === 'boolean') {
    return override;
  }
  const isDevRuntime = Boolean(import.meta.env && import.meta.env.DEV);
  return (
    isDevRuntime
    && typeof __BKLOG_DEV_UNLOCK_MANAGE_MENUS__ !== 'undefined'
    && Boolean(__BKLOG_DEV_UNLOCK_MANAGE_MENUS__)
  );
};

export const unlockDevManageMenuTree = (
  menuList: ManageMenuNode[],
  translate: (key: string) => string = (key) => key,
  enabled?: boolean,
): ManageMenuNode[] => {
  if (!isDevUnlockManageMenusEnabled(enabled) || !Array.isArray(menuList)) {
    return menuList;
  }

  const manageMenu = menuList.find((item) => item?.id === 'manage');
  if (!manageMenu) {
    return menuList;
  }

  const existingGroups = Array.isArray(manageMenu.children) ? manageMenu.children.filter(Boolean) : [];
  const existingGroupMap = new Map<string, ManageMenuNode>();
  existingGroups.forEach((group) => {
    if (group?.id && !existingGroupMap.has(group.id)) {
      existingGroupMap.set(group.id, group);
    }
  });

  const mergedGroups: ManageMenuNode[] = [];
  const handledGroupIds = new Set<string>();

  DEV_UNLOCK_MANAGE_MENU_GROUPS.forEach((spec) => {
    handledGroupIds.add(spec.id);
    const existingGroup = existingGroupMap.get(spec.id);
    const existingChildren = Array.isArray(existingGroup?.children) ? existingGroup.children.filter(Boolean) : [];
    const existingChildMap = new Map<string, ManageMenuNode>();
    existingChildren.forEach((child) => {
      if (child?.id && !existingChildMap.has(child.id)) {
        existingChildMap.set(child.id, child);
      }
    });

    const mergedChildren: ManageMenuNode[] = [];
    const handledChildIds = new Set<string>();

    spec.children.forEach((childSpec) => {
      handledChildIds.add(childSpec.id);
      const existingChild = existingChildMap.get(childSpec.id);
      if (existingChild) {
        mergedChildren.push({
          ...existingChild,
          feature: 'on',
          icon: existingChild.icon || childSpec.icon,
        });
      } else {
        mergedChildren.push({
          id: childSpec.id,
          name: translate(childSpec.name),
          feature: 'on',
          icon: childSpec.icon,
        });
      }
    });

    existingChildren.forEach((child) => {
      if (child?.id && !handledChildIds.has(child.id)) {
        mergedChildren.push(child);
      }
    });

    if (existingGroup) {
      mergedGroups.push({
        ...existingGroup,
        feature: 'on',
        keyword: existingGroup.keyword || translate(spec.keyword),
        children: mergedChildren,
      });
    } else {
      mergedGroups.push({
        id: spec.id,
        name: translate(spec.name),
        feature: 'on',
        icon: '',
        keyword: translate(spec.keyword),
        children: mergedChildren,
      });
    }
  });

  existingGroups.forEach((group) => {
    if (group?.id && !handledGroupIds.has(group.id)) {
      mergedGroups.push(group);
    }
  });

  manageMenu.feature = 'on';
  manageMenu.children = mergedGroups;

  return menuList;
};
