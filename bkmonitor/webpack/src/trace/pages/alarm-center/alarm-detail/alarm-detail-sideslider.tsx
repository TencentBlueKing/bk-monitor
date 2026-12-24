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
import {
  type PropType,
  defineComponent,
  onMounted,
  onUnmounted,
  provide,
  shallowReactive,
  shallowRef,
  watch,
} from 'vue';

import { Sideslider } from 'bkui-vue';
import * as authMap from 'monitor-pc/pages/event-center/authority-map';
import { storeToRefs } from 'pinia';

import IssuesDetailSideSlider from '../alarm-issues/issues-detail/issues-detail-sideslider';
import DetailCommon from '../common-detail/common-detail';
import { provideOpenIssueDetail } from '../common-detail/composables/use-issue-detail-opener';
import { AlarmType } from '../typings';
import ActionDetailHead from './components/action-detail-head';
import ActionDetail from './components/action-detail/action-detail';
import DiagnosticAnalysis from './components/diagnostic-analysis/diagnostic-analysis';
import { useAiWhaleSidebar } from './components/diagnostic-analysis/use-ai-whale-sidebar';
import EventDetailHead from './components/event-detail-head';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';
import { getAuthorityMap, useAuthorityStore } from '@/store/modules/authority';

import type { AlarmCenterPanelTabType } from '@/pages/alarm-center/utils/constant';
import type { IAuthority } from '@/typings/authority';

import './alarm-detail-sideslider.scss';

export default defineComponent({
  name: 'AlarmCenterDetail',
  props: {
    alarmBizId: {
      type: Number,
      default: +window.bk_biz_id,
    },
    alarmId: {
      type: String,
      required: true,
    },
    alarmType: {
      type: String as PropType<AlarmType>,
      default: AlarmType.ALERT,
    },
    defaultTab: {
      type: String as PropType<'' | AlarmCenterPanelTabType>,
      default: '',
    },
    show: {
      type: Boolean,
      required: true,
    },
    /** 是否展示上一步和下一步按钮 */
    showStepBtn: {
      type: Boolean,
      default: true,
    },
  },
  emits: ['update:show', 'previous', 'next'],
  setup(props, { emit }) {
    const isFullscreen = shallowRef(false);
    const alarmCenterDetailStore = useAlarmCenterDetailStore();
    const { alarmId, actionId, alarmType, bizId } = storeToRefs(alarmCenterDetailStore);
    /** 告警详情中打开的 Issue 详情侧滑 */
    const followUpIssueDetailShow = shallowRef(false);
    /** 是否已挂载跟进 Issue 详情侧滑（首次打开后保持挂载，关闭只切换 show） */
    const followUpIssueDetailMounted = shallowRef(false);
    /** 告警详情中查看详情的 Issue ID */
    const followUpIssueDetailId = shallowRef('');
    /** 告警详情中查看详情的 Issue 所属业务 ID */
    const followUpIssueDetailBizId = shallowRef<number>(undefined);
    const authorityStore = useAuthorityStore();
    const authority = shallowReactive<IAuthority>({
      map: authMap,
      auth: {},
      showDetail: authorityStore.getAuthorityDetail,
    });

    // 侧滑展开且为告警详情时，小鲸才能内嵌为侧边栏
    const aiWhaleSidebar = useAiWhaleSidebar(() => props.show && alarmType.value === AlarmType.ALERT);

    provide('authority', authority);

    /** 打开/切换当前告警详情内的 Issue 详情侧滑 */
    provideOpenIssueDetail((issueId, issueBizId) => {
      const parsedBizId = Number(issueBizId);
      followUpIssueDetailBizId.value =
        issueBizId === undefined || issueBizId === null || issueBizId === '' || Number.isNaN(parsedBizId)
          ? Number(props.alarmBizId)
          : parsedBizId;
      followUpIssueDetailId.value = String(issueId);
      followUpIssueDetailMounted.value = true;
      followUpIssueDetailShow.value = true;
    });

    watch(
      () => [props.show, props.alarmId, props.alarmBizId, props.alarmType],
      () => {
        if (!props.show) {
          followUpIssueDetailShow.value = false;
          if (alarmId.value === props.alarmId || actionId.value === props.alarmId) alarmCenterDetailStore.reset();
          return;
        }
        bizId.value = props.alarmBizId;
        alarmType.value = props.alarmType;
        if (props.alarmType === AlarmType.ALERT) alarmId.value = props.alarmId;
        else actionId.value = props.alarmId;
      },
      { immediate: true }
    );
    onUnmounted(() => {
      followUpIssueDetailShow.value = false;
      if (alarmId.value === props.alarmId || actionId.value === props.alarmId) alarmCenterDetailStore.reset();
    });

    const init = async () => {
      authority.auth = await getAuthorityMap(authMap);
    };

    onMounted(() => {
      init();
    });

    const handleShowChange = (isShow: boolean) => {
      emit('update:show', isShow);
    };

    const handleFollowUpIssueDetailShowChange = (isShow: boolean) => {
      followUpIssueDetailShow.value = isShow;
    };

    const handlePreviousDetail = () => {
      emit('previous');
    };

    const handleNextDetail = () => {
      emit('next');
    };

    const handleBlank = () => {
      const hash = `#/trace/alarm-center/detail/${props.alarmId}`;
      const url = `${location.origin}${location.pathname}?bizId=${props.alarmBizId}${hash}`;
      window.open(url, '_blank');
    };

    // 处理全屏切换事件
    const handleFullscreenChange = (value: boolean) => {
      isFullscreen.value = value;
    };

    const renderHeader = () => {
      switch (alarmType.value) {
        case AlarmType.ALERT:
          return (
            <EventDetailHead
              isFullscreen={isFullscreen.value}
              showAiDiagnosis={aiWhaleSidebar.entryEnabled.value}
              showStepBtn={props.showStepBtn}
              onAiAnalysisShowChange={aiWhaleSidebar.diagnose}
              onBlank={handleBlank}
              onNext={handleNextDetail}
              onPrevious={handlePreviousDetail}
              onToggleFullscreen={handleFullscreenChange}
            />
          );
        case AlarmType.ACTION:
          return (
            <ActionDetailHead
              isFullscreen={isFullscreen.value}
              onToggleFullscreen={handleFullscreenChange}
            />
          );
      }
    };

    const renderContent = () => {
      switch (alarmType.value) {
        case AlarmType.ALERT:
          return (
            <div class='alarm-center-detail-wrapper'>
              <DetailCommon defaultTab={props.defaultTab} />
              {aiWhaleSidebar.docked.value && <DiagnosticAnalysis onClose={aiWhaleSidebar.closeSidebar} />}
            </div>
          );
        case AlarmType.ACTION:
          return <ActionDetail />;
      }
    };

    return {
      isFullscreen,
      followUpIssueDetailShow,
      followUpIssueDetailMounted,
      followUpIssueDetailId,
      followUpIssueDetailBizId,
      handlePreviousDetail,
      handleNextDetail,
      handleShowChange,
      handleFollowUpIssueDetailShowChange,
      renderHeader,
      renderContent,
    };
  },
  render() {
    return [
      <Sideslider
        key='alarm-center-detail-sideslider'
        width={this.isFullscreen ? '100%' : '80%'}
        extCls='alarm-detail-sideslider'
        v-slots={{
          header: this.renderHeader,
          default: this.renderContent,
        }}
        isShow={this.show}
        render-directive='if'
        onUpdate:isShow={this.handleShowChange}
      />,
      this.followUpIssueDetailMounted ? (
        <IssuesDetailSideSlider
          key='follow-up-issue-detail'
          issueBizId={this.followUpIssueDetailBizId}
          issueId={this.followUpIssueDetailId}
          show={this.followUpIssueDetailShow}
          showStepBtn={false}
          onUpdate:show={this.handleFollowUpIssueDetailShowChange}
        />
      ) : undefined,
    ];
  },
});
