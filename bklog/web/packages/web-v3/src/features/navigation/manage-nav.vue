<!-- eslint-disable vue/no-v-for-template-key-on-child -->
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
  <div class="sub-nav-container">
    <div
      v-if="$route.meta.needBack"
      class="back-container"
      @click="handleBack"
    >
      <span class="bk-icon icon-arrows-left"></span>
    </div>
    <div class="main-title">{{ $route.meta.needBack ? getTitleName() : activeManageNav.name }}</div>
    <div
      v-if="isShowDetailName"
      class="collect-link"
    >
      <span class="bk-icon bklog-icon bklog-position"></span>
      {{ getBaseName() }}
    </div>
    <ul
      v-if="showSubNav && activeManageNav.children && !$route.meta.needBack"
      class="sub-nav-list"
      data-test-id="logCollection_ul_logCollectionNavBox"
    >
      <template v-for="navItem in activeManageNav.children" :key="navItem.id">
        <li
          :class="{ 'sub-nav-item': true, active: navItem.id === activeManageSubNav.id }"
          :data-test-id="`logCollectionNavBox_li_${navItem.id}`"
          @click="handleClickSubNav(navItem.id)"
        >
          {{ navItem.name }}
        </li>
      </template>
    </ul>
  </div>
</template>

<script>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';

  export default {
    props: {
      name: {
        type: String,
        default: '',
      },
      subNavList: {
        type: Array,
        default: null,
      },
      showSubNav: {
        type: Boolean,
        default: true,
      },
    },
    data() {
      return {
        baseRouteNameList: [
          // 展示详情名称的路由列表
          'log-index-set-manage',
          'manage-collection',
          'bkdata-index-set-manage',
          'bkdata-index-set-masking',
          'custom-report-detail',
          'es-index-set-manage',
          'bkdata-track-manage',
          'custom-report-edit',
          'es-index-set-edit',
          'es-index-set-masking',
          'bkdata-index-set-edit',
          'collectEdit',
          'collectField',
          'collectStorage',
          'collectMasking',
          'collectStart',
          'collectStop',
          'log-index-set-edit',
          'log-index-set-masking',
          'custom-report-masking',
          'bkdata-track-edit',
          'extract-link-edit',
          'clean-edit',
          'clean-template-edit',
        ],
      };
    },
    computed: {
      isShowDetailName() {
        // 是否需要展示详情名称
        return this.baseRouteNameList.includes(this.$route.name);
      },
      activeManageNav() {
        const childList = this.subNavList.map(m => m.children).flat(2);
        return childList.find(t => t.id === this.$route.meta.navId) ?? {};
      },
      activeManageSubNav() {
        // log-index-set: log-index-set-list
        // collection-item: collection-item-list
        const idmap = {
          'log-index-set': 'log-index-set-list',
          'collection-item': 'collection-item-list',
        };
        return this.activeManageNav?.children?.find(t => idmap[t.id] === this.$route.name) ?? {};
      },
    },
    methods: {
      handleClickSubNav(id) {
        if (this.activeManageSubNav.id !== id) {
          this.$router.push({
            name: id,
            query: {
              spaceUid: useApplicationStore().spaceUid,
            },
          });
        }
      },
      handleBack() {
        if (this.$route.meta.backName) {
          const {
            query: { backRoute, typeKey, indexSetId },
          } = this.$route;
          this.$router.push({
            name: backRoute ? backRoute : this.$route.meta.backName,
            query: {
              spaceUid: useApplicationStore().spaceUid,
              typeKey,
              indexSetId,
            },
          });
        }
      },
      // 根据路由名获取菜单名称
      getTitleName() {
        const map = {
          collectAdd: this.$t('route-新建采集项').replace('route-', ''),
          collectEdit: this.$t('route-编辑采集项').replace('route-', ''),
          collectField: this.$t('route-编辑采集项').replace('route-', ''),
          collectStorage: this.$t('route-编辑采集项').replace('route-', ''),
          collectStart: this.$t('route-编辑采集项').replace('route-', ''),
          collectStop: this.$t('route-编辑采集项').replace('route-', ''),
          collectMasking: this.$t('route-编辑采集项').replace('route-', ''),
          'manage-collection': this.$t('route-采集详情').replace('route-', ''),
          'log-index-set-create': this.$t('route-新建索引集').replace('route-', ''),
          'log-index-set-edit': this.$t('route-编辑索引集').replace('route-', ''),
          'log-index-set-manage': this.$t('route-采集详情').replace('route-', ''),
          'log-index-set-masking': this.$t('route-日志脱敏').replace('route-', ''),
          'bkdata-index-set-create': this.$t('route-新建索引集').replace('route-', ''),
          'bkdata-index-set-edit': this.$t('route-编辑索引集').replace('route-', ''),
          'bkdata-index-set-manage': this.$t('route-采集详情').replace('route-', ''),
          'bkdata-index-set-masking': this.$t('route-日志脱敏').replace('route-', ''),
          'es-index-set-create': this.$t('route-新建索引集').replace('route-', ''),
          'es-index-set-edit': this.$t('route-编辑索引集').replace('route-', ''),
          'es-index-set-manage': this.$t('route-采集详情').replace('route-', ''),
          'es-index-set-masking': this.$t('route-日志脱敏').replace('route-', ''),
          'bkdata-track-create': this.$t('route-新建索引集').replace('route-', ''),
          'bkdata-track-edit': this.$t('route-编辑索引集').replace('route-', ''),
          'bkdata-track-manage': this.$t('route-采集详情').replace('route-', ''),
          'extract-link-create': this.$t('route-新建提取链路').replace('route-', ''),
          'extract-link-edit': this.$t('route-编辑提取链路').replace('route-', ''),
          'clean-create': this.$t('route-新建清洗').replace('route-', ''),
          'clean-edit': this.$t('route-编辑清洗').replace('route-', ''),
          'clean-template-create': this.$t('route-新建清洗模板').replace('route-', ''),
          'clean-template-edit': this.$t('route-编辑清洗模板').replace('route-', ''),
          'extract-create': this.$t('route-新建日志提取任务').replace('route-', ''),
          'extract-clone': this.$t('route-克隆日志提取任务').replace('route-', ''),
          'custom-report-create': this.$t('route-新建自定义上报').replace('route-', ''),
          'custom-report-edit': this.$t('route-编辑自定义上报').replace('route-', ''),
          'custom-report-detail': this.$t('route-采集详情').replace('route-', ''),
          'custom-report-masking': this.$t('route-日志脱敏').replace('route-', ''),
          'clean-config': this.$t('route-清洗配置').replace('route-', ''),
        };
        return map[this.$route.name];
      },
      getBaseName() {
        const collectionName = useCollectionStore().$state.curCollect?.collector_config_name ?? '';
        const routerEditName = this.$route.query.editName ?? '';
        const storeIndexSetName = useCollectionStore().$state.curIndexSet?.index_set_name ?? '';
        const map = {
          'log-index-set-manage': storeIndexSetName,
          'bkdata-index-set-manage': storeIndexSetName,
          'bkdata-index-set-masking': storeIndexSetName,
          'bkdata-track-manage': storeIndexSetName,
          'es-index-set-manage': storeIndexSetName,
          'custom-report-edit': routerEditName,
          'es-index-set-edit': routerEditName,
          'es-index-set-masking': routerEditName,
          'bkdata-index-set-edit': routerEditName,
          'log-index-set-edit': routerEditName,
          'log-index-set-masking': routerEditName,
          'bkdata-track-edit': routerEditName,
          'extract-link-edit': routerEditName,
          'clean-edit': routerEditName,
          'clean-template-edit': routerEditName,
          'manage-collection': ['bkdata', 'es'].includes(this.$route.query.typeKey)
            ? storeIndexSetName
            : collectionName,
          'custom-report-detail': collectionName,
          'custom-report-masking': routerEditName,
          collectEdit: collectionName,
          collectField: collectionName,
          collectStorage: collectionName,
          collectMasking: collectionName,
          collectStart: collectionName,
          collectStop: collectionName,
        };
        return map[this.$route.name] ?? '';
      },
    },
  };
</script>

<style lang="scss" scoped>
  .sub-nav-container {
    position: absolute;
    top: 0;
    left: 0;
    z-index: var(--bklog-z-page);
    display: flex;
    align-items: center;
    width: 100%;
    box-sizing: border-box;
    height: var(--bklog-navigation-header-height);
    padding-inline: var(--bklog-space-16);
    gap: var(--bklog-space-8);
    line-height: var(--bklog-space-24);
    background-color: var(--bklog-surface);
    border-bottom: var(--bklog-border-width, 1px) solid var(--bk-border-weak);
    box-shadow: var(--bklog-card-shadow);

    .main-title {
      padding-inline: 0;
      font-size: var(--bklog-font-large);
      color: var(--bklog-standard-control-text-hover);
    }

    .back-container {
      .icon-arrows-left {
        font-size: 30px;
        color: var(--bklog-brand-primary);
        cursor: pointer;

        &:hover {
          color: var(--bklog-brand-hover);
        }
      }
    }

    .sub-nav-list {
      display: flex;
      gap: calc(2 * var(--bklog-space-16));
      padding: 0;
      margin: 0;
      margin-inline-start: var(--bklog-space-24);
      font-size: var(--bklog-font-action);
      color: var(--bklog-standard-control-text);
      list-style: none;

      .sub-nav-item {
        display: flex;
        align-items: center;
        height: var(--bklog-tab-height);
        line-height: var(--bklog-line-height-action);
        cursor: pointer;
        transition: color 0.3s;

        &:hover,
        &.active {
          color: var(--bklog-brand-primary);
        }

        &.active {
          box-shadow: inset 0 calc(-1 * var(--bklog-space-2)) var(--bklog-brand-primary);
        }
      }
    }

    .collect-link {
      padding: 0 9px;
      margin-left: 12px;
      font-size: 12px;
      color: var(--bk-text-body);
      background: #f0f1f5;
      border-radius: 2px;

      .icon-position {
        font-size: 14px;
        color: var(--bk-text-disabled);
      }
    }
  }
</style>
