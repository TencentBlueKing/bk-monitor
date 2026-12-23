import type { IssueStatusType } from '../../../../alarm-issues/typing/constants';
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
import type {
  LinkExistingIssueItem,
  LinkExistingIssueRemindReceiver,
} from '../../../../components/link-existing-issue/link-existing-issue';

/** 告警屏蔽覆盖项 */
export interface AlertCoverageItem {
  alert_id?: number | string;
  effective_shield_status?: boolean | null | number | string;
}

/** 告警已关联 Issue 项 */
export interface AlertIssueItem {
  assignee?: string[];
  expected_resolve_time?: null | number;
  id: string;
  is_overdue?: boolean;
  name: string;
  redirected_from?: null | string;
  remind_receivers?: LinkExistingIssueRemindReceiver[];
  status: IssueStatusType;
  status_display?: string;
}

/** 告警已关联 Issue 响应 */
export interface AlertIssuesResponse {
  alert_found?: boolean;
  issues?: AlertIssueItem[];
  partial_errors?: string[];
  read_partial?: boolean;
}

/** 跟进方式 */
export type FollowMode = 'create' | 'link';

/** 弹窗基础 props */
export interface FollowUpDialogProps {
  alertId: string;
  bizId: number | string;
  isShow: boolean;
}

/** 表单/摘要组件校验句柄 */
export interface FollowUpValidationHandle {
  validate: () => boolean;
}

/** 底部操作栏形态 */
export type FooterVariant = 'form' | 'summary' | 'summary-link';

/** 屏蔽查询响应 */
export interface IssueShieldsResponse {
  alerts_coverage?: AlertCoverageItem[];
}

/** 关联告警响应 */
export interface LinkAlertResponse {
  already_linked?: boolean;
  associated?: boolean;
  status?: string;
}

/** 视图模式 */
export type ViewMode = 'form' | 'summary';

export type { LinkExistingIssueItem, LinkExistingIssueRemindReceiver };
