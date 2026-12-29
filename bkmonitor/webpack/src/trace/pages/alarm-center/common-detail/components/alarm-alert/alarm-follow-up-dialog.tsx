/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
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

import { type PropType, computed, defineComponent, nextTick, watch } from 'vue';

import { Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import AlarmFollowUpForm from './alarm-follow-up/alarm-follow-up-form';
import AlarmFollowUpSummary from './alarm-follow-up/alarm-follow-up-summary';
import FollowUpConfirmCreateContent from './alarm-follow-up/components/follow-up-confirm-create-content';
import FollowUpCreateResultContent from './alarm-follow-up/components/follow-up-create-result-content';
import FollowUpDialogFooter from './alarm-follow-up/components/follow-up-dialog-footer';
import FollowUpLinkResultContent from './alarm-follow-up/components/follow-up-link-result-content';
import { useFollowUpFlow } from './alarm-follow-up/composables/use-follow-up-flow';
import { useFollowUpLinkSubmit } from './alarm-follow-up/composables/use-follow-up-link-submit';
import { useFollowUpRelatedIssues } from './alarm-follow-up/composables/use-follow-up-related-issues';
import { useFollowUpShields } from './alarm-follow-up/composables/use-follow-up-shields';
import { buildFollowUpDialogMeta, buildFollowUpFooterConfig } from './alarm-follow-up/dialog-config';
import { toFollowUpValidationHandle } from './alarm-follow-up/validation';

import type { FollowUpAlertDetail, FollowUpValidationHandleRef } from './alarm-follow-up/types';

import './alarm-follow-up-dialog.scss';

export default defineComponent({
  name: 'AlarmFollowUpDialog',
  props: {
    /** 弹窗是否显示 */
    isShow: {
      type: Boolean,
      default: false,
    },
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 告警 ID */
    alertId: {
      type: String,
      default: '',
    },
    /** 当前告警详情（用于新建 Issue 屏蔽模块展示） */
    alertDetail: {
      type: Object as PropType<FollowUpAlertDetail | null>,
      default: null,
    },
  },
  emits: {
    'update:isShow': (val: boolean) => typeof val === 'boolean',
    openIssueDetail: (issueId: string) => typeof issueId === 'string',
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const related = useFollowUpRelatedIssues(props);
    const shields = useFollowUpShields(props);
    const submit = useFollowUpLinkSubmit(props);
    const flow = useFollowUpFlow(props, {
      related,
      shields,
      submit,
      onRequestClose: () => emit('update:isShow', false),
      onOpenIssueDetail: issueId => emit('openIssueDetail', issueId),
    });

    /** 表单组件实例 */
    let formRef: FollowUpValidationHandleRef = null;
    /** 摘要态组件实例 */
    let summaryRef: FollowUpValidationHandleRef = null;

    /** 记录表单组件实例 */
    function setFormRef(el: unknown) {
      formRef = toFollowUpValidationHandle(el);
    }

    /** 记录摘要态组件实例 */
    function setSummaryRef(el: unknown) {
      summaryRef = toFollowUpValidationHandle(el);
    }

    /** 校验当前视图的表单 */
    function validateCurrentSelection() {
      const view = flow.dialogView.value;
      const activeRef = view.kind === 'summary' && view.linkMode ? summaryRef : formRef;
      return activeRef?.validate() ?? false;
    }

    /** 获取新建 Issue 表单提交数据 */
    function getCreateFormData() {
      return formRef?.getFormData?.() ?? null;
    }

    /** 确认关联 / 新建 Issue */
    function handleConfirm() {
      void flow.handleConfirm(validateCurrentSelection, getCreateFormData);
    }

    /** 弹窗外壳参数（标题、宽度、样式类） */
    const dialogMeta = computed(() => buildFollowUpDialogMeta(flow.dialogView.value, t));

    /** 底部操作栏配置 */
    const footerConfig = computed(() =>
      buildFollowUpFooterConfig({
        alertFound: flow.alertFound.value,
        followMode: flow.followMode.value,
        onCancel: flow.handleCancel,
        onCancelCreate: flow.cancelSummaryCreate,
        onConfirm: handleConfirm,
        onContinueCreate: flow.confirmSummaryCreate,
        onExitSummaryLink: flow.exitSummaryLinkMode,
        onResultDone: () => flow.handleResultShowChange(false),
        onSummaryCreate: flow.handleSummaryCreateClick,
        onSummaryLink: flow.enterSummaryLinkMode,
        relatedLoading: flow.relatedLoading.value,
        selectedId: flow.selectedId.value,
        submitError: flow.submitError.value,
        submitLoading: flow.submitLoading.value,
        t,
        view: flow.dialogView.value,
      })
    );

    // 弹窗每次重新打开时重置新建 Issue 表单（预期解决时间恢复默认 1 天）
    watch(
      () => props.isShow,
      show => {
        if (show) {
          nextTick(() => formRef?.reset?.());
        }
      },
      { immediate: true }
    );

    return {
      ...flow,
      t,
      setFormRef,
      setSummaryRef,
      handleConfirm,
      dialogMeta,
      footerConfig,
    };
  },
  render() {
    const view = this.dialogView;
    const renderContent = () => {
      switch (view.kind) {
        case 'confirm-create':
          return <FollowUpConfirmCreateContent />;
        case 'result':
          return view.mode === 'create' ? (
            <FollowUpCreateResultContent
              expectedTimeText={this.resultCreateExpectedTimeText}
              issueId={this.resultIssueId}
              issueName={this.resultIssueName}
              remindText={this.resultCreateRemindText}
              shieldDisplay={this.resultShieldDisplay}
              shieldError={this.resultShieldError}
              shieldRequested={this.resultShieldRequested}
              onOpenIssueDetail={this.handleOpenIssueDetail}
            />
          ) : (
            <FollowUpLinkResultContent
              issueId={this.resultIssueId}
              issueName={this.resultIssueName}
              onOpenIssueDetail={this.handleOpenIssueDetail}
            />
          );
        case 'summary':
          return (
            <AlarmFollowUpSummary
              ref={this.setSummaryRef}
              activeSummaryIssue={this.activeSummaryIssue}
              alertFound={this.alertFound}
              bizId={this.bizId}
              currentShieldView={this.currentShieldView}
              expectedResolveTimeText={this.expectedResolveTimeText}
              readPartial={this.readPartial}
              relatedIssueIds={this.relatedIssueIds}
              relatedIssues={this.relatedIssues}
              relatedLoading={this.relatedLoading}
              selectedId={this.selectedId}
              submitError={this.submitError}
              summaryAssigneeList={this.summaryAssigneeList}
              summaryIsOverdue={this.summaryIsOverdue}
              summaryLinkMode={view.linkMode}
              summaryRemindReceivers={this.summaryRemindReceivers}
              onDismissSubmitError={this.clearSubmitError}
              onSelectChange={this.handleSelectedIssueChange}
              onSummaryIssueClick={this.handleSummaryIssueClick}
              onUpdate:selectedId={this.handleSelectedIdChange}
              onViewActiveIssueDetail={this.handleViewActiveIssueDetail}
            />
          );
        case 'form':
          return (
            <AlarmFollowUpForm
              ref={this.setFormRef}
              alertDetail={this.alertDetail}
              alertFound={this.alertFound}
              bizId={this.bizId}
              followMode={this.followMode}
              readPartial={this.readPartial}
              relatedIssueIds={this.relatedIssueIds}
              relatedIssues={this.relatedIssues}
              relatedLoading={this.relatedLoading}
              selectedId={this.selectedId}
              showBanner={this.showBanner}
              submitError={this.submitError}
              onBannerClose={this.handleCloseBanner}
              onBannerIssueClick={this.handleBannerIssueClick}
              onDismissSubmitError={this.clearSubmitError}
              onSelectChange={this.handleSelectedIssueChange}
              onUpdate:followMode={this.handleFormModeChange}
              onUpdate:selectedId={this.handleSelectedIdChange}
            />
          );
      }
    };
    return (
      <Dialog
        key='alarm-follow-up-dialog'
        width={this.dialogMeta.width}
        class={this.dialogMeta.className}
        v-slots={{
          default: renderContent,
          footer: () => <FollowUpDialogFooter config={this.footerConfig} />,
        }}
        header-position='left'
        isShow={this.isShow}
        title={this.dialogMeta.title}
        onUpdate:isShow={this.handleMainShowChange}
      />
    );
  },
});
