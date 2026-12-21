<!--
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
-->

<template>
  <router-view
    v-if="isHeadless"
    :key="refreshKey"
    class="manage-content manage-content-headless"
    :class="{ 'manage-ui-aligned': alignManagementList }"
  ></router-view>
  <div v-else class="bk-log-navigation">
    <aside class="manage-sidebar" :class="{ 'is-fixed': isFixed }">
      <div
        class="manage-sidebar-slider"
        :class="{ 'is-expanded': isExpand }"
        @mouseenter="handleMouseEnter"
        @mouseleave="handleMouseLeave"
      >
        <t-menu
          :value="activeManageNav.id || ''"
          :collapsed="false"
          width="100%"
          theme="dark"
        >
          <template v-for="groupItem in menuList" :key="groupItem.id">
            <t-menu-group
              v-if="getGroupChildren(groupItem.children).length"
              :title="isExpand ? groupItem.name : groupItem.keyword"
            >
              <template v-for="navItem in getGroupChildren(groupItem.children)" :key="navItem.id">
                <a
                  class="nav-item"
                  :data-test-id="`navBox_nav_${navItem.id}`"
                  :href="getRouteHref(navItem.id)"
                  :aria-label="navItem.name"
                  :aria-current="activeManageNav.id === navItem.id ? 'page' : undefined"
                  @click="handleMenuAnchorClick($event, navItem.id)"
                >
                  <t-menu-item :value="navItem.id">
                    <template #icon><i :class="getMenuIcon(navItem)"></i></template>
                    <span class="nav-item-name">{{ navItem.name }}</span>
                  </t-menu-item>
                </a>
              </template>
            </t-menu-group>
          </template>
        </t-menu>
        <div class="nav-slider-footer">
          <button
            type="button"
            class="footer-icon is-left"
            :aria-label="$t('management_sidebar_pin')"
            :aria-pressed="isFixed"
            @click.stop="handleFix"
          >
            <span class="footer-icon-svg" :style="{ transform: isFixed ? 'rotate(180deg)' : 'rotate(0deg)' }">
              <svg aria-hidden="true" viewBox="0 0 64 64" xmlns="http://www.w3.org/2000/svg">
                <path d="M31,13.5l-4.77,4.77,9.54,9.55H4v6.36H35.76l-9.53,9.55L31,48.5,48.47,31Zm22.65,0v35H60v-35Z" />
              </svg>
            </span>
          </button>
        </div>
      </div>
    </aside>
    <div class="navigation-content">
      <auth-container-page v-if="authPageInfo" :info="authPageInfo"></auth-container-page>
      <div class="manage-container">
        <div class="manage-main">
          <sub-nav :sub-nav-list="menuList" :show-sub-nav="showSubNav"></sub-nav>
          <router-view
            :key="refreshKey"
            class="manage-content"
            :class="{ 'manage-ui-aligned': alignManagementList }"
          ></router-view>
          <manage-content-skeleton v-if="pendingView" class="manage-pending-view" />
        </div>
      </div>
    </div>
  </div>
</template>

<script>
import { mapState as mapPiniaState } from 'pinia';
import { onScopeDispose, shallowRef } from 'vue';
import { isNavigationFailure, NavigationFailureType, onBeforeRouteUpdate, useRouter } from 'vue-router';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';

import { Menu as TMenu, MenuGroup as TMenuGroup, MenuItem as TMenuItem } from 'tdesign-vue-next';
import SubNav from '@/features/navigation/manage-nav';
import AuthContainerPage from '@/shared/ui/common/auth-container-page.vue';
import { ManageContentSkeleton } from '@/shared/ui/loading/route-view-skeleton';

import { isFeatureToggleOn } from '@/app/state/helper';
import '@/shared/styles/theme/management-lists.scss';

// V3 版本移除计算平台、第三方ES、自定义上报三个侧边栏模块入口，不做渲染
const V3_REMOVED_MANAGE_MENUS = ['bk-data-collection', 'es-collection', 'custom-report'];

export default {
  name: 'ManageIndex',
  components: {
    SubNav,
    AuthContainerPage,
    ManageContentSkeleton,
    TMenu,
    TMenuGroup,
    TMenuItem,
  },
  props: {
    showSubNav: {
      type: Boolean,
      default: true,
    },
  },
  setup() {
    // Native Router loaders run before navigation commits. Keep the current view mounted for its guards.
    const router = useRouter();
    const pendingView = shallowRef(null);
    onBeforeRouteUpdate(to => {
      pendingView.value = to.matched.some(record => typeof record.components?.default === 'function') ? to.matched : null;
    });
    const finish = (to, failure) => {
      // A superseded loader can finish after the next navigation has already started.
      if (to?.matched === pendingView.value || isNavigationFailure(failure, NavigationFailureType.duplicated)) {
        pendingView.value = null;
      }
    };
    onScopeDispose(router.afterEach((to, _from, failure) => finish(to, failure)));
    onScopeDispose(router.onError((error, to) => finish(to, error)));
    return { pendingView };
  },
  data() {
    return {
      navThemeColor: '#2c354d',
      isExpand: false,
      isFixed: false,
      hoverEnterTimer: null,
      refreshKey: '',
    };
  },
  computed: {
    alignManagementList() {
      return this.$route.meta.navId !== 'log-collection'
        && !/^\/manage\/log-collection(?:\/|$)/.test(this.$route.path);
    },
    ...mapPiniaState(useApplicationStore, ['topMenu', 'spaceUid', 'bkBizId', 'isExternal', 'globals']),
    authPageInfo() {
      return this.isHeadless ? null : useGlobalsStore().authContainerInfo;
    },
    manageNavList() {
      if (this.isHeadless) {
        return [];
      }
      return (this.topMenu || []).find((item) => item.id === 'manage')?.children || [];
    },
    menuList() {
      const list = (this.manageNavList || []).filter(Boolean).map((menu) => ({
        ...menu,
        children: menu.children || [],
      }));
      if (this.isExternal) {
        // 外部版只保留【日志提取】菜单
        return list.filter((menu) => menu.id === 'manage-extract-strategy');
      }
      return list;
    },
    activeManageNav() {
      if (this.isHeadless) {
        return {};
      }
      const childList = this.menuList
        .map((m) => m.children || [])
        .flat(2)
        .filter(Boolean);
      return childList.find((t) => t.id === this.$route.meta?.navId) ?? {};
    },
    isHeadless() {
      return this.$route.query.hl === '1';
    },
  },
  watch: {
    '$route.query.spaceUid'(newSpaceUid, oldSpaceUid) {
      if (newSpaceUid !== oldSpaceUid) {
        const navId = this.$route.meta?.navId;
        const shouldRedirect =
          (navId === 'tgpa-task' && !this.checkTgpaTaskFeatureToggle()) ||
          (navId === 'log-desensitize' && !useApplicationStore().isShowMaskingTemplate);

        if (shouldRedirect) {
          this.redirectToFirstMenuItem();
          return;
        }

        // 检查当前是否在 log_manage_v2 需要隐藏的路由
        const isV2HiddenRoute = this.checkIfV2HiddenRoute();
        if (isV2HiddenRoute && this.checkLogManageV2()) {
          this.redirectToFirstMenuItem();
          return;
        }

        // 获取最外层路径
        const topLevelRoute = this.getTopLevelRoute();

        this.$router
          .replace({
            name: topLevelRoute,
            query: {
              ...this.$route.query,
              spaceUid: this.spaceUid,
              bizId: this.bkBizId,
            },
          })
          .then(() => {
            this.updateRefreshKey();
          });
      }
    },
  },
  created() {
    this.refreshKey = this.buildRefreshKey();
    this.isFixed = localStorage.getItem('bklog-manage-nav-fixed') === 'true';
    this.isExpand = this.isFixed;
  },
  mounted() {
    const bkBizId = useApplicationStore().bkBizId;
    const spaceUid = useApplicationStore().spaceUid;

    this.$router
      .replace({
        query: {
          bizId: bkBizId,
          spaceUid,
          ...this.$route.query,
        },
      })
      .then(() => {
        this.updateRefreshKey();
      });
  },
  beforeUnmount() {
    this.clearHoverTimer();
  },
  methods: {
    buildRefreshKey() {
      return `${this.$router.name}_${this.$route.query.spaceUid ?? ''}`;
    },
    updateRefreshKey() {
      const nextKey = this.buildRefreshKey();
      if (nextKey !== this.refreshKey) {
        this.refreshKey = nextKey;
      }
    },
    getMenuIcon(item) {
      if (item.icon) {
        return `bklog-icon bklog-${item.icon}`;
      }
      return 'bk-icon icon-home-shape';
    },
    handleMenuAnchorClick(event, id) {
      // Preserve native new-tab/copy-link behavior for modified anchor clicks.
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button !== 0) return;
      event.preventDefault();
      this.handleClickNavItem(id);
    },
    handleClickNavItem(id) {
      if (!this.isValidRouteName(id)) return;
      this.$router.push({
        name: id,
        query: {
          spaceUid: useApplicationStore().spaceUid,
        },
      });
    },
    clearHoverTimer() {
      if (this.hoverEnterTimer) {
        clearTimeout(this.hoverEnterTimer);
        this.hoverEnterTimer = null;
      }
    },
    handleMouseEnter() {
      if (this.isFixed) return;
      this.clearHoverTimer();
      this.hoverEnterTimer = setTimeout(() => {
        this.isExpand = true;
        this.hoverEnterTimer = null;
      }, 100);
    },
    handleMouseLeave() {
      if (this.isFixed) return;
      this.clearHoverTimer();
      this.isExpand = false;
    },
    handleFix() {
      this.clearHoverTimer();
      this.isFixed = !this.isFixed;
      this.isExpand = this.isFixed;
      localStorage.setItem('bklog-manage-nav-fixed', String(this.isFixed));
    },
    handleToggle(data) {
      if (typeof data === 'boolean') {
        this.isExpand = data;
      }
    },
    // 获取当前路由的最外层路径，用于切换业务时跳转到菜单栏目录项
    getTopLevelRoute() {
      const currentPath = this.$route.path;
      const match = currentPath.match(/^\/manage\/([^/]+)/); // 匹配 /manage/xxx 的模式

      if (match) return match[1]; // 返回紧跟 /manage 的路径段

      return 'manage';
    },
    isValidRouteName(name) {
      if (!name) return false;
      return this.$router.getRoutes().some((route) => route.name === name);
    },
    getGroupChildren(list = []) {
      const safeList = (list || []).filter(Boolean);
      if (this.isExternal) {
        // 外部版只保留【日志提取任务】
        return safeList.filter((menu) => menu.id === 'log-extract-task' && this.isValidRouteName(menu.id));
      }
      // 仅展示已注册且未被 V3 移除的可见路由项，过滤 collectAccess / addIndexSet 等权限元数据菜单
      return safeList.filter(({ id }) => this.shouldShowMenuItem(id));
    },
    getRouteHref(pageName) {
      if (!this.isValidRouteName(pageName)) {
        return '#';
      }
      const newUrl = this.$router.resolve({
        name: pageName,
        query: {
          spaceUid: useApplicationStore().spaceUid,
        },
      });
      return newUrl.href;
    },
    // 判断是否应该显示菜单项
    shouldShowMenuItem(menuId) {
      if (!this.isValidRouteName(menuId)) {
        return false;
      }
      // V3 版本移除计算平台、第三方ES、自定义上报三个模块入口，不做渲染
      if (V3_REMOVED_MANAGE_MENUS.includes(menuId)) {
        return false;
      }
      // 如果是 tgpa-task 菜单项，需要检查功能开关
      if (menuId === 'tgpa-task') {
        return this.checkTgpaTaskFeatureToggle();
      }

      if (menuId === 'log-desensitize') {
        return useApplicationStore().isShowMaskingTemplate;
      }

      // // 如果是新版采集(log_manage_v2)启用，则隐藏计算平台、第三方ES、自定义上报
      // const v2HiddenMenus = ['bk-data-collection', 'es-collection', 'custom-report'];
      // if (v2HiddenMenus.includes(menuId)) {
      //   return !this.checkLogManageV2();
      // }

      // 其他菜单项默认显示
      return true;
    },
    // 检查 tgpa_task 功能开关
    checkTgpaTaskFeatureToggle() {
      const bizId = useApplicationStore().bkBizId;
      const spaceUid = useApplicationStore().spaceUid;
      return isFeatureToggleOn('tgpa_task', [String(bizId), String(spaceUid)], { defaultEnabled: true });
    },
    // 检查当前路由是否为 log_manage_v2 启用后需要隐藏的路由
    checkIfV2HiddenRoute() {
      const hiddenNavIds = ['bk-data-collection', 'es-collection', 'custom-report'];
      return hiddenNavIds.includes(this.$route.meta?.navId);
    },
    // 检查 log_manage_v2 功能开关（是否启用新版采集）
    checkLogManageV2() {
      return isFeatureToggleOn('log_manage_v2', [String(this.bkBizId), String(this.spaceUid)]);
    },
    // 跳转到manage首页
    redirectToFirstMenuItem() {
      // 根据是否为外部版决定跳转目标
      if (this.isExternal) {
        // 外部版跳转到日志提取任务
        this.$router.replace({
          name: 'log-extract-task',
          query: {
            spaceUid: this.spaceUid,
            bizId: this.bkBizId,
          },
        });
      } else {
        // 直接跳转到 manage 路由，让路由的 redirect 逻辑自动处理
        this.$router.replace({
          name: 'manage',
          query: {
            spaceUid: this.spaceUid,
            bizId: this.bkBizId,
          },
        });
      }
    },
  },
};
</script>

<style lang="scss" scoped>
@use '../../../shared/styles/mixins/scroller.scss' as *;
.bk-log-navigation {
  --bklog-manage-menu-width: 240px;
  --bklog-manage-menu-width-collapsed: 60px;

  display: flex;
  width: 100%;
  height: 100%;
  min-height: 0;
  overflow: hidden;
}

.manage-sidebar {
  position: relative;
  z-index: var(--bklog-z-nav-top);
  flex: 0 0 var(--bklog-manage-menu-width-collapsed);
  width: var(--bklog-manage-menu-width-collapsed);
  min-width: 0;
  height: 100%;
  // 窗口低于应用壳的最小高度时，底部按钮仍需留在可视区。
  max-height: calc(100dvh - var(--bklog-navigation-header-height) - var(--notice-component-height, 0px));
  overflow: visible;
  transition: width 0.3s cubic-bezier(0.4, 0, 0.2, 1);

  .log-search-container.as-iframe & {
    max-height: 100dvh;
  }

  &.is-fixed {
    flex-basis: var(--bklog-manage-menu-width);
    width: var(--bklog-manage-menu-width);
  }
}

.manage-sidebar-slider {
  --manage-nav-motion: 0.3s cubic-bezier(0.4, 0, 0.2, 1);

  position: relative;
  display: flex;
  flex-direction: column;
  width: var(--bklog-manage-menu-width-collapsed);
  height: 100%;
  overflow: hidden;
  background: var(--bklog-navigation-surface, #2c354d);
  container-type: inline-size;
  container-name: manage-side-nav;
  transition: width var(--manage-nav-motion);

  &.is-expanded {
    width: var(--bklog-manage-menu-width);
  }

  // 仅外层参与侧栏布局，保留 TDesign 内层的 100% 高度，让长菜单在页脚上方滚动。
  :deep(.t-default-menu) {
    flex: 1;
    width: 100%;
    min-width: 0;
    min-height: 0;
    overflow: hidden;
    --td-gray-color-13: var(--bklog-navigation-surface);
    --td-font-white-2: var(--bklog-navigation-header-text);
    --td-gray-color-10: #3b4660;
  }

  :deep(.t-default-menu .t-menu) {
    box-sizing: border-box;
    width: 100%;
    min-height: 0;
    padding: var(--bklog-space-12) var(--bklog-space-16) 0;
    overflow-y: auto;
    gap: var(--bklog-space-8);
    scrollbar-width: none;
    transition: padding var(--manage-nav-motion);

    &::-webkit-scrollbar {
      display: none;
      width: 0;
      height: 0;
    }
  }

  :deep(.t-default-menu .t-menu-group) {
    min-height: 0;
  }

  :deep(.t-default-menu .t-menu-group + .t-menu-group) {
    margin-top: var(--bklog-space-16);
  }

  :deep(.t-default-menu .t-menu-group:first-child .t-menu-group__title) {
    padding-top: 0;
  }

  :deep(.t-default-menu .t-menu-group__title) {
    display: flex;
    align-items: center;
    justify-content: flex-start;
    box-sizing: border-box;
    align-self: stretch;
    width: 100%;
    min-width: 0;
    height: calc(var(--bklog-control-size-medium) + var(--bklog-space-4));
    min-height: calc(var(--bklog-control-size-medium) + var(--bklog-space-4));
    padding: 0 0 0 var(--bklog-space-2);
    margin: 0;
    overflow: hidden;
    font-size: var(--bklog-font-body);
    font-weight: 400;
    line-height: var(--bklog-line-height-body);
    color: var(--bklog-standard-control-border-hover);
    text-align: left;
    white-space: nowrap;
    transition: margin-left var(--manage-nav-motion), width var(--manage-nav-motion);
  }

  :deep(.t-default-menu .t-menu-group__title::after) {
    display: none;
  }

  :deep(.t-default-menu .t-menu .t-menu-group > .nav-item) {
    height: calc(var(--bklog-control-size-medium) + var(--bklog-space-4));
    padding: 0;
    margin: 0;
  }

  :deep(.t-default-menu .t-menu .t-menu__item) {
    justify-content: flex-start;
    box-sizing: border-box;
    width: 100%;
    height: calc(var(--bklog-control-size-medium) + var(--bklog-space-4));
    min-height: calc(var(--bklog-control-size-medium) + var(--bklog-space-4));
    padding: 0 calc(var(--bklog-space-8) + var(--bklog-space-2));
    margin: 0;
    overflow: hidden;
    font-size: var(--bklog-font-action, 14px);
    border-radius: var(--bklog-standard-control-radius);
    transition: padding var(--manage-nav-motion), width var(--manage-nav-motion);

    > i {
      flex: 0 0 var(--bklog-font-large, 16px);
      width: var(--bklog-font-large, 16px);
      margin-right: var(--bklog-space-12);
      font-size: var(--bklog-font-large, 16px);
      text-align: center;
      transition: margin-right var(--manage-nav-motion);
    }
  }

  .nav-item {
    display: block;
    color: inherit;
    text-decoration: none;

    &:focus-visible {
      outline: 2px solid var(--bklog-border-focus-light);
      outline-offset: -2px;
      border-radius: var(--bklog-standard-control-radius);
    }
  }

  .nav-item-name {
    overflow: hidden;
    white-space: nowrap;
    transition: opacity var(--manage-nav-motion);
  }

  &:not(.is-expanded) {
    :deep(.t-default-menu .t-menu) {
      padding: var(--bklog-space-12) var(--bklog-space-12) 0;
    }

    :deep(.t-default-menu .t-menu-group__title) {
      margin-left: var(--bklog-space-4);
      width: calc(100% - var(--bklog-space-4));
    }

    :deep(.t-default-menu .t-menu .t-menu__item > i) {
      margin-right: 0;
    }

    .nav-item-name,
    :deep(.t-menu__content) {
      opacity: 0;
      pointer-events: none;
    }
  }
}

.nav-slider-footer {
  display: flex;
  flex: 0 0 var(--bklog-navigation-header-height);
  align-items: center;
  justify-content: flex-start;
  padding-inline-start: calc(var(--bklog-space-16) + var(--bklog-space-2));
  transition: padding-inline-start 0.3s cubic-bezier(0.4, 0, 0.2, 1);

  .footer-icon {
    display: flex;
    align-items: center;
    justify-content: center;
    width: var(--bklog-control-size-medium);
    height: var(--bklog-control-size-medium);
    padding: 0;
    color: var(--bklog-navigation-header-text);
    background: transparent;
    border: 0;
    border-radius: 100%;
    cursor: pointer;

    &:hover,
    &:focus-visible {
      color: var(--bklog-navigation-selector-text);
      background: var(--bklog-navigation-selector-surface);
    }

    &:focus-visible {
      outline: 2px solid var(--bklog-border-focus-light);
      outline-offset: -2px;
    }
  }

  .footer-icon-svg {
    display: flex;
    align-items: center;
    justify-content: center;
    width: var(--bklog-space-20);
    height: var(--bklog-space-20);
    font-size: var(--bklog-space-20);
    transition: transform 0.3s cubic-bezier(0.4, 0, 0.2, 1);

    svg {
      width: 1em;
      height: 1em;
      fill: currentcolor;
    }
  }
}

@container manage-side-nav (max-width: 72px) {
  .nav-slider-footer {
    padding-inline-start: calc(var(--bklog-space-12) + var(--bklog-space-2));
  }
}

@media (max-width: 640px) {
  .manage-sidebar.is-fixed {
    flex-basis: var(--bklog-manage-menu-width-collapsed);
    width: var(--bklog-manage-menu-width-collapsed);
  }
}

@media (prefers-reduced-motion: reduce) {
  .manage-sidebar,
  .manage-sidebar-slider,
  .nav-slider-footer .footer-icon-svg {
    transition: none;
  }
}

.navigation-content {
  flex: 1;
  min-width: 0;
  height: 100%;
  overflow: hidden;
}

.manage-container {
  height: 100%;

  .manage-content {
    position: relative;
    top: var(--bklog-navigation-header-height);
    height: calc(100% - var(--bklog-navigation-header-height));
    overflow: auto;

    @include scroller($backgroundColor: var(--bk-border-weak), $width: 4px);
  }

  .manage-main {
    position: relative;
    height: 100%;

    .manage-pending-view {
      position: absolute;
      inset: var(--bklog-navigation-header-height) 0 0;
      height: auto;
    }

    &:has(.log-archive-list, .log-archive-repository, .log-archive-restore, .grok-manage, .extract-auth-manage, .log-clean-container, .masking-list-container, .es-access-container) {
      display: flow-root;
      background: var(--bk-bg-page);

      > .manage-content {
        box-sizing: border-box;
        top: calc(var(--bklog-navigation-header-height) + var(--bklog-space-16));
        height: calc(100% - var(--bklog-navigation-header-height) - 2 * var(--bklog-space-16));
        margin: 0 var(--bklog-space-16) var(--bklog-space-16);
        overflow: hidden;
      }
    }
  }

  :deep(.bk-table) {
    background: var(--bklog-surface);

    .cell {
      display: block;
    }

    .bk-table-pagination-wrapper {
      background: var(--bklog-surface);
    }
  }
}
</style>
