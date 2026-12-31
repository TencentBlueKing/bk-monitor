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

import { Button, Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import AlarmFollowUpForm from './alarm-follow-up/alarm-follow-up-form';
import AlarmFollowUpSummary from './alarm-follow-up/alarm-follow-up-summary';
import { useFollowUpFlow } from './alarm-follow-up/composables/use-follow-up-flow';
import { useFollowUpLinkSubmit } from './alarm-follow-up/composables/use-follow-up-link-submit';
import { useFollowUpRelatedIssues } from './alarm-follow-up/composables/use-follow-up-related-issues';
import { useFollowUpShields } from './alarm-follow-up/composables/use-follow-up-shields';
import { toFollowUpValidationHandle } from './alarm-follow-up/validation';

import type { FollowUpAlertDetail, FollowUpValidationHandleRef } from './alarm-follow-up/types';

import './alarm-follow-up-dialog.scss';

interface FollowUpFooterButton {
  className?: string;
  disabled?: boolean;
  key: string;
  label: string;
  loading?: boolean;
  primary?: boolean;
  onClick: () => void;
}

interface FollowUpFooterState {
  buttons?: FollowUpFooterButton[];
  cancelDisabled?: boolean;
  cancelLabel?: string;
  footerClass: string;
  submitting?: boolean;
  submittingText?: string;
  onSubmittingCancel?: () => void;
}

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

    /** 获取新建 Issue 表单语义标识 */
    function getCreateRequestKey() {
      return formRef?.getRequestKey?.() ?? '';
    }

    /** 确认关联 / 新建 Issue */
    function handleConfirm() {
      void flow.handleConfirm(validateCurrentSelection, getCreateFormData, getCreateRequestKey);
    }

    /** 失败后表单变更或快照过期时的新会话确认弹窗 */
    const createRetryConfirmShow = computed(() => submit.pendingCreateRetry.value !== null);

    /** 新会话确认弹窗提示文案 */
    const createRetryConfirmMessage = computed(() =>
      submit.pendingCreateRetry.value?.reason === 'expired'
        ? t('上次提交的预期解决时间或屏蔽结束时间已过期，继续将按当前表单重新提交并可能重复创建 Issue，是否继续？')
        : t('上次提交结果未知，修改表单后重新提交可能重复创建 Issue，是否继续？')
    );

    /** 确认开启新创建会话：重新校验当前表单并提交 */
    function handleCreateRetryConfirm() {
      void flow.handleCreateRetryConfirm(validateCurrentSelection, getCreateFormData, getCreateRequestKey);
    }

    /** 取消新创建会话提交 */
    function handleCreateRetryCancel() {
      submit.cancelPendingCreateRetry();
    }

    /** 新创建会话确认弹窗显隐变化 */
    function handleCreateRetryConfirmShowChange(show: boolean) {
      if (!show) {
        submit.cancelPendingCreateRetry();
      }
    }

    /** 弹窗外壳参数（标题、宽度、样式类） */
    const dialogMeta = computed(() => {
      const view = flow.dialogView.value;
      if (view.kind === 'confirm-create') {
        return {
          title: t('继续新建 Issue？'),
          width: 640,
          className: 'alarm-follow-up-dialog alarm-follow-up-confirm-dialog',
        };
      }
      if (view.kind === 'result') {
        return {
          title: view.mode === 'create' ? t('Issue 已创建') : t('关联成功'),
          width: view.mode === 'create' ? 640 : 480,
          className:
            view.mode === 'create'
              ? 'alarm-follow-up-result-dialog alarm-follow-up-result-dialog--create'
              : 'alarm-follow-up-result-dialog',
        };
      }
      return {
        title: t('告警跟进'),
        width: view.kind === 'summary' ? 640 : 804,
        className: 'alarm-follow-up-dialog',
      };
    });

    /** 底部操作栏状态 */
    const footerConfig = computed<FollowUpFooterState>(() => {
      const view = flow.dialogView.value;
      const footerClass = 'alarm-follow-up-dialog__footer';

      if (view.kind === 'confirm-create') {
        return {
          footerClass,
          buttons: [
            {
              key: 'continue',
              label: t('继续新建'),
              primary: true,
              onClick: flow.confirmSummaryCreate,
            },
            {
              key: 'cancel',
              label: t('取消'),
              onClick: flow.cancelSummaryCreate,
            },
          ],
        };
      }

      if (view.kind === 'result') {
        return {
          footerClass: 'alarm-follow-up-result-dialog__footer',
          buttons: [
            {
              key: 'done',
              label: t('完成'),
              className: 'alarm-follow-up-result-dialog__done',
              primary: true,
              onClick: () => flow.handleResultShowChange(false),
            },
          ],
        };
      }

      if (flow.submitLoading.value) {
        return {
          footerClass,
          submitting: true,
          submittingText: t('正在提交，请稍候'),
          cancelLabel: t('取消'),
          cancelDisabled: true,
          onSubmittingCancel:
            view.kind === 'summary' && view.linkMode ? flow.exitSummaryLinkMode : flow.handleCancel,
        };
      }

      if (view.kind === 'summary') {
        if (view.linkMode) {
          const disabled = !flow.alertFound.value || flow.relatedLoading.value || !flow.selectedId.value;
          return {
            footerClass,
            buttons: [
              {
                key: 'confirm',
                label: flow.submitError.value ? t('重试') : t('确认关联'),
                primary: true,
                disabled,
                loading: flow.relatedLoading.value,
                onClick: handleConfirm,
              },
              {
                key: 'cancel',
                label: t('取消'),
                onClick: flow.exitSummaryLinkMode,
              },
            ],
          };
        }
        const disabled = !flow.alertFound.value || flow.relatedLoading.value;
        return {
          footerClass,
          buttons: [
            {
              key: 'create',
              label: t('新建 Issue'),
              primary: true,
              disabled,
              onClick: flow.handleSummaryCreateClick,
            },
            {
              key: 'link',
              label: t('关联已有'),
              disabled,
              onClick: flow.enterSummaryLinkMode,
            },
          ],
        };
      }

      const isLink = flow.followMode.value === 'link';
      const primaryDisabled =
        !flow.alertFound.value ||
        flow.relatedLoading.value ||
        (isLink && !flow.selectedId.value);
      return {
        footerClass,
        buttons: [
          {
            key: 'confirm',
            label: flow.submitError.value ? t('重试') : isLink ? t('确认关联') : t('确定'),
            primary: true,
            disabled: primaryDisabled,
            loading: flow.relatedLoading.value,
            onClick: handleConfirm,
          },
          {
            key: 'cancel',
            label: t('取消'),
            onClick: flow.handleCancel,
          },
        ],
      };
    });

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
      createRetryConfirmShow,
      createRetryConfirmMessage,
      handleCreateRetryConfirm,
      handleCreateRetryCancel,
      handleCreateRetryConfirmShowChange,
      dialogMeta,
      footerConfig,
    };
  },
  render() {
    const view = this.dialogView;
    const footer = this.footerConfig;
    const renderCreateResultContent = () => {
      const isShieldCreated = this.resultShieldRequested && this.resultShieldError === null;
      return (
        <div class='alarm-follow-up-create-result'>
          <div
            class='alarm-follow-up-create-result__link'
            onClick={() => this.handleOpenIssueDetail(this.resultIssueId)}
          >
            {this.t('{name}已创建并关联告警', { name: this.resultIssueName })}
          </div>
          {this.resultShieldRequested ? (
            <div
              class={[
                'alarm-follow-up-create-result__shield-status',
                { 'is-error': this.resultShieldError !== null },
              ]}
            >
              {this.resultShieldError !== null
                ? this.resultShieldError
                  ? this.t('本次屏蔽创建失败：{error}', { error: this.resultShieldError })
                  : this.t('本次屏蔽创建失败')
                : this.t('本次屏蔽已创建。')}
            </div>
          ) : (
            <div class='alarm-follow-up-create-result__shield-status'>{this.t('本次未创建屏蔽。')}</div>
          )}
          <div class='alarm-follow-up-create-result__expected'>
            {this.t('预期解决时间：{time}；到期前 15 分钟提醒。', {
              time: this.resultCreateExpectedTimeText,
            })}
          </div>
          {isShieldCreated ? (
            <div class='alarm-follow-up-create-result__strategy'>
              {this.t('策略：{strategy}\u3000维度：{dimensions}', {
                strategy: this.resultShieldDisplay.strategy || '--',
                dimensions: this.resultShieldDisplay.dimensions || '--',
              })}
            </div>
          ) : undefined}
          <div class='alarm-follow-up-create-result__row alarm-follow-up-create-result__row--remind'>
            <span class='alarm-follow-up-create-result__label alarm-follow-up-create-result__label--remind'>
              {this.t('超时通知提醒人：')}
            </span>
            <span class='alarm-follow-up-create-result__value alarm-follow-up-create-result__value--remind'>
              {this.resultCreateRemindText}
            </span>
          </div>
          {isShieldCreated ? (
            <div class='alarm-follow-up-create-result__row alarm-follow-up-create-result__row--endtime'>
              <span class='alarm-follow-up-create-result__label'>{this.t('屏蔽结束时间：')}</span>
              <span class='alarm-follow-up-create-result__value'>{this.resultShieldDisplay.end_time || '--'}</span>
            </div>
          ) : undefined}
        </div>
      );
    };
    const renderContent = () => {
      switch (view.kind) {
        case 'confirm-create':
          return (
            <div class='alarm-follow-up-confirm-dialog__content'>
              <div class='alarm-follow-up-confirm-dialog__line'>
                {this.t('新Issue将关联当前告警，已有关系和配置保持不变')}
              </div>
            </div>
          );
        case 'result':
          return view.mode === 'create' ? (
            renderCreateResultContent()
          ) : (
            <div class='alarm-follow-up-result-dialog__content'>
              <div>
                <span>{this.t('当前告警已关联')} </span>
                <span
                  class='alarm-follow-up-result-dialog__issue-name'
                  onClick={() => this.handleOpenIssueDetail(this.resultIssueId)}
                >
                  {this.resultIssueName}
                </span>
                <span>。</span>
              </div>
            </div>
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
              summaryAssigneeList={this.summaryAssigneeList}
              summaryIsOverdue={this.summaryIsOverdue}
              summaryLinkMode={view.linkMode}
              summaryRemindReceivers={this.summaryRemindReceivers}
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
              onBannerClose={this.handleCloseBanner}
              onBannerIssueClick={this.handleBannerIssueClick}
              onSelectChange={this.handleSelectedIssueChange}
              onUpdate:followMode={this.handleFormModeChange}
              onUpdate:selectedId={this.handleSelectedIdChange}
            />
          );
      }
    };
    const showErrorAlert = this.submitError && (view.kind === 'form' || view.kind === 'summary');
    const renderErrorAlert = () => (
      <div
        class='alarm-follow-up-error-alert alarm-follow-up-dialog__error-alert'
        role='alert'
      >
        <span class='alarm-follow-up-error-alert__icon'>
          <svg
            width='16'
            height='16'
            fill='none'
            viewBox='0 0 16 16'
            xmlns='http://www.w3.org/2000/svg'
          >
            <circle
              cx='8'
              cy='8'
              r='6.5'
              stroke='#ea3636'
              stroke-width='1.2'
            />
            <path
              d='M8 4.6V8.6'
              stroke='#ea3636'
              stroke-linecap='round'
              stroke-width='1.4'
            />
            <circle
              cx='8'
              cy='11.1'
              fill='#ea3636'
              r='.8'
            />
          </svg>
        </span>
        <span class='alarm-follow-up-error-alert__message'>{this.t('跟进处理失败，请重试')}</span>
        <button
          class='alarm-follow-up-error-alert__close'
          aria-label={this.t('关闭')}
          type='button'
          onClick={() => this.clearSubmitError()}
        >
          <svg
            width='12'
            height='12'
            fill='none'
            viewBox='0 0 12 12'
            xmlns='http://www.w3.org/2000/svg'
          >
            <path
              d='M2.5 2.5L9.5 9.5M9.5 2.5L2.5 9.5'
              stroke='#979ba5'
              stroke-linecap='round'
              stroke-width='1'
            />
          </svg>
        </button>
      </div>
    );
    const renderFooter = () => {
      if (footer.submitting) {
        return (
          <div class={footer.footerClass}>
            <div class='alarm-follow-up-dialog__submitting'>
              <span
                class='alarm-follow-up-dialog__submitting-text'
                aria-live='polite'
              >
                {footer.submittingText}
              </span>
              <Button
                class='alarm-follow-up-dialog__submit-loading'
                aria-label={footer.submittingText}
                loading={true}
                theme='primary'
              />
            </div>
            <Button
              disabled={footer.cancelDisabled}
              onClick={() => footer.onSubmittingCancel?.()}
            >
              {footer.cancelLabel}
            </Button>
          </div>
        );
      }
      return (
        <div class={footer.footerClass}>
          {(footer.buttons || []).map(button => (
            <Button
              key={button.key}
              class={button.className}
              disabled={button.disabled}
              loading={button.loading}
              theme={button.primary ? 'primary' : undefined}
              onClick={button.onClick}
            >
              {button.label}
            </Button>
          ))}
        </div>
      );
    };
    return (
      <>
        <Dialog
          key='alarm-follow-up-dialog'
          width={this.dialogMeta.width}
          class={this.dialogMeta.className}
          v-slots={{
            default: () => {
              const content = renderContent();
              if (!showErrorAlert) return content;
              return [content, renderErrorAlert()];
            },
            footer: renderFooter,
          }}
          header-position='left'
          isShow={this.isShow}
          title={this.dialogMeta.title}
          onUpdate:isShow={this.handleMainShowChange}
        />
        <Dialog
          key='alarm-follow-up-recreate-confirm-dialog'
          width={480}
          class='alarm-follow-up-dialog alarm-follow-up-recreate-dialog'
          v-slots={{
            default: () => (
              <div class='alarm-follow-up-recreate-dialog__content'>{this.createRetryConfirmMessage}</div>
            ),
            footer: () => (
              <div class='alarm-follow-up-dialog__footer'>
                <Button
                  theme='primary'
                  onClick={this.handleCreateRetryConfirm}
                >
                  {this.t('继续提交')}
                </Button>
                <Button onClick={this.handleCreateRetryCancel}>{this.t('取消')}</Button>
              </div>
            ),
          }}
          header-position='left'
          isShow={this.createRetryConfirmShow}
          title={this.t('继续提交新建 Issue？')}
          onUpdate:isShow={this.handleCreateRetryConfirmShowChange}
        />
      </>
    );
  },
});
