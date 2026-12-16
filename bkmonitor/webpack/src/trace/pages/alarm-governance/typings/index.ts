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
import type { ActionType, AnalysisDTO, DebugAlertDTO, Method, NoiseScope } from './api';

export interface Analysis {
  alertChatIds: string[];
  incidentChatIds: string[];
  /** 旧配置只有原 ID 可原样往返，空对象和空告警组各有含义。 */
  legacy?: AnalysisDTO;
}
export type BatchKey = 'ai' | 'conditions' | 'enabled' | 'process' | 'severity' | 'tags' | 'teams' | 'upgrade';
export interface Candidate {
  disabled?: boolean;
  id: number;
  name: string;
}

export interface Catalog {
  groups: RuleGroup[];
  rules: Rule[];
}

/** 整组替换所需的三份数据。draft 包含未改动和停用的规则，deleted 只记录明确删除的原规则 ID。 */
export interface ChangeSet {
  base: GroupData;
  deleted: number[];
  draft: GroupData;
}

export interface Condition {
  field: string;
  /** 与前一条件的连接关系。首项可为空，字段内部多个值的组合方式由操作符决定。 */
  join: '' | 'and' | 'or';
  method: Method;
  values: string[];
}

export interface GroupData {
  group: RuleGroup;
  rules: Rule[];
}

export interface Lookups {
  processes: Candidate[];
  teams: Candidate[];
}

export interface MatchGroup {
  /** 组内各规则的生效次数之和，同一告警可被多条规则重复计入。 */
  count: number;
  id: null | number;
  matches: MatchRule[];
  name: string;
  priority: number;
}

export interface MatchRule {
  changed: boolean;
  rule: Rule;
  samples: Sample[];
}

export type Mode = 'ai' | 'dispatch' | 'noise';

export interface Rule {
  ai?: Analysis;
  bizId?: number;
  conditions: Condition[];
  dispatch: boolean;
  enabled: boolean;
  groupId?: number;
  id?: number;
  /** 草稿行的稳定标识，用于勾选、撤销和定位校验错误。后端通过 id 识别已有规则。 */
  key: string;
  noise?: { remark: string; scopes: NoiseScope[] };
  notice?: { enabled: boolean; upgrade?: Upgrade };
  /** A2 未返回扩展配置时，同 ID 的普通编辑继续省略该字段。 */
  omitDispatchConfig?: boolean;
  process?: { enabled: boolean; id: number };
  severity: number;
  tagNames?: Record<string, { display_key?: string; display_value?: string }>;
  tags: string[];
  teams: number[];
  unsupported?: boolean;
}

export interface RuleGroup {
  bizId: number;
  editable: boolean;
  id?: number;
  isDefault?: boolean;
  name: string;
  priority: number;
  settings: Record<string, unknown>;
  /** 接口的 dispatch_config_version 表示读写能力，不能用来判断配置是否被他人修改。 */
  version?: number;
}

export interface Sample {
  actions: ActionType[];
  blockedScopes: DebugAlertDTO['suppressed_noise_scopes'];
  content: string;
  id: string;
  /** 本规则在该告警上完全被压制。部分生效的样本仍在生效列表，压制原因按动作或方向记录。 */
  inactive: boolean;
  name: string;
  noiseScopes: NoiseScope[];
  result?: DebugAlertDTO['dispatch_result'];
  severity: number;
  suppressed: DebugAlertDTO['suppressed_actions'];
  time?: number;
}

/** 调试和历史查询使用 Unix 秒，时间选择器的绝对时间使用毫秒。 */
export type TimeWindow = [number, number];

export type Translate = (key: string, values?: Record<string, number | string>) => string;

export interface Upgrade {
  enabled: boolean;
  interval: number;
  teams: number[];
}
