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
import {
  checkAllowedByActionIds,
  checkAllowedByApmApplication,
  getAuthorityApplyInfo,
  getAuthorityDetail,
  getAuthorityMeta,
} from 'monitor-api/modules/iam';
import { bkMessage } from 'monitor-api/utils';
import { isPostiveInt, transformDataKey } from 'monitor-common/utils/utils';
import { Action, getModule, Module, Mutation, VuexModule } from 'vuex-module-decorators';

import { MANAGE_AUTH, VIEW_AUTH } from '../../pages/home/authority-map';
import store from '@store/store';

import type { ISpaceItem } from '../../typings';

interface IAppAuthorityParams {
  actionId: string | string[];
  applicationId: number | string;
}

interface IResourceNode {
  id: string;
  name: string;
  type: string;
}

interface IApplyAction {
  relatedResourceTypes: { instances: IResourceNode[][] }[];
}

const APP_RESOURCE = 'apm_application';
// 整个 APM 共用一个弹窗，只有最后一次申请可以更新实例和跳转链接。
let detailRequestId = 0;

@Module({ name: 'authority', dynamic: true, namespaced: true, store })
class Authority extends VuexModule {
  public authApplyUrl = '';
  public authDetail: any = {};
  public authorityMeta: any = [];
  public dialogLoading = false;
  public showAuthortyDialog = false;
  public get applyUrl() {
    return this.authApplyUrl;
  }
  public get authorityDetail() {
    return this.authDetail;
  }
  public get loading() {
    return this.dialogLoading;
  }
  public get showDialog() {
    return this.showAuthortyDialog;
  }
  @Action // 通过actionIds获取对应权限是否放行
  public async checkAllowedByActionIds(params: any) {
    const data = await checkAllowedByActionIds({
      ...params,
      bk_biz_id: store.getters.bizId || window.cc_biz_id,
    }).catch(() => []);
    return transformDataKey(data);
  }
  @Action // 通过actionIds、实例id获取对应权限是否放行
  public async checkAllowedByApmApplication(params: any) {
    const data = await checkAllowedByApmApplication({
      ...params,
      bk_biz_id: store.getters.bizId || window.cc_biz_id,
    }).catch(() => []);
    return transformDataKey(data);
  }
  @Action
  public async getAppAuthorityDetail({ actionId, applicationId }: IAppAuthorityParams) {
    const actionIds = Array.isArray(actionId) ? actionId : [actionId];
    // 通用表格也通过页面注入的方法申请空间权限。
    if (!actionIds.some(id => id === VIEW_AUTH || id === MANAGE_AUTH)) {
      return this.getAuthorityDetail(actionId);
    }

    const requestId = ++detailRequestId;
    const bizId = store.getters.bizId || window.cc_biz_id;
    const id = String(applicationId);
    // 公共弹窗加载期间仍可点击“去申请”，等实例和链接都就绪后再展示。
    this.setShowAuthortyDialog(false);
    this.setApplyUrl('');
    this.setAuthorityDetail({});
    this.setDialogLoading(true);
    const res = isPostiveInt(id)
      ? await getAuthorityApplyInfo(
          { action_ids: actionIds, resources: [{ type: APP_RESOURCE, id }] },
          { needMessage: false, reject403: true }
        ).catch(() => null)
      : null;
    if (requestId !== detailRequestId) return;
    this.setDialogLoading(false);
    const data = transformDataKey(res);
    if (!data?.applyUrl || !prepareAppInstances(data.authorityList?.actions, id, bizId)) {
      bkMessage({ theme: 'error', message: window.i18n.t('数据获取异常') });
      return;
    }
    this.setAuthorityDetail(data.authorityList);
    this.setApplyUrl(data.applyUrl);
    this.setShowAuthortyDialog(true);
  }
  @Action // 通过actionId获取对应权限及依赖的权限的详情，及申请权限的跳转Url
  public async getAuthorityDetail(actionId: string | string[]) {
    const requestId = ++detailRequestId;
    this.setDialogLoading(true);
    this.setShowAuthortyDialog(true);
    const res = await this.handleGetAuthDetail(actionId);
    if (requestId !== detailRequestId) return;
    const data = transformDataKey(res);
    this.setApplyUrl(data.applyUrl);
    this.setAuthorityDetail(data.authorityList);
    this.setDialogLoading(false);
  }
  @Action // 获取系统所有权限对应表
  public async getAuthorityMeta() {
    const data = await getAuthorityMeta().catch(() => []);
    this.setAuthorityMeta(transformDataKey(data));
  }
  @Action
  public async handleGetAuthDetail(actionId: string | string[]) {
    const res = await getAuthorityDetail({
      action_ids: Array.isArray(actionId) ? actionId : [actionId],
    }).catch(() => ({ applyUrl: '', authorityList: {} }));
    return res;
  }
  @Mutation
  public setApplyUrl(data: string) {
    this.authApplyUrl = data;
  }
  @Mutation
  public setAuthorityDetail(data: any) {
    this.authDetail = data;
  }
  @Mutation
  public setAuthorityMeta(data: any) {
    this.authorityMeta = data;
  }
  @Mutation
  public setDialogLoading(data: boolean) {
    this.dialogLoading = data;
  }
  @Mutation
  public setShowAuthortyDialog(data: boolean) {
    this.showAuthortyDialog = data;
  }
  @Action
  public showAuthorityDetail(res: any) {
    if (!Array.isArray(res) && !res?.data && !res?.permission) return;
    detailRequestId++;
    this.setDialogLoading(true);
    this.setShowAuthortyDialog(true);
    const data = transformDataKey(res);
    this.setApplyUrl(data.data?.applyUrl ?? '');
    this.setAuthorityDetail(data.permission ?? {});
    this.setDialogLoading(false);
  }
}

/** 校验每个动作的申请目标，只补弹窗展示信息，IAM 链接由服务端生成。 */
function prepareAppInstances(actions: IApplyAction[], applicationId: string, bizId: number) {
  if (!actions?.length || !bizId) return false;
  const spaceId = String(bizId);
  const space = store.getters.bizList?.find((item: ISpaceItem) => String(item.bk_biz_id ?? item.id) === spaceId);
  const spaceName = space?.text || space?.space_name || spaceId;
  for (const action of actions) {
    const paths = action.relatedResourceTypes?.flatMap(resource => resource.instances);
    if (!paths?.length) return false;
    for (const path of paths) {
      const app = path?.at(-1);
      if (app?.type !== APP_RESOURCE || String(app.id) !== applicationId) return false;
      // V4 只返回应用节点，V3 的空间名称可能是 SDK 默认的 space,<id>。
      const parent = path.find(node => node.type === 'space');
      if (!parent) {
        path.unshift({ type: 'space', id: spaceId, name: spaceName });
      } else if (String(parent.id) !== spaceId) {
        return false;
      } else if (!parent.name || parent.name === `space,${spaceId}`) {
        parent.name = spaceName;
      }
    }
  }
  return true;
}

export default getModule(Authority);
