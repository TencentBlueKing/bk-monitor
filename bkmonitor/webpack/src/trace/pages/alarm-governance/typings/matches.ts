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
import type { groupMatches } from '../utils/matches';
import type { HistoryMetaDTO, HistoryRuleSnapshot } from './api';
import type { Condition, Rule, Sample } from './models';

/** 历史规则组的单个版本，保留建档时的名称、优先级及匹配明细。 */
export interface HistoryGroup {
  id: number;
  matches: HistoryMatch[];
  /** 历史组名称缺失时展示组 ID。 */
  name: string;
  /** 历史优先级，缺失时排序置后。 */
  priority: null | number;
}

/** 历史规则版本及其对应的告警样本。 */
export interface HistoryMatch {
  /** 建档时的条件。缺省表示条件不可用，空数组表示快照中没有条件。 */
  conditions?: Condition[];
  id: number;
  /** 合并后的三类样本，通过各自的 state 保留原归类。 */
  samples: HistorySample[];
  /** 缺快照时只允许展示历史 ID 与样本。 */
  snapshot?: HistoryRuleSnapshot;
}

/** 同一查询窗口的历史快照和完整性信息。 */
export interface HistoryResult {
  groups: HistoryGroup[];
  meta: HistoryMetaDTO;
}

/** 历史平铺行。effective 表示当前页签生效，sample.state 表示规则在告警上的整体状态。 */
export interface HistoryRow extends Omit<MatchRow, 'priority' | 'rule' | 'sample'> {
  /** 区分历史与调试行的排序和展示。 */
  history: true;
  priority: null | number;
  rule: HistoryMatch;
  sample: HistorySample;
}

/** 建档时的命中证据，疑似命中与确认压制分别保留。 */
export interface HistorySample extends Pick<
  Sample,
  'actions' | 'blockedScopes' | 'content' | 'id' | 'name' | 'noiseScopes' | 'severity' | 'suppressed'
> {
  /** 是否入选等级或标签调整。缺省时表示未知或不适用。 */
  attributesSelected?: boolean;
  /** 用于告警内容前缀图标，缺失时仍可查看告警存档。 */
  dataType?: string;
  /** 后端对该告警在当前规则下的归类。 */
  state: HistorySampleState;
  /** 告警时间，单位为秒，用于查询窗口、表格展示和排序。 */
  time: number;
}

/** 规则在单条告警上的生效、压制或未知状态。 */
export type HistorySampleState = 'effective' | 'suppressed' | 'unknown';

/**
 * 结果列表的单行数据
 * @description 由规则与告警样本组合而成，携带所在组的展示信息
 */
export interface MatchRow {
  /** 该行是否生效 */
  effective: boolean;
  /** 所属规则组 ID，尚无 ID 的组为 null */
  groupId: null | number;
  /** 所属规则组名称 */
  groupName: string;
  /** 行的稳定标识，由组、规则、样本和下标拼成 */
  key: string;
  /** 所属规则组优先级 */
  priority: number;
  /** 关联的草稿规则对象引用 */
  rule: Rule;
  /** 关联的告警样本 */
  sample: Sample;
}

/**
 * 分组后结果组的类型
 * @description 由 groupMatches 的返回值元素推导，附带按规则聚合的行集合
 */
export type ResultGroup = ReturnType<typeof groupMatches>[number];

/** 历史与调试共用表格所接受的结果行。 */
export type ResultRow = HistoryRow | MatchRow;
