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
import { start } from 'monitor-api/modules/apm_meta';
import { serviceInfo } from 'monitor-api/modules/apm_service';

import type { ProfilingExploreBridgeProps } from '../types/apm';

export const MANAGE_APPLICATION = 'manage_apm_application_v2';

export interface ProfilingServiceStatus {
  applicationId: number;
  canManage: boolean;
  enabled: boolean;
  reported: boolean;
}

export function enableProfiling(applicationId: number, signal: AbortSignal) {
  return start({ application_id: applicationId, type: 'profiling' }, { signal, needMessage: false });
}

/** 服务心跳反映是否曾经上报，不能用当前查询窗口的样本数量判断接入状态。 */
export async function getProfilingServiceStatus(
  { bizId, appName, serviceName }: Pick<ProfilingExploreBridgeProps, 'appName' | 'bizId' | 'serviceName'>,
  signal: AbortSignal
): Promise<ProfilingServiceStatus> {
  const data = await serviceInfo(
    { bk_biz_id: bizId, app_name: appName, service_name: serviceName },
    { signal, needMessage: false }
  );
  const applicationId = Number(data?.application_id);
  if (
    !Number.isSafeInteger(applicationId) ||
    applicationId <= 0 ||
    typeof data.is_enabled_profiling !== 'boolean' ||
    typeof data.is_profiling_data_normal !== 'boolean'
  ) {
    throw new Error('应用服务加载失败，请重试');
  }
  return {
    applicationId,
    canManage: data.permission?.[MANAGE_APPLICATION] === true,
    enabled: data.is_enabled_profiling,
    reported: data.is_profiling_data_normal,
  };
}
