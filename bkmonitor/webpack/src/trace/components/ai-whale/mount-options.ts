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
import type { h, VNode } from 'vue';

import type { ChatContainer, MessageSlotProps } from '@blueking/chat-x';
import type { AiWhaleInstance, AiWhaleMountOptions } from 'monitor-pc/components/ai-whale/types';

export type AiWhaleAppOptions = AiWhaleMountOptions & {
  renderers?: AiWhaleRenderers;
  /** 独立告警详情只提供划词和页面诊断入口。全局悬浮球和快捷键由主站管理。 */
  standalone?: boolean;
};

/** 仅可信挂载方持有渲染钩子。通过 h 构造 Vue3 节点，不让 Vue2 壳和微前端共享组件实例。 */
export type AiWhaleRenderers = Pick<
  ChatProps,
  'getSideRenderComponent' | 'getSideTabRenderComponent' | 'onCustomTabChange'
> & {
  codeHeader?: (createElement: typeof h, props: { language: string; token: unknown[] }) => VNode;
  headerActions?: (createElement: typeof h) => VNode;
  headerLeft?: (createElement: typeof h) => VNode;
  message?: (createElement: typeof h, props: MessageSlotProps & { renderDefault: () => VNode }) => VNode;
  welcome?: (createElement: typeof h, props: { openingRemark?: string; welcomeTitle?: string }) => VNode;
};

/** 主站只引用挂载契约，避免 Vue2 的 JSX 类型检查加载整个 Vue3 渲染实现。 */
export type MountAiWhale = (el: HTMLElement, options: AiWhaleAppOptions) => AiWhaleInstance;

type ChatProps = InstanceType<typeof ChatContainer>['$props'];
