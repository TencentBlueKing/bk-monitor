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
import { computed, shallowRef } from 'vue';

import { alertIssues } from 'monitor-api/modules/issue';

import { IssueStatusEnum } from '../../../../../alarm-issues/constant';

import type { IssueStatusType } from '../../../../../alarm-issues/typing/constants';
import type { LinkExistingIssueItem } from '../../../../../components/link-existing-issue/link-existing-issue';
import type { AlertIssueItem, AlertIssuesResponse, FollowUpDialogProps } from '../types';

/** 查询已关联 Issue 选项 */
export interface FetchAlertIssuesOptions {
  /** 保留当前活跃 Issue，刷新结果暂未返回刚关联的 Issue 时不切到其他 Issue */
  preserveActive?: boolean;
  /** 是否进入摘要态 */
  summary?: boolean;
}

export type RelatedIssuesFetchOutcome =
  | {
      activeIssueId: string;
      alertFound: boolean;
      readPartial: boolean;
      type: 'success';
    }
  | {
      activeIssueId: string;
      readPartial: boolean;
      summary: boolean;
      type: 'error';
    }
  | { type: 'invalid' };

export function useFollowUpRelatedIssues(props: FollowUpDialogProps) {
  /** 已关联列表加载态 */
  const relatedLoading = shallowRef(false);
  /** 已关联 Issue 列表 */
  const relatedIssues = shallowRef<AlertIssueItem[]>([]);
  /** 是否能定位到告警 */
  const alertFound = shallowRef(true);
  /** 关系信息是否不完整 */
  const readPartial = shallowRef(false);
  /** 摘要态当前展示的 Issue ID */
  const activeSummaryIssueId = shallowRef('');
  /** 已关联 Issue 请求序号 */
  let relatedRequestId = 0;

  /** 已关联 Issue ID 列表 */
  const relatedIssueIds = computed(() => relatedIssues.value.map(item => String(item.id)));

  /** 摘要态当前展示的 Issue */
  const activeSummaryIssue = computed<AlertIssueItem | null>(() => {
    const list = relatedIssues.value;
    if (!list.length) return null;
    return list.find(item => String(item.id) === String(activeSummaryIssueId.value)) || list[0];
  });

  /**
   * @description 用已选 Issue 构造摘要态兜底展示数据（alert_issues 刷新失败时保底展示刚关联的 Issue）
   * @param {LinkExistingIssueItem | null} item - 选择模块回传的 Issue
   * @param {string} issueId - 关联成功 Issue ID
   * @param {string} issueName - 关联成功 Issue 名称
   * @returns {AlertIssueItem | null} 摘要项
   */
  function buildLinkedIssueFallback(
    item: AlertIssueItem | LinkExistingIssueItem | null,
    issueId: string,
    issueName: string
  ): AlertIssueItem | null {
    if (!item && !issueId) return null;
    return {
      id: issueId || String(item?.id || ''),
      name: issueName || item?.name || String(issueId),
      status: (item?.status || IssueStatusEnum.UNRESOLVED) as IssueStatusType,
      status_display: item?.status_display,
      assignee: item?.assignee,
      expected_resolve_time: item?.expected_resolve_time ?? null,
      is_overdue: item?.is_overdue,
      remind_receivers: item?.remind_receivers,
    };
  }

  /** 将刚关联的 Issue 写入摘要列表兜底 */
  function upsertLinkedIssueFallback(
    item: AlertIssueItem | LinkExistingIssueItem | null,
    issueId: string,
    issueName: string
  ) {
    if (!issueId) return;
    const fallback = buildLinkedIssueFallback(item, issueId, issueName);
    if (!fallback) return;
    const exists = relatedIssues.value.some(related => String(related.id) === issueId);
    relatedIssues.value = exists
      ? relatedIssues.value.map(related => (String(related.id) === issueId ? { ...related, ...fallback } : related))
      : [...relatedIssues.value, fallback];
  }

  /** 重置已关联数据并丢弃过期请求 */
  function resetRelatedState() {
    relatedRequestId += 1;
    relatedLoading.value = false;
    relatedIssues.value = [];
    alertFound.value = true;
    readPartial.value = false;
    activeSummaryIssueId.value = '';
  }

  /** 仅丢弃过期已关联请求，不改当前展示数据 */
  function cancelRequest() {
    relatedRequestId += 1;
  }

  /**
   * @description 查询告警已关联 Issue；查询失败不影响后续跟进流程，仅不展示已关联 Issue 状态栏
   * @param {FetchAlertIssuesOptions} options - 查询选项
   * @returns {Promise<RelatedIssuesFetchOutcome | null>} 请求结果；过期响应返回 null
   */
  async function fetchAlertIssues(options: FetchAlertIssuesOptions = {}): Promise<null | RelatedIssuesFetchOutcome> {
    if (!props.bizId || !props.alertId) {
      relatedRequestId += 1;
      relatedIssues.value = [];
      alertFound.value = false;
      readPartial.value = false;
      relatedLoading.value = false;
      return { type: 'invalid' };
    }
    const previousIssues = relatedIssues.value;
    const activeIssueId = String(activeSummaryIssueId.value || '');
    const current = ++relatedRequestId;
    relatedLoading.value = true;
    try {
      const res = await alertIssues<{ alert_id: string; bk_biz_id: number }, AlertIssuesResponse>(
        {
          bk_biz_id: Number(props.bizId),
          alert_id: props.alertId,
        },
        { needMessage: false }
      );
      if (current !== relatedRequestId) return null;
      const found = res?.alert_found !== false;
      alertFound.value = found;
      readPartial.value = !!res?.read_partial;
      let issues = (res?.issues || []) as AlertIssueItem[];
      if (
        options.preserveActive &&
        activeIssueId &&
        issues.length > 0 &&
        !issues.some(item => String(item.id) === activeIssueId)
      ) {
        const activeFallback = previousIssues.find(item => String(item.id) === activeIssueId);
        if (activeFallback) {
          issues = [...issues, activeFallback];
        }
      }
      if (options.summary && readPartial.value && previousIssues.length > 0) {
        const previousMap = new Map(previousIssues.map(item => [String(item.id), item]));
        const mergedMap = new Map<string, AlertIssueItem>();
        for (const item of issues) {
          const previous = previousMap.get(String(item.id));
          mergedMap.set(String(item.id), previous ? { ...previous, ...item } : item);
        }
        for (const item of previousIssues) {
          if (!mergedMap.has(String(item.id))) mergedMap.set(String(item.id), item);
        }
        relatedIssues.value = [...mergedMap.values()];
      } else if (!(options.summary && issues.length === 0 && previousIssues.length > 0)) {
        relatedIssues.value = issues;
      }
      if (!found) {
        relatedIssues.value = [];
        activeSummaryIssueId.value = '';
        return {
          type: 'success',
          alertFound: false,
          readPartial: readPartial.value,
          activeIssueId: '',
        };
      }
      if (options.summary) {
        const ids = relatedIssues.value.map(item => String(item.id));
        if (!ids.includes(String(activeSummaryIssueId.value))) {
          activeSummaryIssueId.value = ids[0] || '';
        }
        return {
          type: 'success',
          alertFound: true,
          readPartial: readPartial.value,
          activeIssueId: activeSummaryIssueId.value,
        };
      }
      activeSummaryIssueId.value = issues.length ? String(issues[0].id) : '';
      return {
        type: 'success',
        alertFound: true,
        readPartial: readPartial.value,
        activeIssueId: activeSummaryIssueId.value,
      };
    } catch {
      if (current !== relatedRequestId) return null;
      if (options.summary) {
        return {
          type: 'error',
          summary: true,
          readPartial: readPartial.value,
          activeIssueId: activeSummaryIssueId.value,
        };
      }
      relatedIssues.value = [];
      readPartial.value = false;
      activeSummaryIssueId.value = '';
      return {
        type: 'error',
        summary: false,
        readPartial: false,
        activeIssueId: '',
      };
    } finally {
      if (current === relatedRequestId) {
        relatedLoading.value = false;
      }
    }
  }

  return {
    relatedLoading,
    relatedIssues,
    alertFound,
    readPartial,
    activeSummaryIssueId,
    relatedIssueIds,
    activeSummaryIssue,
    fetchAlertIssues,
    resetRelatedState,
    cancelRequest,
    upsertLinkedIssueFallback,
  };
}
