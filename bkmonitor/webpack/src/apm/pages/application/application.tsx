/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { Component, InjectReactive, Prop, Provide, ProvideReactive, Ref } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { listApplicationInfo, simpleServiceList } from 'monitor-api/modules/apm_meta';
import { globalUrlFeatureMap } from 'monitor-common/utils/global-feature-map';
import { onExternalParams } from 'monitor-common/utils/iframe-bridge';
import { random } from 'monitor-common/utils/utils';
import { handleTransformToTimestamp } from 'monitor-pc/components/time-range/utils';
import { destroyTimezone } from 'monitor-pc/i18n/dayjs';
import CommonAlert from 'monitor-pc/pages/monitor-k8s/components/common-alert';
import CommonPage, { type SceneType } from 'monitor-pc/pages/monitor-k8s/components/common-page-new';
import { isNavigationFailure } from 'vue-router';

import ApmCommonNavBar, {
  type INavItem,
  type ISelectItem,
} from '../../components/apm-common-nav-bar/apm-common-nav-bar';
import ListMenu, { type IMenuItem } from '../../components/list-menu/list-menu';
import applicationStore from '../../store/modules/application';
import authorityStore from '../../store/modules/authority';
import AppAddForm from '../home/app-add-form';
import ServiceAddSide from '../service/service-add-side';
import * as authorityMap from './../home/authority-map';

import type { TimeRangeType } from 'monitor-pc/components/time-range/time-range';
import type { IViewOptions } from 'monitor-ui/chart-plugins/typings';
import type { TranslateResult } from 'vue-i18n';

import './application.scss';

Component.registerHooks(['beforeRouteEnter', 'beforeRouteLeave']);
@Component
export default class Application extends tsc<undefined> {
  @Prop({ type: String, default: '' }) id: string;

  @Ref() commonPageRef: CommonPage;
  // 是否是只读模式
  @InjectReactive('readonly') readonly readonly: boolean;
  @ProvideReactive('authority') authority: { [propsName: string]: boolean } = {};
  @Provide('authorityMap') authorityMap = authorityMap;
  // 显示申请权限的详情
  @Provide('handleShowAuthorityDetail')
  handleShowAuthorityDetail(actionId?: string | string[]) {
    authorityStore.getAppAuthorityDetail({
      actionId: actionId || this.$route.meta.authority?.map?.MANAGE_AUTH || authorityMap.MANAGE_AUTH,
      applicationId: this.appInfo?.application_id,
    });
  }
  sceneType: SceneType = 'overview';

  backToOverviewKey = random(8);

  viewOptions: IViewOptions = {};
  // 导航条设置
  routeList: INavItem[] = [];
  /** common-page组件key */
  pageKey = 0;
  // 是否展示引导页
  showGuidePages = false;

  /** 视图无数据 */
  viewHasNoData = true;
  appInfo: Record<string, any> = null;

  /** 应用名 */
  appName = '';
  /** 应用列表 */
  appList = [];
  serviceListRequestId = 0;
  appInfoRequestId = 0;
  /** 选中的插件id */
  pluginId = '';
  /** 新建应用弹窗 */
  showAddDialog = false;
  /** 前置条件 */
  isReady = false;
  /** 当前tab */
  tabId = '';
  tabName: string | TranslateResult = '';
  /** 定位详情文案 */
  subName = '';
  // menu list
  menuList: IMenuItem[] = [
    {
      id: 'basicConfiguration',
      name: window.i18n.tc('基础配置'),
    },
    // {
    //   id: 'customService',
    //   name: window.i18n.tc('自定义服务'),
    // },
    {
      id: 'storageState',
      name: window.i18n.tc('存储状态'),
    },
    {
      id: 'dataStatus',
      name: window.i18n.tc('数据状态'),
    },
  ];
  dashboardId = '';
  isShowServiceAdd = false;
  /** 取消订阅父页面参数联动 */
  unsubscribeExternalParams: () => void = null;
  get pluginsList() {
    return applicationStore.pluginsListGetter || [];
  }
  /** 页面权限校验实例资源 */
  get authorityResource() {
    return { application_name: this.$route.query?.['filter-app_name'] || '' };
  }
  get positionText() {
    const value =
      this.sceneType === 'overview'
        ? this.tabName === window.i18n.tc('服务')
          ? window.i18n.tc('列表')
          : this.tabId === 'topo'
            ? window.i18n.tc('拓扑')
            : window.i18n.tc('概览')
        : this.subName;
    return `${this.tabName}：${value}`;
  }

  beforeRouteEnter(to, _from, next) {
    const { query } = to;
    const appName = query['filter-app_name'] as string;

    next(async (vm: Application) => {
      vm.routeList = [
        {
          id: 'home',
          name: 'APM',
          query: {
            app_name: appName,
          },
        },
        {
          id: 'application',
          name: `${window.i18n.tc('应用')}：${appName}`,
          subName: '',
          notLink: true,
          selectOption: {
            value: appName,
            selectList: [],
            loading: false,
          },
        },
        {
          id: 'service',
          name: window.i18n.tc('选择服务'),
          class: 'placeholder',
          selectOption: {
            value: '',
            selectList: [],
            loading: false,
          },
        },
      ];
      vm.viewOptions = {
        filters: {
          app_name: appName,
        },
      };
      const { query } = to;
      vm.appName = query['filter-app_name'] as string;
      vm.dashboardId = query.dashboardId || 'overview';
      applicationStore.getPluginList();
      vm.handleGetAppInfo();
      vm.getApplicationList();
      vm.getServiceList();
    });
  }
  beforeRouteLeave(_to, _fromm, next) {
    this.serviceListRequestId += 1;
    this.appInfoRequestId += 1;
    destroyTimezone();
    next();
  }
  mounted() {
    this.unsubscribeExternalParams = onExternalParams(this.handleExternalParams);
  }
  beforeDestroy() {
    this.serviceListRequestId += 1;
    this.appInfoRequestId += 1;
    this.unsubscribeExternalParams?.();
  }
  /** 父页面下发参数联动：应用变更刷新当前页，携带服务参数时跳转服务页，与当前一致则不重复刷新 */
  handleExternalParams(params: Record<string, string>) {
    const appName = params['filter-app_name'];
    const serviceName = params['filter-service_name'];
    const appChanged = !!appName && appName !== this.appName;
    if (serviceName) {
      this.handleNavSelect(
        {
          id: serviceName,
          name: serviceName,
          app_name: appName || this.appName,
          service_name: serviceName,
        },
        'service'
      );
      return;
    }
    if (appChanged) {
      this.applyAppName(appName);
    }
  }
  /** 切换当前应用并刷新视图，导航栏选择与父页面联动共用 */
  async applyAppName(appName: string) {
    if (appName === this.appName) return;
    const targetQuery = {
      ...this.$route.query,
      'filter-app_name': appName,
    };
    const targetRoute = this.$router.resolve({ name: this.$route.name, query: targetQuery });
    /** 防止父页面重复下发相同参数导致重复跳转报错 */
    try {
      if (targetRoute.resolved.fullPath !== this.$route.fullPath) {
        await this.$router.replace({ name: this.$route.name, query: targetQuery });
      }
    } catch (error) {
      if (!isNavigationFailure(error)) throw error;
      return;
    }
    if (this.$route.name !== 'application' || this.$route.query['filter-app_name'] !== appName) return;
    this.appName = appName;
    this.appInfo = null;
    this.authority = {};
    this.isReady = false;
    this.getServiceList();
    this.viewOptions = {
      filters: {
        app_name: appName,
      },
    };
    const [homeNav, appNav] = this.routeList;
    if (homeNav && appNav) {
      homeNav.query = { app_name: appName };
      appNav.name = `${this.$tc('应用')}：${appName}`;
      appNav.selectOption.value = appName;
    }
    this.pageKey += 1;
    this.handleGetAppInfo();
  }
  /** 切换时间范围重新请求以获取无数据状态 */
  handelTimeRangeChange() {
    this.handleGetAppInfo();
  }
  /** 获取应用列表 */
  async getApplicationList() {
    const listData = await listApplicationInfo().catch(() => []);
    this.appList = listData.map(item => ({
      id: item.app_name,
      name: `${item.app_name}(${item.app_alias})`,
      ...item,
    }));
    this.routeList[1].selectOption.selectList = this.appList;
  }
  /** 获取服务列表 */
  async getServiceList() {
    if (!this.appName) return;
    const appName = this.appName;
    const requestId = ++this.serviceListRequestId;
    this.routeList[2].selectOption.loading = true;
    const serviceList = await simpleServiceList({ app_name: appName }).catch(() => []);
    if (requestId !== this.serviceListRequestId || appName !== this.$route.query['filter-app_name']) return;
    this.routeList[2].selectOption.loading = false;
    this.routeList[2].selectOption.selectList = serviceList.map(item => ({
      id: item.service_name,
      name: item.service_name,
      ...item,
    }));
  }
  /** 导航栏下拉选择 */
  async handleNavSelect(item: ISelectItem, navId: string) {
    if (navId === 'application') return this.applyAppName(item.id);

    const { dashboardId, to, from } = this.$route.query;
    const query = {
      'filter-app_name': item.app_name,
      'filter-service_name': item.service_name,
      'filter-category': item.category,
      'filter-kind': item.kind,
      'filter-predicate_value': item.predicate_value,
      dashboardId: dashboardId || this.dashboardId,
      to,
      from,
    };
    /** 防止父页面重复下发相同参数导致重复跳转报错 */
    const targetRoute = this.$router.resolve({ name: 'service', query });
    if (targetRoute.resolved.fullPath !== this.$route.fullPath) {
      this.$router.push({ name: 'service', query });
    }
  }

  /** 获取应用信息 */
  async handleGetAppInfo() {
    const requestId = ++this.appInfoRequestId;
    let queryTimeRange: [number, number];
    const { from, to } = this.$route.query;
    if (from && to) {
      const timeRanges = [from, to];
      const formatValue = handleTransformToTimestamp(timeRanges as TimeRangeType);
      if (formatValue) {
        queryTimeRange = formatValue;
      }
    }
    const timeRange = queryTimeRange || handleTransformToTimestamp(this.commonPageRef?.timeRange);
    const [startTime, endTime] = timeRange;
    const params = {
      app_name: this.appName,
      start_time: startTime,
      end_time: endTime,
    };
    const data = await applicationStore.getAppInfo(params);
    if (requestId !== this.appInfoRequestId || params.app_name !== this.$route.query['filter-app_name']) return;
    if (data) {
      this.appInfo = data;
      this.authority = data.permission ?? {};
      this.viewHasNoData = this.appInfo.trace_data_status === 'no_data';
      this.isReady = true;
    }
  }
  /** 跳转接入服务页面 */
  handleAddService() {
    this.isShowServiceAdd = true;
  }
  handleSceneTypeChange(type) {
    this.sceneType = type;
  }
  /** 详情返回列表操作刷新列表的数据 */
  handleRouterBack() {
    this.backToOverviewKey = random(8);
  }
  handleTitleChange(title) {
    this.subName = title;
  }
  handleSceneTabChange(id: string, name: string | TranslateResult = '') {
    this.tabId = id;
    this.dashboardId = id;
    this.tabName = ['topo', 'overview'].includes(id) ? this.$t('应用') : name;
  }
  /** 更多设置 */
  handleSettingsMenuSelect(option) {
    this.$router.push({
      name: 'application-config',
      params: {
        appName: this.appInfo.app_name,
      },
      query: {
        active: option.id,
      },
    });
  }

  handleGotoServiceApply() {
    this.isShowServiceAdd = true;
  }

  render() {
    return (
      <div class='application'>
        {
          <CommonPage
            key={this.pageKey}
            ref='commonPageRef'
            backToOverviewKey={this.backToOverviewKey}
            defaultDashboardId={this.dashboardId}
            defaultViewOptions={this.viewOptions}
            isShowSplitPanel={false}
            sceneId={'apm_application'}
            sceneType={'overview'}
            tab2SceneType
            onSceneTypeChange={this.handleSceneTypeChange}
            onTabChange={this.handleSceneTabChange}
            onTimeRangeChange={this.handelTimeRangeChange}
            onTitleChange={this.handleTitleChange}
          >
            {globalUrlFeatureMap.APM_SUBMENU && (
              <ApmCommonNavBar
                slot='nav'
                needBack={false}
                needNavList={globalUrlFeatureMap.APM_NAV_LIST}
                needShadow={true}
                positionText={this.positionText}
                routeList={this.routeList}
                needCopyLink
                onNavSelect={this.handleNavSelect}
              />
            )}
            {this.isReady && this.viewHasNoData && (
              <div slot='noData'>
                <CommonAlert class='no-data-alert'>
                  <div slot='title'>
                    {this.appInfo.service_count ? (
                      [
                        <bk-spin
                          key='1'
                          size='mini'
                          theme='warning'
                        />,
                        <span key='2'>{this.$t('数据统计中，请耐心等待')}</span>,
                      ]
                    ) : (
                      <i18n path='尚未接入服务{0}'>
                        <span
                          class='link'
                          onClick={this.handleGotoServiceApply}
                        >
                          {this.$t('去接入服务')}
                        </span>
                      </i18n>
                    )}
                  </div>
                </CommonAlert>
              </div>
            )}
            {!this.readonly && !!this.appName && globalUrlFeatureMap.APM_SUBMENU && (
              <div
                class='application-tools'
                slot='buttonGroups'
              >
                <bk-button
                  size='small'
                  theme='primary'
                  onClick={this.handleAddService}
                >
                  <span class='add-service-btn'>
                    <i class='icon-monitor icon-mc-add add-service-icon' />
                    <span>{this.$t('接入服务')}</span>
                  </span>
                </bk-button>
                <ListMenu
                  list={this.menuList}
                  onMenuSelect={this.handleSettingsMenuSelect}
                >
                  <i class='icon-monitor icon-mc-more-tool' />
                </ListMenu>
              </div>
            )}
          </CommonPage>
        }
        <AppAddForm
          v-model={this.showAddDialog}
          pluginId={this.pluginId}
        />
        {this.appInfo?.app_name && (
          <ServiceAddSide
            applicationId={this.appInfo.application_id}
            appName={this.appInfo.app_name.toString()}
            isShow={this.isShowServiceAdd}
            onSidesliderShow={v => {
              this.isShowServiceAdd = v;
            }}
          />
        )}
      </div>
    );
  }
}
