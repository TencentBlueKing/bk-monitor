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
import type { QueryConfig } from 'monitor-pc/pages/query-template/typings';

/** 告警存档补数结果，供结果表的类型图标和只读浮层使用。 */
export interface ResultAlertContent {
  /** 用于选择告警类型图标的数据类型。 */
  dataType?: string;
  /** 存档首项的查询详情，旧告警可能缺失。 */
  detail?: ResultAlertDetail;
}

/** 告警治理只读详情的视图模型。 */
export interface ResultAlertDetail {
  expression?: string;
  name?: string;
  originSql?: string;
  queries: QueryConfig[];
}

/** 单条告警的存档补数状态。空结果仍可提供类型图标，有详情时状态为 ready。 */
export type ResultAlertDetailsState = Pick<ResultAlertContent, 'dataType'> &
  ({ detail: ResultAlertDetail; status: 'ready' } | { status: 'empty' | 'error' | 'loading' | 'permission' });
