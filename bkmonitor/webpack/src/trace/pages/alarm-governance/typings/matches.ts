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
import type { Rule, Sample } from './models';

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
