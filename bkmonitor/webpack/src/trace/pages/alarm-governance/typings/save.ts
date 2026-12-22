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
import type { DraftDTO, SaveResultDTO } from './api';
import type { ChangeSet, GroupData, MatchGroup, RuleGroup, Translate } from './models';
import type { DraftErrors } from './rules';
import type { GovernanceSource } from './source';

/**
 * 保存流程上下文
 * @description 固定一次保存任务使用的数据源、业务空间、组列表与失效判定，供预览、建组、写入和回读复用
 */
export interface SaveContext {
  /** 当前业务空间标识 */
  bizId: number;
  /** 保存发起时的规则组列表，用于校验变更合法性 */
  groups: RuleGroup[];
  /** 保存发起时绑定的数据源 */
  source: GovernanceSource;
  /** 国际化翻译函数，用于生成错误提示 */
  t: Translate;
  /** 判断保存任务是否仍有效：数据源未切换、仍有管理权限且请求未中止 */
  active: () => boolean;
}

/**
 * 单个规则组的保存进度与回执
 * @description 每个规则组独立跟踪预览、写入和核验，批量操作中已确认的组不会参与重试；
 * uncertain 表示建组或整组保存可能已生效，重试前需先查明服务端状态
 */
export interface SaveEntry {
  /** A6-v2 已发起且可能生效，后续操作需先核对服务端状态。 */
  attempted?: boolean;
  /** 本次待写入的变更集及原始基线 */
  change: ChangeSet;
  /** 建组成功后回传的已创建规则组 */
  createdGroup?: RuleGroup;
  /** 建组成功后分配到的规则组标识 */
  createdId?: number;
  /** A3 可能已创建规则组，仍需确认组 ID。 */
  createUnknown?: boolean;
  /** 当前阶段的可读错误信息 */
  error?: string;
  /** 接口返回的字段级错误，按草稿行键关联 */
  fieldErrors?: DraftErrors;
  /** 调试得到的命中样本，用于展示保存摘要 */
  preview?: MatchGroup[];
  /** 写入请求返回的结果回执 */
  receipt?: SaveResultDTO;
  /** 调试通过的可写配置快照，与展示用的命中样本分开保存。 */
  reviewed?: DraftDTO;
  /** 回读核验通过后的实际组数据 */
  saved?: GroupData;
  /** 该组当前所处的保存阶段 */
  state: 'confirmed' | 'failed' | 'previewing' | 'ready' | 'saving' | 'uncertain' | 'waiting';
}
