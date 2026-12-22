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
import type { SaveDraftDTO, SaveResultDTO } from './api';
import type { HistoryResult } from './matches';
import type { GroupData, Lookups, MatchGroup, Rule, RuleGroup, TimeWindow } from './models';
import type { useMatchRuleFields } from '@/hooks/use-match-rule-fields';

/**
 * 当前空间的操作权限集合
 * @description 分别控制规则查看、规则管理与告警组候选拉取
 */
export interface Access {
  /** 是否允许管理规则 */
  manage: boolean;
  /** 是否允许查看告警组 */
  teams: boolean;
  /** 是否允许查看规则 */
  view: boolean;
}

/**
 * 告警治理的数据源接口
 * @description 声明权限、目录、历史查询、调试预览、写入与回读所需的操作。
 * `history` 读取建档时的历史命中快照，`debug` 根据当前配置或草稿试算。
 */
export interface GovernanceSource {
  /** 可选的资源管理页入口地址，缺失时不展示跳转链接 */
  resourceUrl?: string;
  /** 新建规则组 */
  create: (group: RuleGroup) => Promise<RuleGroup>;
  /** 创建匹配字段加载器 */
  createFields: () => MatchFields;
  /** 按时间窗口调试草稿或已保存配置 */
  debug: (range: TimeWindow, draft?: GroupData) => Promise<MatchGroup[]>;
  /** 删除规则组 */
  destroy: (id: number) => Promise<void>;
  /** 查询单个规则组详情 */
  group: (id: number) => Promise<RuleGroup>;
  /** 查询规则组列表 */
  groups: () => Promise<RuleGroup[]>;
  /** 查询当前业务在秒级窗口内的建档快照与完整性。取消信号由抽屉按次管理。 */
  history: (range: TimeWindow, signal: AbortSignal) => Promise<HistoryResult>;
  /** 查询下拉候选数据 */
  lookups: (teams: boolean) => Promise<Lookups>;
  /** 查询当前空间的权限集合 */
  permissions: () => Promise<Access>;
  /** 批量查询规则组下的原始规则 */
  rules: (ids: number[]) => Promise<Rule[]>;
  /** 提交整组写入请求 */
  save: (body: SaveDraftDTO) => Promise<SaveResultDTO>;
  /** 模糊查询用户候选 */
  users: (keyword: string, limit: number) => Promise<{ count: number; list: { id: string; name: string }[] }>;
}

/**
 * 匹配字段能力集合
 * @description 从字段加载 hook 的返回值中裁剪出配置页实际使用的字段与取值能力
 */
export type MatchFields = Pick<
  ReturnType<typeof useMatchRuleFields>,
  'fetchAllData' | 'fetchStrategyDimensions' | 'fields' | 'getValueFn' | 'valueMap'
>;
