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

import type { IssueStatusType } from '../../../../alarm-issues/typing/constants';
import type { LinkExistingIssueRemindReceiver } from '../../../../components/link-existing-issue/link-existing-issue';
import type { IDimension } from '../../../../typings';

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

/** 新建 Issue 完成态弹窗展示信息 */
export interface CreateIssueDisplayInfo {
  remind_receiver_names: string[];
  shield: {
    dimensions: string;
    enabled: boolean;
    end_time: string;
    strategy: string;
  };
}

/** 新建 Issue 表单提交数据（字段与 create_from_alert 契约对齐） */
export interface CreateIssueFormData {
  expected_resolve_time: null | number;
  remind_receivers: CreateIssueRemindReceiver[];
  shield: CreateIssueShieldPayload;
}

/** 新建 Issue 超时通知提醒人项 */
export interface CreateIssueRemindReceiver {
  /** 展示名称（仅用于完成态展示） */
  display_name?: string;
  id: number | string;
  type: 'group' | 'user';
}

/** 从告警新建 Issue 请求体 */
export interface CreateIssueRequest {
  alert_id: string;
  bk_biz_id: number;
  client_request_id?: string;
  expected_resolve_time: null | number;
  remind_receivers: Array<{ id: number | string; type: 'group' | 'user' }>;
  shield: CreateIssueShieldPayload;
}

/** 从告警新建 Issue 响应 */
export interface CreateIssueResponse {
  assignee?: string[];
  associated?: boolean;
  bk_biz_id?: number;
  created?: boolean;
  expected_resolve_time?: null | number;
  issue_id: string;
  name?: string;
  remind_receivers?: Array<{ id: number | string; type: 'group' | 'user' }>;
  shield_result?: CreateIssueShieldResult;
  source?: string;
  status?: string;
}

/** 新建 Issue 快捷屏蔽周期配置 */
export interface CreateIssueShieldCycleConfig {
  begin_time: string;
  day_list: number[];
  end_time: string;
  type: number;
  week_list: number[];
}

/** 新建 Issue 快捷屏蔽请求体 */
export interface CreateIssueShieldPayload {
  begin_time?: string;
  cycle_config?: CreateIssueShieldCycleConfig;
  description?: string;
  dimension_conditions?: IssueDimensionCondition[];
  dimension_keys?: string[];
  enabled: boolean;
  end_time?: string;
  notice_config?: Record<string, unknown>;
  shield_notice?: boolean;
}

/** 新建 Issue 响应中快捷屏蔽结果 */
export interface CreateIssueShieldResult {
  error?: null | string;
  requested?: boolean;
  shield_id?: null | number;
  status?: string;
}

/** 跟进方式 */
export type FollowMode = 'create' | 'link';

/** 告警详情中新建 Issue 模块依赖的字段 */
export interface FollowUpAlertDetail {
  /** 告警负责人 */
  appointee?: string[];
  description?: string;
  dimensions?: IDimension[];
  strategy_id?: number | string;
  strategy_name?: string;
  extra_info?: {
    strategy?: {
      id?: number | string;
      name?: string;
    };
  };
}

/** 底部操作栏按钮配置 */
export interface FollowUpDialogFooterButton {
  className?: string;
  disabled?: boolean;
  key: string;
  label: string;
  loading?: boolean;
  primary?: boolean;
  onClick: () => void;
}

/** 底部操作栏配置 */
export interface FollowUpDialogFooterConfig {
  buttons?: FollowUpDialogFooterButton[];
  cancelDisabled?: boolean;
  cancelLabel?: string;
  footerClass: string;
  submitting?: boolean;
  submittingText?: string;
  onSubmittingCancel?: () => void;
}

/** 弹窗外壳元信息 */
export interface FollowUpDialogMeta {
  className: string;
  title: string;
  width: number;
}

/** 弹窗基础 props */
export interface FollowUpDialogProps {
  alertDetail?: FollowUpAlertDetail | null;
  alertId: string;
  bizId: number | string;
  isShow: boolean;
}

/** 告警跟进弹窗当前展示视图 */
export type FollowUpDialogView =
  | { fromSummary: boolean; kind: 'form' }
  | { kind: 'confirm-create' }
  | { kind: 'result'; mode: FollowUpResultMode }
  | { kind: 'summary'; linkMode: boolean };

/** 结果弹窗来源 */
export type FollowUpResultMode = 'create' | 'link';

/** 表单/摘要组件校验句柄 */
export interface FollowUpValidationHandle {
  getFormData?: () => CreateIssueFormData;
  reset?: () => void;
  validate: () => boolean;
}

/** 可空的表单/摘要校验句柄 */
export type FollowUpValidationHandleRef = FollowUpValidationHandle | null;

/** 告警屏蔽维度条件（DimensionConditionSlz） */
export interface IssueDimensionCondition {
  condition: 'and';
  key: string;
  method: 'eq';
  value: string[];
}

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
