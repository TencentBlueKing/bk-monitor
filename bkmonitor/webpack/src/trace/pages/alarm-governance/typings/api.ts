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
export interface ActionDTO {
  action_id?: number;
  action_type: 'itsm' | 'notice';
  is_enabled?: boolean;
  upgrade_config?: {
    is_enabled: boolean;
    upgrade_interval: number;
    user_groups: number[];
  };
}
export type ActionType = 'ai_analysis' | 'itsm' | 'noise' | 'notice';
export interface AnalysisDTO {
  alert_chat_ids?: string[];
  incident_chat_ids?: string[];
  user_groups?: number[];
}

export interface ConditionDTO {
  condition?: '' | 'and' | 'or';
  field: string;
  method?: Method;
  value: string[];
}

export interface DebugAlertDTO {
  action_types: ActionType[];
  alert_name: string;
  content?: string;
  id: string;
  noise_scopes?: NoiseScope[];
  origin_severity?: number;
  severity?: number;
  suppressed_actions?: Partial<Record<ActionType, string>>;
  suppressed_noise_scopes?: Partial<Record<NoiseScope, string>>;
  dispatch_result?: {
    [key: string]: unknown;
    ai_analysis?: AnalysisDTO | null;
    noise?: boolean;
    noise_scopes?: NoiseScope[];
  };
}

export interface DebugGroupDTO {
  alerts_count: number;
  group_id: null | number;
  group_name: string;
  priority: number;
  rules: (Partial<RuleDTO> & {
    alerts: DebugAlertDTO[];
    is_changed?: boolean;
    suppressed_alerts?: DebugAlertDTO[];
  })[];
}

export interface DispatchDTO {
  ai_analysis?: AnalysisDTO | null;
  noise?: boolean;
  noise_remark?: string;
  noise_scopes?: NoiseScope[];
}

/** A5-v2 草稿预览和 A6-v2 保存共用的请求主体。采样参数只在调用调试接口时追加。 */
export interface DraftDTO {
  assign_group_id?: number;
  bk_biz_id: number;
  group_name: string;
  priority: number;
  rules: RuleDTO[];
  settings: Record<string, unknown>;
}

export interface GroupDTO {
  bk_biz_id: number;
  dispatch_config_version?: number;
  edit_allowed: boolean;
  id: number;
  name: string;
  priority: number;
  settings?: Record<string, unknown>;
  source?: null | string;
  update_time?: null | string;
}

export type Method = 'eq' | 'exclude' | 'include' | 'issuperset' | 'neq' | 'nreg' | 'reg';

export type NoiseScope = 'ai' | 'dispatch';

export interface RuleDTO {
  actions: ActionDTO[];
  additional_tags: { display_key?: string; display_value?: string; key: string; value: string }[];
  alert_severity: number;
  conditions: ConditionDTO[];
  /** 同组原 ID 省略此字段会保留原配置，显式传空对象会关闭扩展配置。 */
  dispatch_config?: DispatchDTO;
  id?: number;
  is_enabled: boolean;
  user_groups: number[];
}

export interface SavedRuleDTO extends RuleDTO {
  assign_group_id: number;
  bk_biz_id: number;
  id: number;
}

/** 保存回执只提供 ID 清单，实际落库的规则内容和组设置需要通过 A2、A8 回读。 */
export interface SaveResultDTO {
  aborted_rules: number[];
  assign_group_id: number;
  bk_biz_id: number;
  rules: number[];
}
