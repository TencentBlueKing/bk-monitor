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
import type { MaybeRef } from 'vue';

import type { ResultAlertDetailsState } from './alert-content';
import type { ResultRow } from './matches';
import type { TimeWindow } from './models';

/** 结果抽屉补查告警存档所需的查询上下文。 */
export interface ResultAlertDetailsOptions {
  /** 当前业务，变化时取消上一业务的请求并清空缓存。 */
  bizId: MaybeRef<number>;
  /** 命中结果刷新时暂停补查，等待新一轮表格行。 */
  queryLoading: MaybeRef<boolean>;
  /** 实际查询窗口，在样本和告警 ID 都无法提供时间时使用。 */
  range: MaybeRef<TimeWindow | undefined>;
}

/** 供结果表格和告警浮层使用的存档补查方法。 */
export interface UseResultAlertDetailsReturn {
  /** 读取字符串告警 ID 对应的状态，尚未进入批次时返回 undefined。 */
  getAlert(id: string): ResultAlertDetailsState | undefined;
  /** 将状态为 error 的告警放回下一批待查集合。 */
  retry(id: string): void;
  /** 登记排序和截取后实际展示的行，空数组表示注销子表。 */
  setRows(table: symbol, rows: ResultRow[]): void;
}
