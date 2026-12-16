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

import type { CreateElement } from 'vue';

import { LLM_SESSION_PANEL_TYPE } from './llm_session/constants';
import LlmSession from './llm_session/llm-session';
import { PROFILING_PANEL_TYPE } from './profiling/constants';
import ApmProfilingExplore from './profiling/profiling';

// 两个服务入口共用这份映射，按后端实际返回的面板类型挂载当前页签。
const serviceContents = {
  [LLM_SESSION_PANEL_TYPE]: LlmSession,
  [PROFILING_PANEL_TYPE]: ApmProfilingExplore,
};

export const SERVICE_CONTENT_PANEL_TYPES = Object.keys(serviceContents);

export function getServiceContentSlots(h: CreateElement) {
  return {
    customContent: ({ panelType }: { panelType: keyof typeof serviceContents }) =>
      h(serviceContents[panelType], { key: panelType }),
  };
}
