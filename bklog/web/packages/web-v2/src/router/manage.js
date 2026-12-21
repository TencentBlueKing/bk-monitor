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

import { isFeatureToggleOn } from '@/hooks/use-feature-toggle';
import { markBranch, markStageReady } from '@/common/analyze-trace';

// 嵌套路由视图组件声明（用于实现多层嵌套路由结构时，多级 children 路由的占位）
const LogCollectionView = { name: 'LogCollection', template: '<router-view></router-view>' };
const CollectionItemView = { name: 'CollectionItemView', template: '<router-view></router-view>' };
const IndexSetView = { name: 'IndexSet', template: '<router-view :key="Date.now()"></router-view>' };
const CustomReportView = { name: 'CustomReportView', template: '<router-view></router-view>' };
const ExtractLinkView = { name: 'ExtractLinkView', template: '<router-view></router-view>' };
const LogCleanView = { name: 'LogCleanView', template: '<router-view></router-view>' };
const LogCleanTempView = { name: 'LogCleanTempView', template: '<router-view></router-view>' };
const LogDesensitizeView = { name: 'LogDesensitizeView', template: '<router-view></router-view>' };

// 管理模块各组件异步声明（用于路由懒加载）
// 冷启动时布局可能先于全局组件注册完成，未解析的 bk-navigation 不会渲染菜单插槽和滚动容器。
// 复用入口已发起的分包加载，只让管理布局等待；两种模式独立缓存，避免轻量页加载完整组件集。
const createManageView = headless => () =>
  Promise.all([
    import(/* webpackChunkName: 'manage' */ '@/views/manage'),
    headless
      ? import(/* webpackChunkName: 'demand-import-lite' */ '@/common/demand-import-lite')
      : import(/* webpackChunkName: 'demand-import' */ '@/common/demand-import'),
  ]).then(([view]) => view);
const Manage = createManageView(false);
const HeadlessManage = createManageView(true);
const CollectionItem = () => import(/* webpackChunkName: 'collection' */ '@/views/manage-v2/log-collection/index.tsx');
const OldCollectionItem = () =>
  import(/* webpackChunkName: 'collection-item' */ '@/views/manage/manage-access/log-collection/collection-item');
const AccessSteps = () =>
  import(
    /* webpackChunkName: 'access-steps' */ '@/views/manage-v2/log-collection/components/create-operation/index.tsx'
  );
const ManageCollection = () =>
  import(
    /* webpackChunkName: 'manage-collection' */ '@/views/manage/manage-access/log-collection/collection-item/manage-collection'
  );
const oldAccessSteps = () => import(/* webpackChunkName: 'access-steps' */ '@/components/collection-access');
const ClientLog = () => import(/* webpackChunkName: 'client-log' */ '@/views/manage-v2/client-log/index.tsx');
const IndexList = () =>
  import(/* webpackChunkName: 'index-set' */ '@/views/manage/manage-access/components/index-set/list');
const ManageIndex = () =>
  import(/* webpackChunkName: 'mange-index' */ '@/views/manage/manage-access/components/index-set/manage');
const CreateIndex = () =>
  import(/* webpackChunkName: 'create-index' */ '@/views/manage/manage-access/components/index-set/create');
const CustomReportList = () =>
  import(/* webpackChunkName: 'create-index' */ '@/views/manage/manage-access/custom-report/list');
const CustomReportCreate = () =>
  import(/* webpackChunkName: 'create-index' */ '@/views/manage/manage-access/custom-report/create');
const CustomReportDetail = () =>
  import(/* webpackChunkName: 'create-index' */ '@/views/manage/manage-access/custom-report/detail');
const CollectionTrack = () =>
  import(/* webpackChunkName: 'collection-track' */ '@/views/manage/trace-track/collection-track');
const SdkTrack = () => import(/* webpackChunkName: 'sdk-track' */ '@/views/manage/trace-track/sdk-track');
const cleanList = () => import(/* webpackChunkName: 'sdk-track' */ '@/views/manage/log-clean/clean-manage/list');
const cleanCreate = () => import(/* webpackChunkName: 'sdk-track' */ '@/views/manage/log-clean/clean-manage/create');
const cleanTempCreate = () =>
  import(/* webpackChunkName: 'sdk-track' */ '@/views/manage/log-clean/clean-template/create');
const cleanTemplate = () =>
  import(/* webpackChunkName: 'v2-sdk-track' */ '@/views/manage-v2/log-clean/clean-template/list');
const ArchiveRepository = () =>
  import(/* webpackChunkName: 'sdk-track' */ '@/views/manage-v2/log-archive/archive-repository/index.tsx');
const ArchiveList = () =>
  import(/* webpackChunkName: 'sdk-track' */ '@/views/manage-v2/log-archive/archive-list/index.tsx');
const ArchiveRestore = () =>
  import(/* webpackChunkName: 'sdk-track' */ '@/views/manage-v2/log-archive/archive-restore/index.tsx');
const ReportManage = () => import(/* webpackChunkName: 'report-manage' */ '@/views/manage/report-management');
const ExtractConfig = () =>
  import(/* webpackChunkName: 'manage-extract-permission' */ '@/views/manage-v2/log-extract/extract-config/index.tsx');
const extract = () =>
  import(/* webpackChunkName: 'logExtract' */ '@/views/manage-v2/log-extract/extract-task/index.tsx');
const extractHome = () =>
  import(/* webpackChunkName: 'extract-home' */ '@/views/manage-v2/log-extract/extract-task/task-list/index.tsx');
const extractCreate = () =>
  import(/* webpackChunkName: 'extract-create' */ '@/views/manage-v2/log-extract/extract-task/task-create/index.tsx');
const ExtractLinkList = () =>
  import(/* webpackChunkName: 'extract-link-manage' */ '@/views/manage-v2/log-extract/extract-link/link-list.tsx');
const ExtractLinkCreate = () =>
  import(/* webpackChunkName: 'extract-link-manage' */ '@/views/manage-v2/log-extract/extract-link/link-create.tsx');
const ClusterMess = () =>
  import(/* webpackChunkName: 'es-cluster-mess' */ '@/views/manage-v2/es-cluster/cluster-manage/index.tsx');
const DataLinkConf = () =>
  import(/* webpackChunkName: 'manage-data-link-conf' */ '@/views/manage/manage-data-link/manage-data-link-conf');
const MaskingEdit = () =>
  import(/* webpackChunkName: 'field-masking-separate' */ '@/views/manage/field-masking-separate');
const V2MaskingEdit = () =>
  import(
    /* webpackChunkName: 'v2-field-masking-separate' */ '@/views/manage-v2/log-collection/components/masking-operation'
  );
const MaskingList = () =>
  import(/* webpackChunkName: 'manage-data-link-conf' */ '@/views/manage/log-clean/clean-masking/list');
const ClientLogView = { name: 'ClientLogView', template: '<router-view></router-view>' };

const v2CleanTempCreate = () =>
  import(/* webpackChunkName: 'v2-sdk-track' */ '@/views/manage-v2/log-clean/create-temp-clean');

const v2CleanCreate = () => import(/* webpackChunkName: 'v2-sdk-track' */ '@/views/manage-v2/log-clean/create-clean');
const GrokManage = () => import(/* webpackChunkName: 'grok-manage' */ '@/views/manage-v2/grok-manage/index.tsx');

/**
 * log_manage_v2 特性开关判定 mixin
 * - 'on'    → 全量启用新版（isV2Enabled = true）
 * - 'off'   → 全量使用旧版（isV2Enabled = false）
 * - 'debug' → 白名单灰度，匹配 bkBizId 或 spaceUid 则启用新版
 * - 其他/未配置 → 使用旧版（isV2Enabled = false）
 * 使用 computed 保证 bkBizId / spaceUid 变化时自动响应
 */
const logManageV2Mixin = {
  computed: {
    isV2Enabled() {
      const bizId = this.$store.state.bkBizId;
      const spaceUid = this.$store.state.spaceUid;
      return isFeatureToggleOn('log_manage_v2', [String(bizId), String(spaceUid)]);
    },
  },
};

/**
 * 根据 log_manage_v2 特性开关动态选择渲染组件
 * 使用 logManageV2Mixin 统一判定逻辑
 */
const createVersionedComponent = (newComponent, oldComponent) => ({
  mixins: [logManageV2Mixin],
  render(h) {
    const enabled = Boolean(this.isV2Enabled);
    markBranch('manage.createVersionedComponent', {
      routeName: this.$route?.name,
      isV2Enabled: enabled,
    });
    if (this.$route?.name === 'collection-item-list') {
      markStageReady('01-feature-toggle', { isV2Enabled: enabled });
    }
    return h(enabled ? newComponent : oldComponent);
  },
});

/**
 * Manage 布局容器包装组件
 * 根据 log_manage_v2 特性开关动态设置 showSubNav：
 * - 旧版（isV2Enabled = false）→ showSubNav = true（显示二级导航）
 * - 新版（isV2Enabled = true）→ showSubNav = false（隐藏二级导航）
 */
const ManageWrapper = {
  mixins: [logManageV2Mixin],
  render(h) {
    const view = this.$route.query.hl === '1' ? HeadlessManage : Manage;
    return h(view, { props: { showSubNav: !this.isV2Enabled } });
  },
};

// 管理模块路由配置生成函数
const getManageRoutes = () => [
  {
    path: '/manage',
    name: 'manage',
    component: ManageWrapper,
    // 根据当前环境（外部版/内部版）自动重定向到管理页默认子页面
    redirect: to => {
      // 外部版:跳转到“日志提取任务”
      if (window.IS_EXTERNAL && JSON.parse(window.IS_EXTERNAL)) {
        return {
          path: '/manage/log-extract-task',
          query: {
            spaceUid: to.query.spaceUid,
            bizId: to.query.bizId,
          },
        };
      }
      // 内部版:跳转到“采集项列表”
      return {
        path: '/manage/log-collection/collection-item',
        query: {
          spaceUid: to.query.spaceUid,
          bizId: to.query.bizId,
        },
      };
    },
    children: [
      // 日志接入-日志采集
      {
        path: 'log-collection',
        name: 'log-collection',
        component: LogCollectionView,
        redirect: '/manage/log-collection/collection-item',
        children: [
          // 采集项
          {
            path: 'collection-item',
            name: 'collection-item',
            component: CollectionItemView,
            redirect: '/manage/log-collection/collection-item/list',
            children: [
              // 采集项列表（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'list',
                name: 'collection-item-list',
                meta: {
                  title: '日志采集',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(CollectionItem, OldCollectionItem),
              },
              // 查看采集项
              {
                path: 'manage/:collectorId',
                name: 'manage-collection',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: ManageCollection,
              },
              // 新建采集项（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'add',
                name: 'collectAdd',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 编辑采集项（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'edit/:collectorId',
                name: 'collectEdit',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 字段清洗（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'field/:collectorId',
                name: 'collectField',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 存储配置（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'storage/:collectorId',
                name: 'collectStorage',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 脱敏配置（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'masking/:collectorId',
                name: 'collectMasking',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 启用采集项（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'start/:collectorId',
                name: 'collectStart',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
              // 停用采集项（根据特性开关动态渲染新版/旧版组件）
              {
                path: 'stop/:collectorId',
                name: 'collectStop',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'collection-item',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(AccessSteps, oldAccessSteps),
              },
            ],
          },
          // 索引集
          {
            path: 'log-index-set',
            name: 'log-index-set',
            component: IndexSetView,
            redirect: '/manage/log-collection/log-index-set/list',
            children: [
              // 索引集列表
              {
                path: 'list',
                name: 'log-index-set-list',
                meta: {
                  title: '日志采集',
                  navId: 'log-collection',
                },
                component: IndexList,
              },
              // 索引集详情
              {
                path: 'manage/:indexSetId',
                name: 'log-index-set-manage',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'log-index-set-list',
                  navId: 'log-collection',
                },
                component: ManageIndex,
              },
              // 新建索引集
              {
                path: 'create',
                name: 'log-index-set-create',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'log-index-set-list',
                  navId: 'log-collection',
                },
                component: CreateIndex,
              },
              // 编辑索引集
              {
                path: 'edit/:indexSetId',
                name: 'log-index-set-edit',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'log-index-set-list',
                  navId: 'log-collection',
                },
                component: CreateIndex,
              },
              // 脱敏编辑
              {
                path: 'masking/:indexSetId',
                name: 'log-index-set-masking',
                meta: {
                  title: '日志采集',
                  needBack: true,
                  backName: 'log-index-set-list',
                  navId: 'log-collection',
                },
                component: createVersionedComponent(V2MaskingEdit, MaskingEdit),
              },
            ],
          },
        ],
      },
      {
        path: 'tgpa-task',
        name: 'tgpa-task',
        component: ClientLogView,
        redirect: '/manage/tgpa-task/list',
        children: [
          // 客户端日志列表
          {
            path: 'list',
            name: 'tgpa-task-list',
            meta: {
              title: '客户端日志',
              navId: 'tgpa-task',
            },
            component: ClientLog,
          },
          // 清洗配置
          {
            path: 'clean-config',
            name: 'clean-config',
            meta: {
              title: '清洗配置',
              needBack: true,
              backName: 'tgpa-task-list',
              navId: 'tgpa-task',
            },
            component: cleanCreate,
          },
        ],
      },
      // 日志接入-计算平台
      {
        path: 'bk-data-collection',
        name: 'bk-data-collection',
        component: IndexSetView,
        redirect: '/manage/bk-data-collection/list',
        children: [
          // 计算平台列表
          {
            path: 'list',
            name: 'bkdata-index-set-list',
            meta: {
              title: '计算平台',
              navId: 'bk-data-collection',
            },
            component: IndexList,
          },
          // 采集详情
          {
            path: 'manage/:indexSetId',
            name: 'bkdata-index-set-manage',
            meta: {
              title: '计算平台',
              needBack: true,
              backName: 'bkdata-index-set-list',
              navId: 'bk-data-collection',
            },
            component: ManageIndex,
          },
          // 新建索引集
          {
            path: 'create',
            name: 'bkdata-index-set-create',
            meta: {
              title: '计算平台',
              needBack: true,
              backName: 'bkdata-index-set-list',
              navId: 'bk-data-collection',
            },
            component: CreateIndex,
          },
          // 编辑索引集
          {
            path: 'edit/:indexSetId',
            name: 'bkdata-index-set-edit',
            meta: {
              title: '计算平台',
              needBack: true,
              backName: 'bkdata-index-set-list',
              navId: 'bk-data-collection',
            },
            component: CreateIndex,
          },
          // 脱敏编辑
          {
            path: 'masking/:indexSetId',
            name: 'bkdata-index-set-masking',
            meta: {
              title: '计算平台',
              needBack: true,
              backName: 'bkdata-index-set-list',
              navId: 'bk-data-collection',
            },
            component: createVersionedComponent(V2MaskingEdit, MaskingEdit),
          },
        ],
      },
      // 日志接入-第三方ES
      {
        path: 'es-collection',
        name: 'es-collection',
        component: IndexSetView,
        redirect: '/manage/es-collection/list',
        children: [
          // 第三方ES列表
          {
            path: 'list',
            name: 'es-index-set-list',
            meta: {
              title: '第三方ES',
              navId: 'es-collection',
            },
            component: IndexList,
          },
          // 采集详情
          {
            path: 'manage/:indexSetId',
            name: 'es-index-set-manage',
            meta: {
              title: '第三方ES',
              needBack: true,
              backName: 'es-index-set-list',
              navId: 'es-collection',
            },
            component: ManageIndex,
          },
          // 新建索引集
          {
            path: 'create',
            name: 'es-index-set-create',
            meta: {
              title: '第三方ES',
              needBack: true,
              backName: 'es-index-set-list',
              navId: 'es-collection',
            },
            component: CreateIndex,
          },
          // 编辑索引集
          {
            path: 'edit/:indexSetId',
            name: 'es-index-set-edit',
            meta: {
              title: '第三方ES',
              needBack: true,
              backName: 'es-index-set-list',
              navId: 'es-collection',
            },
            component: CreateIndex,
          },
          // 脱敏编辑
          {
            path: 'masking/:indexSetId',
            name: 'es-index-set-masking',
            meta: {
              title: '第三方ES',
              needBack: true,
              backName: 'es-index-set-list',
              navId: 'es-collection',
            },
            component: createVersionedComponent(V2MaskingEdit, MaskingEdit),
          },
        ],
      },
      // 日志接入-自定义上报
      {
        path: 'custom-report',
        name: 'custom-report',
        component: CustomReportView,
        redirect: '/manage/custom-report/list',
        children: [
          // 自定义上报列表
          {
            path: 'list',
            name: 'custom-report-list',
            meta: {
              title: '自定义上报',
              navId: 'custom-report',
            },
            component: CustomReportList,
          },
          // 新建自定义上报
          {
            path: 'create',
            name: 'custom-report-create',
            meta: {
              title: '自定义上报',
              needBack: true,
              backName: 'custom-report-list',
              navId: 'custom-report',
            },
            component: CustomReportCreate,
          },
          // 编辑自定义上报
          {
            path: 'edit/:collectorId',
            name: 'custom-report-edit',
            meta: {
              title: '自定义上报',
              needBack: true,
              backName: 'custom-report-list',
              navId: 'custom-report',
            },
            component: CustomReportCreate,
          },
          // 自定义上报采集详情
          {
            path: 'detail/:collectorId',
            name: 'custom-report-detail',
            meta: {
              title: '自定义上报',
              needBack: true,
              backName: 'custom-report-list',
              navId: 'custom-report',
            },
            component: CustomReportDetail,
          },
          // 自定义上报脱敏编辑
          {
            path: 'masking/:indexSetId',
            name: 'custom-report-masking',
            meta: {
              title: '自定义上报',
              needBack: true,
              backName: 'custom-report-list',
              navId: 'custom-report',
            },
            component: createVersionedComponent(V2MaskingEdit, MaskingEdit),
          },
        ],
      },
      // 日志清洗-清洗列表
      {
        path: 'clean-list',
        name: 'clean-list',
        component: LogCleanView,
        redirect: '/manage/clean-list/list',
        children: [
          // 清洗列表
          {
            path: 'list',
            name: 'log-clean-list',
            meta: {
              title: '日志清洗',
              navId: 'clean-list',
            },
            component: cleanList,
          },
          // 新增清洗（根据特性开关动态渲染新版/旧版组件）
          {
            path: 'create',
            name: 'clean-create',
            meta: {
              title: '日志清洗',
              needBack: true,
              backName: 'log-clean-list',
              navId: 'clean-list',
            },
            component: createVersionedComponent(v2CleanCreate, cleanCreate),
          },
          // 编辑清洗（根据特性开关动态渲染新版/旧版组件）
          {
            path: 'edit/:collectorId',
            name: 'clean-edit',
            meta: {
              title: '日志清洗',
              needBack: true,
              backName: 'log-clean-list',
              navId: 'clean-list',
            },
            component: createVersionedComponent(v2CleanCreate, cleanCreate),
          },
        ],
      },
      // 日志清洗-清洗模板
      {
        path: 'clean-templates',
        name: 'clean-templates',
        component: LogCleanTempView,
        redirect: '/manage/clean-templates/list',
        children: [
          // 模板列表
          {
            path: 'list',
            name: 'log-clean-templates',
            meta: {
              title: '日志清洗',
              navId: 'clean-templates',
            },
            component: cleanTemplate,
          },
          // 新建模板（根据特性开关动态渲染新版/旧版组件）
          {
            path: 'create',
            name: 'clean-template-create',
            meta: {
              title: '日志清洗',
              needBack: true,
              backName: 'log-clean-templates',
              navId: 'clean-templates',
            },
            component: createVersionedComponent(v2CleanTempCreate, cleanTempCreate),
          },
          // 编辑模板（根据特性开关动态渲染新版/旧版组件）
          {
            path: 'edit/:templateId',
            name: 'clean-template-edit',
            meta: {
              title: '日志清洗',
              needBack: true,
              backName: 'log-clean-templates',
              navId: 'clean-templates',
            },
            component: createVersionedComponent(v2CleanTempCreate, cleanTempCreate),
          },
        ],
      },
      // 日志清洗-日志脱敏
      {
        path: 'log-desensitize',
        name: 'log-desensitize',
        component: LogDesensitizeView,
        redirect: '/manage/log-desensitize/list',
        children: [
          // 脱敏列表
          {
            path: 'list',
            name: 'log-desensitize-list',
            component: MaskingList,
            meta: {
              title: '日志清洗',
              navId: 'log-desensitize',
            },
          },
        ],
      },
      // Grok管理
      {
        path: 'grok-manage',
        name: 'grok-manage',
        component: GrokManage,
        meta: {
          title: 'Grok管理',
          navId: 'grok-manage',
        },
      },
      // 日志归档-归档仓库
      {
        path: 'archive-repository',
        name: 'archive-repository',
        component: ArchiveRepository,
        meta: {
          title: '日志归档',
          navId: 'archive-repository',
        },
      },
      // 日志归档-归档列表
      {
        path: 'archive-list',
        name: 'archive-list',
        component: ArchiveList,
        meta: {
          title: '日志归档',
          navId: 'archive-list',
        },
      },
      // 日志归档-归档回溯
      {
        path: 'archive-restore',
        name: 'archive-restore',
        component: ArchiveRestore,
        meta: {
          title: '日志归档',
          navId: 'archive-restore',
        },
      },
      // 日志提取-提取配置
      {
        path: 'manage-log-extract',
        name: 'manage-log-extract',
        component: ExtractConfig,
        meta: {
          title: '日志提取',
          navId: 'manage-log-extract',
        },
      },
      // 日志提取-提取任务
      {
        path: 'log-extract-task',
        name: 'log-extract-task',
        component: extract,
        redirect: '/manage/log-extract-task',
        meta: {
          title: '日志提取',
          navId: 'log-extract-task',
        },
        children: [
          // 提取任务列表
          {
            path: '',
            name: 'extract-home',
            component: extractHome,
            meta: {
              title: '日志提取',
              navId: 'log-extract-task',
            },
          },
          // 新建提取任务
          {
            path: 'extract-create',
            name: 'extract-create',
            component: extractCreate,
            meta: {
              title: '日志提取',
              needBack: true,
              backName: 'log-extract-task',
              navId: 'log-extract-task',
            },
          },
          // 克隆提取任务
          {
            path: 'extract-clone',
            name: 'extract-clone',
            component: extractCreate,
            meta: {
              title: '日志提取',
              needBack: true,
              backName: 'log-extract-task',
              navId: 'log-extract-task',
            },
          },
        ],
      },
      // 日志提取-链路管理
      {
        path: 'extract-link-manage',
        name: 'extract-link-manage',
        component: ExtractLinkView,
        redirect: '/manage/extract-link-manage/list',
        children: [
          // 链路管理列表
          {
            path: 'list',
            name: 'extract-link-list',
            component: ExtractLinkList,
            meta: {
              title: '日志提取',
              navId: 'extract-link-manage',
            },
          },
          // 编辑链路
          {
            path: 'edit/:linkId',
            name: 'extract-link-edit',
            meta: {
              title: '日志提取',
              needBack: true,
              backName: 'extract-link-list',
              navId: 'extract-link-manage',
            },
            component: ExtractLinkCreate,
          },
          // 新建链路
          {
            path: 'create',
            name: 'extract-link-create',
            meta: {
              title: '日志提取',
              needBack: true,
              backName: 'extract-link-list',
              navId: 'extract-link-manage',
            },
            component: ExtractLinkCreate,
          },
        ],
      },
      // ES集群-集群管理
      {
        path: 'es-cluster-manage',
        name: 'es-cluster-manage',
        component: ClusterMess,
        meta: {
          title: 'ES集群',
          navId: 'es-cluster-manage',
        },
      },
      // 订阅-订阅管理
      {
        path: 'report-manage',
        name: 'report-manage',
        component: ReportManage,
        meta: {
          title: '订阅管理',
          navId: 'report-manage',
        },
      },
      // 全链路追踪-采集接入
      {
        path: 'collection-track',
        name: 'collection-track',
        component: CollectionTrack,
        meta: {
          title: '采集接入',
          navId: 'collection-track',
        },
      },
      // 全链路追踪 - 数据平台接入
      {
        path: 'bk-data-track',
        name: 'bk-data-track',
        component: IndexSetView,
        redirect: '/manage/bk-data-track/list',
        children: [
          // 数据平台列表
          {
            path: 'list',
            name: 'bkdata-track-list',
            component: IndexList,
            meta: {
              title: '数据平台接入',
              navId: 'bk-data-track',
            },
          },
          // 采集详情
          {
            path: 'manage/:indexSetId',
            name: 'bkdata-track-manage',
            meta: {
              title: '数据平台接入',
              needBack: true,
              backName: 'bkdata-track-list',
              navId: 'bk-data-track',
            },
            component: ManageIndex,
          },
          // 新建数据平台
          {
            path: 'create',
            name: 'bkdata-track-create',
            meta: {
              title: '数据平台接入',
              needBack: true,
              backName: 'bkdata-track-list',
              navId: 'bk-data-track',
            },
            component: CreateIndex,
          },
          // 编辑数据平台
          {
            path: 'edit/:indexSetId',
            name: 'bkdata-track-edit',
            meta: {
              title: '数据平台接入',
              needBack: true,
              backName: 'bkdata-track-list',
              navId: 'bk-data-track',
            },
            component: CreateIndex,
          },
        ],
      },
      // 全链路追踪 - SDK接入
      {
        path: 'sdk-track',
        name: 'sdk-track',
        component: SdkTrack,
        meta: {
          title: 'SDK接入',
          navId: 'sdk-track',
        },
      },
      // 管理-采集链路管理
      {
        path: 'manage-data-link-conf',
        name: 'manage-data-link-conf',
        component: DataLinkConf,
        meta: {
          title: '设置',
          navId: 'manage-data-link-conf',
        },
      },
      // 兼容旧版管理端路由，访问 /manage/collect 时自动跳转到采集项列表页面
      {
        path: 'collect',
        redirect: '/manage/log-collection/collection-item',
      },
    ],
  },
];

export default getManageRoutes;
