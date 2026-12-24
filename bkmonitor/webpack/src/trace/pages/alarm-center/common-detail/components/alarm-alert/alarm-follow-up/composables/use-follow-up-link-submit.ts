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
import { linkAlert } from 'monitor-api/modules/issue';
import { useI18n } from 'vue-i18n';

import type { FollowUpDialogProps, LinkAlertResponse } from '../types';

export function useFollowUpLinkSubmit(props: FollowUpDialogProps) {
  const { t } = useI18n();

  /** 提交中 */
  const submitLoading = shallowRef(false);
  /** 结果弹窗是否显示 */
  const resultShow = shallowRef(false);
  /** 结果 Issue ID */
  const resultIssueId = shallowRef('');
  /** 结果 Issue 名称 */
  const resultIssueName = shallowRef('');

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
    const errorObj = toRecord(error);
    const data = toRecord(errorObj.data);
    const response = toRecord(errorObj.response);
    const responseData = toRecord(response.data);
    const code = errorObj.code ?? data.code ?? responseData.code;
    if (Number(code) === 3337109) {
      Message({ theme: 'error', message: t('该 Issue 已合并，请关联主 Issue') });
      return;
    }
    const serverMessage = data.message ?? responseData.message ?? errorObj.message;
    Message({
      theme: 'error',
      message:
        typeof serverMessage === 'string' && serverMessage ? `${t('关联失败')}：${serverMessage}` : t('关联失败'),
    });
  }

  /** 提交关联已有 Issue */
  async function submitLink(issueId: string, issueName: string) {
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
      resultIssueId.value = issueId;
      resultIssueName.value = issueName;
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
    resultIssueId.value = '';
    resultIssueName.value = '';
  }

  /** 重置提交状态 */
  function resetSubmitState() {
    submitLoading.value = false;
    clearResultState();
  }

  return {
    submitLoading,
    resultShow,
    resultIssueId,
    resultIssueName,
    submitLink,
    hideResult,
    clearResultState,
    resetSubmitState,
  };
}
