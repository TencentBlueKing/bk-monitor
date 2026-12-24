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
import type { useWorkflow } from '../hooks/use-workflow';
import type { ChangeSet, Rule } from './models';
import type { SaveEntry } from './save';

/**
 * 工作流 composable 的返回值类型
 * @description 由 useWorkflow 的返回结构推导，供编辑器等消费方引用
 */
export type Workflow = ReturnType<typeof useWorkflow>;

/**
 * 行级变更请求的入参
 * @description 用于判断结果未知后的重试是否为同一次请求
 */
export interface RowsRequest {
  /** 需要删除的已保存行标识 */
  deleted: number[];
  /** 编辑器打开时的原始行快照 */
  originals: Rule[];
  /** 编辑后的行，含新增行 */
  updates: Rule[];
}

/**
 * 上次写入结果未知的保存状态
 * @description 重试时复用其中的条目先回读核验，避免重复追加规则或重复建组
 */
export interface UnsettledSave {
  /** 上次未确认成功的全部变更集，同一请求重试时沿用，不再重读基线 */
  changes: ChangeSet[];
  /** 结果未知的条目 */
  entries: SaveEntry[];
  /** 产生这些条目的行级请求，配置页整组保存时为空 */
  request?: RowsRequest;
}
