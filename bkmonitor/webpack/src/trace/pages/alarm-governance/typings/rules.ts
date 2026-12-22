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
/**
 * 草稿的校验反馈集合
 * @description 组级反馈与按行标识索引的规则级反馈分开存放
 */
export interface DraftErrors {
  /** 无法定位到单个控件的表单级反馈 */
  form?: string;
  /** 组级字段的反馈 */
  group: GroupErrors;
  /** 按草稿行标识索引的规则级反馈 */
  rows: Map<string, RuleErrors>;
}

/**
 * 规则组字段的校验反馈
 * @description 仅记录存在错误的字段，取值可直接展示
 */
export type GroupErrors = Partial<Record<'name' | 'priority' | 'rules', string>>;

/**
 * 规则单元格的校验反馈
 * @description 用于表格单元格级别的错误标注
 */
export interface RuleCellErrors {
  /** 处理方式相关的反馈 */
  actions?: string;
  /** 匹配条件相关的反馈 */
  conditions?: string;
  /** 启用状态相关的反馈 */
  enabled?: string;
}

/**
 * 规则字段的校验反馈
 * @description 仅记录存在错误的字段，取值可直接展示；批改时按字段范围裁剪
 */
export type RuleErrors = Partial<
  Record<
    | 'alertChatIds'
    | 'analysis'
    | 'conditions'
    | 'enabled'
    | 'groupId'
    | 'incidentChatIds'
    | 'legacy'
    | 'modes'
    | 'process'
    | 'remark'
    | 'scopes'
    | 'severity'
    | 'tags'
    | 'teams'
    | 'upgradeInterval'
    | 'upgradeTeams',
    string
  >
>;

/**
 * 搜索时可用的展示名称映射
 * @description 让关键字既能匹配原始 ID 与值，也能匹配字段别名和候选项名称
 */
export interface SearchLabels {
  /** 字段到别名信息的映射 */
  fieldMap: Map<string, { alias?: string }>;
  /** 流程 ID 到展示名称的映射 */
  processes: Map<number, string>;
  /** 告警组 ID 到展示名称的映射 */
  teams: Map<number, string>;
  /** 字段与值到展示名称的二级映射 */
  valueNames: Map<string, Map<string, string>>;
}
