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
import type { QueryState, SelectionRange, TimeRange } from './index';

/** 宿主已经管理应用、服务和全局时间，地址栏只补齐应用服务检索自身的状态。 */
export type ProfilingApplicationSnapshot = Pick<
  QueryState,
  | 'aggregation'
  | 'baselineRange'
  | 'commonWhere'
  | 'comparisonCommonWhere'
  | 'comparisonRange'
  | 'comparisonWhere'
  | 'dataType'
  | 'mode'
  | 'resolvedTimeRange'
  | 'view'
  | 'where'
>;

export interface ProfilingExploreBridgeProps {
  appName: string;
  bizId: number;
  exploreQuery?: ProfilingApplicationSnapshot;
  lockTimeRange: boolean;
  readonly: boolean;
  refreshImmediate: string;
  refreshInterval: number;
  serviceName: string;
  timeRange: TimeRange;
  timezone: string;
}

export interface ProfilingExploreHandle {
  unmount: () => void;
  update: (props: Partial<ProfilingExploreBridgeProps>) => void;
}

export interface ProfilingExploreMountOptions {
  props: ProfilingExploreBridgeProps;
  onEvent: (...args: ['queryChange', ProfilingApplicationSnapshot] | ['timeRangeChange', SelectionRange]) => void;
}
