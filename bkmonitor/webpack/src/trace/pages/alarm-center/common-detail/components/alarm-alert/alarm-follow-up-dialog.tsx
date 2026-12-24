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

import { defineComponent } from 'vue';

import { Button, Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import AlarmFollowUpForm from './alarm-follow-up/alarm-follow-up-form';
import AlarmFollowUpSummary from './alarm-follow-up/alarm-follow-up-summary';
import { useFollowUpFlow } from './alarm-follow-up/composables/use-follow-up-flow';
import { useFollowUpLinkSubmit } from './alarm-follow-up/composables/use-follow-up-link-submit';
import { useFollowUpRelatedIssues } from './alarm-follow-up/composables/use-follow-up-related-issues';
import { useFollowUpShields } from './alarm-follow-up/composables/use-follow-up-shields';
import { toFollowUpValidationHandle } from './alarm-follow-up/validation';

import type { FollowUpValidationHandleRef } from './alarm-follow-up/types';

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
      const activeRef = flow.viewMode.value === 'summary' && flow.summaryLinkMode.value ? summaryRef : formRef;
      return activeRef?.validate() ?? false;
    }

    /** 确认关联 / 新建 Issue */
    function handleConfirm() {
      void flow.handleConfirm(validateCurrentSelection);
    }

    return {
      ...flow,
      t,
      setFormRef,
      setSummaryRef,
      handleConfirm,
    };
  },
  render() {
    const isResult = this.resultShow;
    const isSummary = this.viewMode === 'summary';
    const dialogWidth = isResult ? 480 : isSummary ? 640 : 804;
    return (
      <Dialog
        key='alarm-follow-up-dialog'
        width={dialogWidth}
        class={isResult ? 'alarm-follow-up-result-dialog' : 'alarm-follow-up-dialog'}
        v-slots={{
          default: () => {
            if (isResult) {
              return (
                <div class='alarm-follow-up-result-dialog__content'>
                  <span>{this.t('当前告警已关联')} </span>
                  <span
                    class='alarm-follow-up-result-dialog__issue-name'
                    onClick={() => this.handleOpenIssueDetail(this.resultIssueId)}
                  >
                    {this.resultIssueName}
                  </span>
                  <span>。</span>
                </div>
              );
            }
            return isSummary ? (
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
                summaryAssigneeList={this.summaryAssigneeList}
                summaryIsOverdue={this.summaryIsOverdue}
                summaryLinkMode={this.summaryLinkMode}
                summaryRemindReceiverNames={this.summaryRemindReceiverNames}
                onSelectChange={this.handleSelectedIssueChange}
                onSummaryIssueClick={this.handleSummaryIssueClick}
                onUpdate:selectedId={this.handleSelectedIdChange}
                onViewActiveIssueDetail={this.handleViewActiveIssueDetail}
              />
            ) : (
              <AlarmFollowUpForm
                ref={this.setFormRef}
                alertFound={this.alertFound}
                bizId={this.bizId}
                followMode={this.followMode}
                readPartial={this.readPartial}
                relatedIssueIds={this.relatedIssueIds}
                relatedIssues={this.relatedIssues}
                relatedLoading={this.relatedLoading}
                selectedId={this.selectedId}
                showBanner={this.showBanner}
                onBannerClose={this.handleCloseBanner}
                onBannerIssueClick={this.handleBannerIssueClick}
                onSelectChange={this.handleSelectedIssueChange}
                onUpdate:followMode={this.handleFormModeChange}
                onUpdate:selectedId={this.handleSelectedIdChange}
              />
            );
          },
          footer: () => {
            if (isResult) {
              return (
                <div class='alarm-follow-up-result-dialog__footer'>
                  <Button
                    class='alarm-follow-up-result-dialog__done'
                    theme='primary'
                    onClick={() => this.handleResultShowChange(false)}
                  >
                    {this.t('完成')}
                  </Button>
                </div>
              );
            }
            if (isSummary && this.summaryLinkMode) {
              const disabled =
                !this.alertFound || this.submitLoading || this.relatedLoading || !this.selectedId;
              return (
                <div class='alarm-follow-up-dialog__footer'>
                  <Button
                    disabled={disabled}
                    loading={this.submitLoading || this.relatedLoading}
                    theme='primary'
                    onClick={this.handleConfirm}
                  >
                    {this.t('确认关联')}
                  </Button>
                  <Button
                    disabled={this.submitLoading}
                    onClick={this.exitSummaryLinkMode}
                  >
                    {this.t('取消')}
                  </Button>
                </div>
              );
            }
            if (isSummary) {
              const disabled = !this.alertFound || this.relatedLoading;
              return (
                <div class='alarm-follow-up-dialog__footer'>
                  <Button
                    class='is-no-interaction'
                    disabled={disabled}
                    theme='primary'
                  >
                    {this.t('新建 Issue')}
                  </Button>
                  <Button
                    disabled={disabled}
                    onClick={this.enterSummaryLinkMode}
                  >
                    {this.t('关联已有')}
                  </Button>
                </div>
              );
            }
            const isLink = this.followMode === 'link';
            const primaryDisabled =
              !this.alertFound || this.submitLoading || this.relatedLoading || (isLink && !this.selectedId);
            return (
              <div class='alarm-follow-up-dialog__footer'>
                <Button
                  disabled={primaryDisabled}
                  loading={this.submitLoading || this.relatedLoading}
                  theme='primary'
                  onClick={this.handleConfirm}
                >
                  {isLink ? this.t('确认关联') : this.t('新建 Issue')}
                </Button>
                <Button
                  disabled={this.submitLoading}
                  onClick={this.handleCancel}
                >
                  {this.t('取消')}
                </Button>
              </div>
            );
          },
        }}
        header-position='left'
        isShow={this.isShow}
        title={isResult ? this.t('关联成功') : this.t('告警跟进')}
        onUpdate:isShow={this.handleMainShowChange}
      />
    );
  },
});
