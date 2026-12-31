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
import { computed, onScopeDispose, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { IssueStatusEnum } from '../../../../../alarm-issues/constant';
import { formatDateTimeText, formatUnixTime } from '../../../../../utils/time';

import type { LinkExistingIssueItem } from '../../../../../components/link-existing-issue/link-existing-issue';
import type {
  AlertIssueItem,
  CreateIssueDisplayInfo,
  CreateIssueFormData,
  FollowMode,
  FollowUpDialogProps,
  FollowUpDialogView,
  ViewMode,
} from '../types';
import type { useFollowUpLinkSubmit } from './use-follow-up-link-submit';
import type { FetchAlertIssuesOptions, useFollowUpRelatedIssues } from './use-follow-up-related-issues';
import type { useFollowUpShields } from './use-follow-up-shields';

interface FollowUpFlowDependencies {
  related: ReturnType<typeof useFollowUpRelatedIssues>;
  shields: ReturnType<typeof useFollowUpShields>;
  submit: ReturnType<typeof useFollowUpLinkSubmit>;
  onOpenIssueDetail: (issueId: string) => void;
  onRequestClose: () => void;
}

export function useFollowUpFlow(props: FollowUpDialogProps, dependencies: FollowUpFlowDependencies) {
  const { related, shields, submit } = dependencies;
  const { t } = useI18n();

  /** 视图模式（默认表单态；关联成功关闭结果弹窗后进入摘要态） */
  const viewMode = shallowRef<ViewMode>('form');
  /** 是否从摘要态进入表单态 */
  const fromSummary = shallowRef(false);
  /** 摘要态内是否处于「关联已有 Issue」选择模式 */
  const summaryLinkMode = shallowRef(false);
  /** 摘要态点击新建 Issue 的二次确认弹窗显隐 */
  const confirmCreateShow = shallowRef(false);
  /** 跟进方式 */
  const followMode = shallowRef<FollowMode>('create');
  /** 顶部已关联提示条是否展示 */
  const bannerVisible = shallowRef(true);
  /** 选中的 Issue ID */
  const selectedId = shallowRef('');
  /** 选中的 Issue 完整对象 */
  const selectedIssue = shallowRef<LinkExistingIssueItem | null>(null);

  /** 弹窗当前展示视图（确认弹窗/结果弹窗优先于主视图） */
  const dialogView = computed<FollowUpDialogView>(() => {
    if (confirmCreateShow.value) return { kind: 'confirm-create' };
    if (submit.resultShow.value) return { kind: 'result', mode: submit.resultMode.value };
    if (viewMode.value === 'summary') return { kind: 'summary', linkMode: summaryLinkMode.value };
    return { kind: 'form', fromSummary: fromSummary.value };
  });

  /** 格式化 Unix 秒为完成态展示时间 */
  function formatResultTime(timestamp: null | number): string {
    if (!timestamp) return '--';
    return formatUnixTime(timestamp);
  }

  /** 摘要态预期解决时间文案 */
  const expectedResolveTimeText = computed(() => {
    const timestamp = related.activeSummaryIssue.value?.expected_resolve_time;
    if (!timestamp) return t('未设置');
    return formatResultTime(timestamp);
  });

  /** 新建完成态弹窗：预期解决时间文案 */
  const resultCreateExpectedTimeText = computed(() => formatResultTime(submit.resultExpectedResolveTime.value));

  /** 新建完成态弹窗：超时通知提醒人文案 */
  const resultCreateRemindText = computed(() => {
    const names = submit.resultRemindReceiverNames.value;
    return names.length ? names.join('、') : '--';
  });

  /** 构造新建完成态弹窗展示信息 */
  function buildCreateDisplayInfo(formData: CreateIssueFormData): CreateIssueDisplayInfo {
    const remindReceiverNames = (formData.remind_receivers || [])
      .map(item => item.display_name || String(item.id))
      .filter(Boolean);
    const shield = formData.shield || { enabled: false };
    const dimensions = Array.isArray(props.alertDetail?.dimensions) ? props.alertDetail.dimensions : [];
    const selectedKeys =
      shield.dimension_conditions?.map(item => String(item.key)) ?? (shield.dimension_keys || []).map(String);
    const dimensionNameMap = new Map(
      dimensions.map(item => [String(item.key), item.display_key || item.key || String(item.key)])
    );
    const dimensionNames = selectedKeys.map(key => dimensionNameMap.get(key) || key).filter(Boolean);
    const dimensionsText = !dimensionNames.length
      ? '--'
      : dimensionNames.length > 2
        ? t('{names}等', { names: dimensionNames.slice(0, 2).join('、') })
        : dimensionNames.join('、');
    const strategy = props.alertDetail?.strategy_name || props.alertDetail?.extra_info?.strategy?.name || '--';
    const endTime = shield.end_time ? formatDateTimeText(shield.end_time) : '';
    return {
      remind_receiver_names: remindReceiverNames,
      shield: {
        dimensions: dimensionsText,
        enabled: Boolean(shield.enabled),
        end_time: endTime,
        strategy,
      },
    };
  }

  /** 摘要态是否超时 */
  const summaryIsOverdue = computed(() => {
    const item = related.activeSummaryIssue.value;
    if (!item?.is_overdue) return false;
    return item.status !== IssueStatusEnum.RESOLVED && item.status !== IssueStatusEnum.ARCHIVED;
  });

  /** 摘要态跟进处理人 */
  const summaryAssigneeList = computed(() => {
    const assignee = related.activeSummaryIssue.value?.assignee;
    return Array.isArray(assignee) ? assignee.map(item => String(item)) : [];
  });

  /** 摘要态超时通知提醒人 */
  const summaryRemindReceivers = computed(() => related.activeSummaryIssue.value?.remind_receivers || []);

  /** 表单顶部已关联提示条是否展示 */
  const showBanner = computed(
    () =>
      bannerVisible.value &&
      related.relatedIssues.value.length > 0 &&
      !related.readPartial.value &&
      related.alertFound.value
  );

  /**
   * @description 查询告警已关联 Issue 并驱动页面状态
   * @param {FetchAlertIssuesOptions} options - 查询选项
   * @returns {Promise<void>} 无返回值
   */
  async function fetchAlertIssues(options: FetchAlertIssuesOptions = {}) {
    const outcome = await related.fetchAlertIssues(options);
    if (!outcome) return;
    if (outcome.type === 'invalid') {
      viewMode.value = 'form';
      fromSummary.value = false;
      followMode.value = 'create';
      shields.resetShields();
      return;
    }
    if (outcome.type === 'error') {
      if (options.summary) {
        // 详情/摘要态刷新失败不影响已关联结果展示，保留刚关联的 Issue 兜底数据
        viewMode.value = 'summary';
        fromSummary.value = true;
        if (outcome.activeIssueId && !outcome.readPartial) {
          shields.fetchShields(outcome.activeIssueId);
        } else {
          shields.resetShields();
        }
        return;
      }
      // 默认态查询失败：不展示已关联状态栏，也不阻塞默认表单流程
      viewMode.value = 'form';
      fromSummary.value = false;
      followMode.value = 'create';
      bannerVisible.value = true;
      shields.resetShields();
      return;
    }
    if (!outcome.alertFound) {
      viewMode.value = 'form';
      fromSummary.value = false;
      followMode.value = 'create';
      shields.resetShields();
      return;
    }
    if (options.summary) {
      viewMode.value = 'summary';
      fromSummary.value = true;
      if (!outcome.readPartial && outcome.activeIssueId) {
        shields.fetchShields(outcome.activeIssueId);
      } else {
        shields.resetShields();
      }
      return;
    }
    shields.resetShields();
  }

  /** 重置当前弹窗状态 */
  function resetDialogState() {
    related.resetRelatedState();
    shields.resetShields();
    viewMode.value = 'form';
    fromSummary.value = false;
    summaryLinkMode.value = false;
    confirmCreateShow.value = false;
    followMode.value = 'create';
    bannerVisible.value = true;
    selectedId.value = '';
    selectedIssue.value = null;
    submit.resetSubmitState();
  }

  /** 打开弹窗时初始化并拉取数据 */
  function openDialog() {
    resetDialogState();
    fetchAlertIssues();
  }

  /** 回到摘要态 */
  function returnToSummary() {
    viewMode.value = 'summary';
    fromSummary.value = true;
    summaryLinkMode.value = false;
    confirmCreateShow.value = false;
    bannerVisible.value = true;
    selectedId.value = '';
    selectedIssue.value = null;
    submit.clearSubmitError();
    submit.resetCreateRequestId();
  }

  /** 摘要态点击「新建 Issue」：弹出继续新建确认弹窗 */
  function handleSummaryCreateClick() {
    confirmCreateShow.value = true;
  }

  /** 取消继续新建：关闭确认弹窗，保留摘要态 */
  function cancelSummaryCreate() {
    confirmCreateShow.value = false;
  }

  /** 确认继续新建：进入新建 Issue 表单态，保留已有关联关系与配置 */
  function confirmSummaryCreate() {
    confirmCreateShow.value = false;
    viewMode.value = 'form';
    followMode.value = 'create';
    fromSummary.value = true;
    summaryLinkMode.value = false;
    bannerVisible.value = true;
    selectedId.value = '';
    selectedIssue.value = null;
  }

  /** 摘要态内进入「关联已有 Issue」选择模式：保留原弹窗与已关联 Issue 模块，仅替换下方内容 */
  function enterSummaryLinkMode() {
    summaryLinkMode.value = true;
    followMode.value = 'link';
    selectedId.value = '';
    selectedIssue.value = null;
    submit.clearSubmitError();
  }

  /** 退出摘要态内选择模式，回到关联结果摘要 */
  function exitSummaryLinkMode() {
    if (submit.submitLoading.value) return;
    summaryLinkMode.value = false;
    selectedId.value = '';
    selectedIssue.value = null;
    submit.clearSubmitError();
  }

  /** 主弹窗显隐变化（右上角关闭 / ESC） */
  function handleMainShowChange(val: boolean) {
    if (val) return;
    const view = dialogView.value;
    if (view.kind === 'confirm-create') {
      confirmCreateShow.value = false;
      return;
    }
    if (view.kind === 'result') {
      handleResultClose();
      return;
    }
    if (submit.submitLoading.value) return;
    if (view.kind === 'summary' && view.linkMode) {
      exitSummaryLinkMode();
      return;
    }
    if (view.kind === 'form' && view.fromSummary) {
      returnToSummary();
      return;
    }
    dependencies.onRequestClose();
  }

  /** 表单态取消 */
  function handleCancel() {
    if (submit.submitLoading.value) return;
    const view = dialogView.value;
    if (view.kind === 'confirm-create') {
      confirmCreateShow.value = false;
      return;
    }
    if (view.kind === 'summary' && view.linkMode) {
      exitSummaryLinkMode();
      return;
    }
    if (view.kind === 'form' && view.fromSummary) {
      returnToSummary();
      return;
    }
    dependencies.onRequestClose();
  }

  /** 跟进方式切换 */
  function handleFormModeChange(mode: string) {
    if (mode === 'create' || mode === 'link') {
      if (mode !== followMode.value) {
        submit.resetCreateRequestId();
      }
      followMode.value = mode;
      submit.clearSubmitError();
    }
  }

  /** 选择 Issue ID 变化 */
  function handleSelectedIdChange(val: string) {
    if (val !== selectedId.value) {
      submit.clearSubmitError();
    }
    selectedId.value = val;
  }

  /** 选择 Issue 对象变化 */
  function handleSelectedIssueChange(val: LinkExistingIssueItem | null) {
    selectedIssue.value = val;
  }

  /** 隐藏顶部已关联提示条 */
  function handleCloseBanner() {
    bannerVisible.value = false;
  }

  /** 摘要态点击已关联 Issue：切换当前展示并打开 Issue 详情 */
  function handleSummaryIssueClick(issue: AlertIssueItem) {
    if (summaryLinkMode.value) return;
    const id = String(issue.id);
    const changed = id !== String(related.activeSummaryIssueId.value);
    related.activeSummaryIssueId.value = id;
    if (!related.readPartial.value && (changed || shields.shieldsError.value)) {
      shields.fetchShields(id);
    }
    dependencies.onOpenIssueDetail(id);
  }

  /** 摘要态点击「查看 Issue 详情」：打开当前展示 Issue 的详情侧滑 */
  function handleViewActiveIssueDetail() {
    const issueId = related.activeSummaryIssue.value?.id || related.activeSummaryIssueId.value;
    if (!issueId) return;
    dependencies.onOpenIssueDetail(String(issueId));
  }

  /** 顶部提示条点击 Issue 名称查看详情 */
  function handleBannerIssueClick(issue: AlertIssueItem) {
    dependencies.onOpenIssueDetail(String(issue.id));
  }

  /** 打开 Issue 详情侧滑 */
  function handleOpenIssueDetail(issueId: string) {
    if (!issueId) return;
    dependencies.onOpenIssueDetail(String(issueId));
  }

  /** 确认关联 / 新建 Issue */
  async function handleConfirm(
    validateSelection: () => boolean,
    getCreateFormData?: () => CreateIssueFormData | null,
    getCreateRequestKey?: () => string
  ) {
    if (submit.submitLoading.value || related.relatedLoading.value || !related.alertFound.value) return;
    if (followMode.value === 'create') {
      const currentRequestKey = getCreateRequestKey?.() ?? '';
      if (submit.canReplayCreateSession(currentRequestKey)) {
        await submit.replayCreateSession();
        return;
      }
      if (!validateSelection()) return;
      const formData = getCreateFormData?.();
      if (!formData) return;
      await submit.submitCreate(formData, buildCreateDisplayInfo(formData), getCreateRequestKey?.() ?? '');
      return;
    }
    if (!selectedId.value) {
      validateSelection();
      return;
    }
    const issueId = selectedId.value;
    const issueName = selectedIssue.value?.name || issueId;
    await submit.submitLink(issueId, issueName);
  }

  /** 确认表单变更或快照过期后开启新的创建会话：确认时重新校验并读取当前表单 */
  async function handleCreateRetryConfirm(
    validateSelection: () => boolean,
    getCreateFormData?: () => CreateIssueFormData | null,
    getCreateRequestKey?: () => string
  ) {
    if (submit.submitLoading.value) return;
    if (!validateSelection()) {
      submit.cancelPendingCreateRetry();
      return;
    }
    const formData = getCreateFormData?.();
    if (!formData) {
      submit.cancelPendingCreateRetry();
      return;
    }
    await submit.startNewCreateSession(
      formData,
      buildCreateDisplayInfo(formData),
      getCreateRequestKey?.() ?? ''
    );
  }

  /** 结果弹窗显隐变化 */
  function handleResultShowChange(val: boolean) {
    if (val) return;
    handleResultClose();
  }

  /** 关闭结果弹窗，进入详情/摘要态并重新拉取已关联 Issue */
  function handleResultClose() {
    if (!submit.resultShow.value) return;
    const linkedIssueId = submit.resultIssueId.value;
    const linkedIssueName = submit.resultIssueName.value;
    const fallbackIssue = submit.resultIssueFallback.value;
    if (linkedIssueId) {
      related.upsertLinkedIssueFallback(fallbackIssue || selectedIssue.value, linkedIssueId, linkedIssueName);
      related.activeSummaryIssueId.value = linkedIssueId;
    }
    submit.clearResultState();
    shields.resetShields();
    selectedId.value = '';
    selectedIssue.value = null;
    followMode.value = 'create';
    bannerVisible.value = true;
    viewMode.value = 'summary';
    fromSummary.value = true;
    summaryLinkMode.value = false;
    fetchAlertIssues({ summary: true, preserveActive: true });
  }

  watch(
    () => props.isShow,
    val => {
      if (val) {
        openDialog();
      } else {
        related.cancelRequest();
        shields.cancelRequest();
        submit.hideResult();
        submit.resetCreateRequestId();
      }
    },
    { immediate: true }
  );

  watch(
    () => [props.bizId, props.alertId],
    () => {
      if (props.isShow) {
        openDialog();
      }
    }
  );

  onScopeDispose(() => {
    related.cancelRequest();
    shields.cancelRequest();
  });

  return {
    dialogView,
    followMode,
    selectedId,
    alertFound: related.alertFound,
    readPartial: related.readPartial,
    relatedIssues: related.relatedIssues,
    relatedIssueIds: related.relatedIssueIds,
    activeSummaryIssue: related.activeSummaryIssue,
    relatedLoading: related.relatedLoading,
    expectedResolveTimeText,
    summaryIsOverdue,
    summaryAssigneeList,
    summaryRemindReceivers,
    currentShieldView: shields.currentShieldView,
    showBanner,
    submitLoading: submit.submitLoading,
    resultIssueId: submit.resultIssueId,
    resultIssueName: submit.resultIssueName,
    resultShieldError: submit.resultShieldError,
    submitError: submit.submitError,
    clearSubmitError: submit.clearSubmitError,
    resultShieldRequested: submit.resultShieldRequested,
    resultShieldDisplay: submit.resultShieldDisplay,
    resultCreateExpectedTimeText,
    resultCreateRemindText,
    handleMainShowChange,
    handleCancel,
    handleResultShowChange,
    handleOpenIssueDetail,
    handleFormModeChange,
    handleSelectedIdChange,
    handleSelectedIssueChange,
    handleBannerIssueClick,
    handleCloseBanner,
    handleSummaryIssueClick,
    handleViewActiveIssueDetail,
    handleConfirm,
    handleCreateRetryConfirm,
    enterSummaryLinkMode,
    exitSummaryLinkMode,
    handleSummaryCreateClick,
    cancelSummaryCreate,
    confirmSummaryCreate,
  };
}
