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
import { restoreApplicationQueryState } from './application-query';

import type { ApplicationQueryState } from '../types';
import type { ProfilingApplicationSnapshot, ProfilingExploreBridgeProps } from '../types/apm';

/** 只同步分析条件。非时间对比时不写入随 now 变化的边界，避免定时刷新反复改写宿主路由。 */
export function getApplicationSnapshot(state: ApplicationQueryState): ProfilingApplicationSnapshot {
  return {
    dataType: state.dataType,
    aggregation: state.aggregation,
    mode: state.mode,
    where: state.where,
    commonWhere: state.commonWhere,
    comparisonWhere: state.comparisonWhere,
    comparisonCommonWhere: state.comparisonCommonWhere,
    baselineRange: state.baselineRange,
    comparisonRange: state.comparisonRange,
    resolvedTimeRange: state.mode === 'time' ? state.resolvedTimeRange : null,
    view: { ...state.view, tab: 'application' },
  };
}

/** 快照来自 URL，不能让它覆盖当前业务下的服务、宿主时间或切到业务级页签。 */
export function restoreApmQuery(
  context: ProfilingExploreBridgeProps,
  snapshot?: ProfilingApplicationSnapshot
): ApplicationQueryState {
  const state = restoreApplicationQueryState(snapshot, context.timezone);
  return {
    ...getApplicationSnapshot(state),
    appName: context.appName,
    serviceName: context.serviceName,
    timeRange: [...context.timeRange],
    timezone: context.timezone,
    refreshInterval: context.refreshInterval,
  };
}
