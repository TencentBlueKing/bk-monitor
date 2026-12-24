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
import { defineComponent, onMounted, onUnmounted, provide, shallowReactive, shallowRef, watch } from 'vue';

import * as authMap from 'monitor-pc/pages/event-center/authority-map';
import { storeToRefs } from 'pinia';

import IssuesDetailSideSlider from '../alarm-issues/issues-detail/issues-detail-sideslider';
import DetailCommon from '../common-detail/common-detail';
import { provideOpenIssueDetail } from '../common-detail/composables/use-issue-detail-opener';
import { AlarmType } from '../typings';
import DiagnosticAnalysis from './components/diagnostic-analysis/diagnostic-analysis';
import { useAiWhaleSidebar } from './components/diagnostic-analysis/use-ai-whale-sidebar';
import EventDetailHead from './components/event-detail-head';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';
import { getAuthorityMap, useAuthorityStore } from '@/store/modules/authority';

import type { IAuthority } from '@/typings/authority';

import './alarm-detail-page.scss';

export default defineComponent({
  name: 'AlarmCenterDetail',
  props: {
    alarmId: {
      type: String,
      required: true,
    },
  },
  setup(props) {
    const alarmCenterDetailStore = useAlarmCenterDetailStore();
    const { alarmId, alarmDetail, bizId } = storeToRefs(alarmCenterDetailStore);
    const authorityStore = useAuthorityStore();
    const authority = shallowReactive<IAuthority>({
      map: authMap,
      auth: {},
      showDetail: authorityStore.getAuthorityDetail,
    });

    const aiWhaleSidebar = useAiWhaleSidebar(true);

    provide('authority', authority);

    /** 告警详情页中打开的 Issue 详情侧滑 */
    const followUpIssueDetailShow = shallowRef(false);
    /** 是否已挂载跟进 Issue 详情侧滑（首次打开后保持挂载，关闭只切换 show） */
    const followUpIssueDetailMounted = shallowRef(false);
    /** 告警详情页中查看详情的 Issue ID */
    const followUpIssueDetailId = shallowRef('');
    /** 告警详情页中查看详情的 Issue 所属业务 ID */
    const followUpIssueDetailBizId = shallowRef<number>(undefined);

    /** 打开/切换当前告警详情页内的 Issue 详情侧滑 */
    provideOpenIssueDetail((issueId, issueBizId) => {
      const parsedBizId = Number(issueBizId);
      followUpIssueDetailBizId.value =
        issueBizId === undefined || issueBizId === null || issueBizId === '' || Number.isNaN(parsedBizId)
          ? Number(bizId.value)
          : parsedBizId;
      followUpIssueDetailId.value = String(issueId);
      followUpIssueDetailMounted.value = true;
      followUpIssueDetailShow.value = true;
    });

    const handleFollowUpIssueDetailShowChange = (isShow: boolean) => {
      followUpIssueDetailShow.value = isShow;
    };

    watch(
      () => props.alarmId,
      newVal => {
        if (newVal) {
          followUpIssueDetailShow.value = false;
          alarmCenterDetailStore.alarmType = AlarmType.ALERT;
          alarmId.value = newVal;
        }
      },
      { immediate: true }
    );

    onUnmounted(() => {
      followUpIssueDetailShow.value = false;
      if (alarmId.value === props.alarmId) alarmCenterDetailStore.reset();
    });

    const init = async () => {
      authority.auth = await getAuthorityMap(authMap);
    };

    onMounted(() => {
      init();
    });

    return {
      alarmDetail,
      aiWhaleSidebar,
      followUpIssueDetailShow,
      followUpIssueDetailMounted,
      followUpIssueDetailId,
      followUpIssueDetailBizId,
      handleFollowUpIssueDetailShowChange,
    };
  },
  render() {
    return (
      <div class='alarm-center-detail-page'>
        <EventDetailHead
          isFullscreen={true}
          showAiDiagnosis={this.aiWhaleSidebar.entryEnabled.value}
          showBlankBtn={false}
          showFullScreenBtn={false}
          showStepBtn={false}
          onAiAnalysisShowChange={this.aiWhaleSidebar.diagnose}
        />
        <div class='alarm-center-detail-page-content'>
          <DetailCommon />
          {this.aiWhaleSidebar.docked.value && <DiagnosticAnalysis onClose={this.aiWhaleSidebar.closeSidebar} />}
        </div>
        {this.followUpIssueDetailMounted ? (
          <IssuesDetailSideSlider
            issueBizId={this.followUpIssueDetailBizId}
            issueId={this.followUpIssueDetailId}
            show={this.followUpIssueDetailShow}
            showStepBtn={false}
            onUpdate:show={this.handleFollowUpIssueDetailShowChange}
          />
        ) : undefined}
      </div>
    );
  },
});
