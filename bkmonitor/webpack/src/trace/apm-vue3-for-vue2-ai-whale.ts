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
/**
 * `@blueking/apm-vue3-for-vue2/ai-whale` 的入口：给 Vue2 主站挂载全局唯一的 AI 小鲸。
 * 单独成入口，避免打开小鲸时连带加载告警中心、Trace 检索等整页模块。
 */
import { applyRuntimeClassPrefix, RUNTIME_CLASS_PREFIX } from './common/class-prefix';
import { mountAiWhale as mount } from './components/ai-whale/mount-ai-whale';

import type { AiWhaleMountOptions } from 'monitor-pc/components/ai-whale/types';

import 'monitor-static/icons/monitor-icons.css';
import 'monitor-static/styles/skeleton.scss';

applyRuntimeClassPrefix();

export const mountAiWhale = (el: HTMLElement, options: AiWhaleMountOptions) =>
  mount(el, { ...options, prefix: RUNTIME_CLASS_PREFIX });
