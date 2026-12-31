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
import { shallowRef } from 'vue';

import { Message } from 'bkui-vue';
import { createIssueFromAlert, linkAlert } from 'monitor-api/modules/issue';
import { useI18n } from 'vue-i18n';

import type {
  AlertIssueItem,
  CreateIssueDisplayInfo,
  CreateIssueFormData,
  CreateIssueRequest,
  CreateIssueResponse,
  FollowUpDialogProps,
  FollowUpResultMode,
  LinkAlertResponse,
} from '../types';

export function useFollowUpLinkSubmit(props: FollowUpDialogProps) {
  const { t } = useI18n();

  /** 提交中 */
  const submitLoading = shallowRef(false);
  /** 结果弹窗是否显示 */
  const resultShow = shallowRef(false);
  /** 结果弹窗来源 */
  const resultMode = shallowRef<FollowUpResultMode>('link');
  /** 结果 Issue ID */
  const resultIssueId = shallowRef('');
  /** 结果 Issue 名称 */
  const resultIssueName = shallowRef('');
  /** 新建成功后的摘要兜底 Issue 数据 */
  const resultIssueFallback = shallowRef<AlertIssueItem | null>(null);
  /** 新建完成态：预期解决时间（Unix 秒） */
  const resultExpectedResolveTime = shallowRef<null | number>(null);
  /** 新建完成态：超时通知提醒人展示名称 */
  const resultRemindReceiverNames = shallowRef<string[]>([]);
  /** 新建完成态：是否请求了快捷屏蔽 */
  const resultShieldRequested = shallowRef(false);
  /** 新建完成态：快捷屏蔽展示信息 */
  const resultShieldDisplay = shallowRef<CreateIssueDisplayInfo['shield']>({
    dimensions: '--',
    enabled: false,
    end_time: '',
    strategy: '--',
  });
  /** 快捷屏蔽失败信息；null 表示无失败 */
  const resultShieldError = shallowRef<null | string>(null);
  /** 跟进提交失败状态（控制失败提示框与重试按钮） */
  const submitError = shallowRef(false);
  /** 新建 Issue 幂等键（仅同一表单失败重试沿用，放弃或修改后重置） */
  let createRequestId = '';
  /** 上一次新建提交的表单签名 */
  let lastCreateRequestKey = '';

  /** 清空新建 Issue 幂等键 */
  function resetCreateRequestId() {
    createRequestId = '';
    lastCreateRequestKey = '';
  }

  /** 关闭失败提示并重置本次幂等键 */
  function clearSubmitError() {
    submitError.value = false;
    resetCreateRequestId();
  }

  /**
   * @description 将未知异常转为对象
   * @param {unknown} value - 异常对象
   * @returns {Record<string, unknown>} 对象
   */
  function toRecord(value: unknown): Record<string, unknown> {
    return value && typeof value === 'object' ? (value as Record<string, unknown>) : {};
  }

  /**
   * @description 关联失败提示
   * @param {unknown} error - 异常
   * @returns {void}
   */
  function handleLinkError(error: unknown) {
    submitError.value = true;
    const errorObj = toRecord(error);
    const data = toRecord(errorObj.data);
    const nestedData = toRecord(data.data);
    const response = toRecord(errorObj.response);
    const responseData = toRecord(response.data);
    const nestedResponseData = toRecord(responseData.data);
    const code = pickNumericCode(errorObj.code, data.code, nestedData.code, responseData.code, nestedResponseData.code);
    if (code === 3337109) {
      Message({ theme: 'error', message: t('该 Issue 已合并，请关联主 Issue') });
      return;
    }
    const serverMessage =
      data.message ?? nestedData.message ?? responseData.message ?? nestedResponseData.message ?? errorObj.message;
    Message({
      theme: 'error',
      message:
        typeof serverMessage === 'string' && serverMessage ? `${t('关联失败')}：${serverMessage}` : t('关联失败'),
    });
  }

  /** 获取本次新建 Issue 的幂等键（同一表单重试复用，内容变化则重新生成） */
  function getCreateRequestId(retryKey: string): string {
    if (!createRequestId || lastCreateRequestKey !== retryKey) {
      createRequestId = generateClientRequestId();
      lastCreateRequestKey = retryKey;
    }
    return createRequestId;
  }

  /** 构造新建 Issue 表单签名，用于判断是否为同一次提交重试 */
  function buildCreateRequestKey(data: CreateIssueFormData): string {
    return JSON.stringify({
      expected_resolve_time: data.expected_resolve_time,
      remind_receivers: data.remind_receivers,
      shield: data.shield,
    });
  }

  /** 新建 Issue 失败提示 */
  function handleCreateError(error: unknown) {
    submitError.value = true;
    const errorObj = toRecord(error);
    const data = toRecord(errorObj.data);
    const nestedData = toRecord(data.data);
    const response = toRecord(errorObj.response);
    const responseData = toRecord(response.data);
    const nestedResponseData = toRecord(responseData.data);
    const code = pickNumericCode(errorObj.code, data.code, nestedData.code, responseData.code, nestedResponseData.code);
    const status = errorObj.status ?? response.status;
    if (code === 3327015 || Number(status) === 404) {
      Message({ theme: 'error', message: t('无法定位该告警') });
      return;
    }
    const issueId =
      data.issue_id || nestedData.issue_id || responseData.issue_id || nestedResponseData.issue_id;
    if (code === 3327016 || Boolean(issueId)) {
      Message({ theme: 'error', message: t('Issue 已创建但关联失败，请重试') });
      return;
    }
    const serverMessage =
      data.message ?? nestedData.message ?? responseData.message ?? nestedResponseData.message ?? errorObj.message;
    Message({
      theme: 'error',
      message:
        typeof serverMessage === 'string' && serverMessage
          ? `${t('新建 Issue 失败')}：${serverMessage}`
          : t('新建 Issue 失败'),
    });
  }

  /** 构造新建成功后的摘要兜底 Issue */
  function buildCreateIssueFallback(res: CreateIssueResponse, issueId: string, issueName: string): AlertIssueItem {
    return {
      id: issueId,
      name: issueName,
      status: (res.status || 'unresolved') as AlertIssueItem['status'],
      assignee: Array.isArray(res.assignee) ? res.assignee.map(item => String(item)) : [],
      expected_resolve_time: res.expected_resolve_time ?? null,
      is_overdue: false,
      remind_receivers: Array.isArray(res.remind_receivers)
        ? res.remind_receivers.map(item => ({ type: item.type, id: item.id }))
        : [],
    };
  }

  /** 从告警新建 Issue */
  async function submitCreate(
    data: CreateIssueFormData,
    displayInfo?: CreateIssueDisplayInfo,
    requestKey?: string
  ) {
    if (submitLoading.value) return;
    submitError.value = false;
    submitLoading.value = true;
    try {
      const retryKey = requestKey || buildCreateRequestKey(data);
      const payload: CreateIssueRequest = {
        bk_biz_id: Number(props.bizId),
        alert_id: props.alertId,
        client_request_id: getCreateRequestId(retryKey),
        expected_resolve_time: data.expected_resolve_time,
        remind_receivers: data.remind_receivers.map(({ type, id }) => ({ type, id })),
        shield: data.shield,
      };
      const res = await createIssueFromAlert<CreateIssueRequest, CreateIssueResponse>(payload, { needMessage: false });
      const issueId = String(res?.issue_id || '');
      if (!issueId) {
        submitError.value = true;
        Message({ theme: 'error', message: t('新建 Issue 失败') });
        return;
      }
      const issueName = res.name || issueId;
      resultMode.value = 'create';
      resultIssueId.value = issueId;
      resultIssueName.value = issueName;
      resultIssueFallback.value = buildCreateIssueFallback(res, issueId, issueName);
      resultExpectedResolveTime.value = res.expected_resolve_time ?? data.expected_resolve_time;
      const fallbackNames = Array.isArray(res.remind_receivers)
        ? res.remind_receivers.map(item => String(item.id))
        : data.remind_receivers.map(item => String(item.id));
      resultRemindReceiverNames.value = displayInfo?.remind_receiver_names?.length
        ? displayInfo.remind_receiver_names
        : fallbackNames;
      const displayShield = displayInfo?.shield || {
        dimensions: '--',
        enabled: Boolean(data.shield?.enabled),
        end_time: '',
        strategy: '--',
      };
      resultShieldDisplay.value = displayShield;
      const shieldResult = res.shield_result;
      const shieldRequested =
        typeof shieldResult?.requested === 'boolean' ? shieldResult.requested : Boolean(data.shield?.enabled);
      resultShieldRequested.value = shieldRequested;
      resultShieldError.value =
        shieldRequested && shieldResult?.status === 'failed' ? String(shieldResult.error || '') : null;
      resultShow.value = true;
    } catch (error) {
      handleCreateError(error);
    } finally {
      submitLoading.value = false;
    }
  }

  /** 提交关联已有 Issue */
  async function submitLink(issueId: string, issueName: string) {
    if (submitLoading.value) return;
    submitError.value = false;
    submitLoading.value = true;
    try {
      await linkAlert<{ alert_id: string; bk_biz_id: number; issue_id: string }, LinkAlertResponse>(
        {
          bk_biz_id: Number(props.bizId),
          alert_id: props.alertId,
          issue_id: issueId,
        },
        { needMessage: false }
      );
      resultMode.value = 'link';
      resultIssueId.value = issueId;
      resultIssueName.value = issueName;
      resultIssueFallback.value = null;
      resultExpectedResolveTime.value = null;
      resultRemindReceiverNames.value = [];
      resultShieldRequested.value = false;
      resultShieldDisplay.value = {
        dimensions: '--',
        enabled: false,
        end_time: '',
        strategy: '--',
      };
      resultShieldError.value = null;
      resultShow.value = true;
    } catch (error) {
      handleLinkError(error);
    } finally {
      submitLoading.value = false;
    }
  }

  /** 仅隐藏结果弹窗 */
  function hideResult() {
    resultShow.value = false;
  }

  /** 清空结果弹窗数据 */
  function clearResultState() {
    resultShow.value = false;
    resultMode.value = 'link';
    resultIssueId.value = '';
    resultIssueName.value = '';
    resultIssueFallback.value = null;
    resultExpectedResolveTime.value = null;
    resultRemindReceiverNames.value = [];
    resultShieldRequested.value = false;
    resultShieldDisplay.value = {
      dimensions: '--',
      enabled: false,
      end_time: '',
      strategy: '--',
    };
    resultShieldError.value = null;
    submitError.value = false;
    resetCreateRequestId();
  }

  /** 重置提交状态 */
  function resetSubmitState() {
    submitLoading.value = false;
    clearResultState();
  }

  return {
    submitLoading,
    resultShow,
    resultMode,
    resultIssueId,
    resultIssueName,
    resultIssueFallback,
    resultExpectedResolveTime,
    resultRemindReceiverNames,
    resultShieldRequested,
    resultShieldDisplay,
    resultShieldError,
    submitError,
    clearSubmitError,
    submitCreate,
    submitLink,
    hideResult,
    clearResultState,
    resetSubmitState,
  };
}

/** 生成幂等请求 ID */
function generateClientRequestId(): string {
  if (typeof window !== 'undefined' && typeof window.crypto?.randomUUID === 'function') {
    return window.crypto.randomUUID();
  }
  return `followup-${Date.now()}-${Math.random().toString(16).slice(2, 10)}${Math.random().toString(16).slice(2, 10)}`;
}

/** 从错误/响应层级中提取首个数值型业务码 */
function pickNumericCode(...values: unknown[]): null | number {
  for (const value of values) {
    if (value === null || value === undefined || value === '') continue;
    const code = Number(value);
    if (Number.isFinite(code)) return code;
  }
  return null;
}
