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
import type { IDimension } from '../../../../../typings';

/** 新建 Issue 快捷屏蔽表单状态 */
export interface IssueShieldFormState {
  /** 屏蔽原因 */
  description: string;
  /** 保留的维度 key 列表 */
  dimension_keys: string[];
  /** 是否开启处理期间屏蔽 */
  enabled: boolean;
  /** 屏蔽结束时间（Unix 秒），默认跟随 Issue 预期解决时间 */
  end_time: null | number;
  /** 用户是否手动调整过结束时间 */
  end_time_manual: boolean;
}

/** 屏蔽原因最大长度 */
export const SHIELD_DESCRIPTION_MAX_LENGTH = 100;

/** 创建默认屏蔽表单状态 */
export function createDefaultIssueShieldState(
  dimensions: IDimension[] = [],
  endTime: null | number = null,
  description = ''
): IssueShieldFormState {
  return {
    enabled: true,
    dimension_keys: dimensions.map(item => item.key),
    description,
    end_time: endTime,
    end_time_manual: false,
  };
}
