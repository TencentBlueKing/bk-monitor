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
import { getUrlHashValue } from 'monitor-common/utils/url';
import {
  type AIBluekingShortcut,
  type ComponentConfig,
  AI_BLUEKING_SHORTCUTS,
  AI_BLUEKING_SHORTCUTS_ID,
} from 'monitor-pc/components/ai-whale/types';
import { isPromQL } from 'monitor-pc/utils/promql-detector';

import type { Shortcut } from '@blueking/chat-x';

/** 这些指令是一次性分析，放到临时会话里，不污染当前对话 */
const TEMPORARY_SESSION_SHORTCUT_IDS: string[] = [
  AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS,
  AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS,
  AI_BLUEKING_SHORTCUTS_ID.GENERATE_DASHBOARD,
];

export type ShortcutValues = Record<string, unknown>;

export const isTemporarySessionShortcut = (shortcut: AIBluekingShortcut) =>
  TEMPORARY_SESSION_SHORTCUT_IDS.includes(shortcut.id);

/** Trace 分析的应用名和业务取自当前页面 */
export const withPageDefaults = (shortcut: AIBluekingShortcut): AIBluekingShortcut => {
  if (shortcut.id !== AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS) return shortcut;
  return {
    ...shortcut,
    components: shortcut.components.map(component => {
      if (component.default) return component;
      if (component.key === 'app_name') return { ...component, default: getUrlHashValue('app_name') || '' };
      if (component.key === 'bk_biz_id') return { ...component, default: window.bk_biz_id || window.cc_biz_id };
      return component;
    }),
  };
};

/** 划词内容回填到指令的第一个回填字段 */
export const fillSelectedText = (shortcut: AIBluekingShortcut, text: string): AIBluekingShortcut => {
  const target = shortcut.components.find(component => component.fillBack);
  if (!target || !text) return shortcut;
  return {
    ...shortcut,
    components: shortcut.components.map(component =>
      component === target ? { ...component, default: text } : component
    ),
  };
};

const toChatComponent = (component: ComponentConfig) => ({
  default: component.default as string,
  fillBack: component.fillBack,
  key: component.key,
  name: String(component.name),
  options: component.options,
  placeholder: String(component.placeholder ?? ''),
  required: component.required,
  type: component.type,
});

export const toChatShortcut = (shortcut: AIBluekingShortcut): Shortcut => {
  const components = shortcut.components.filter(component => !component.hide);
  return {
    components: components.map(toChatComponent),
    formModel: Object.fromEntries(components.map(component => [component.key, component.default ?? ''])),
    icon: shortcut.iconRender,
    id: shortcut.id,
    name: String(shortcut.name),
  } as Shortcut;
};

/** 划词弹窗只展示适用于所选文本的指令 */
export const getSelectionShortcuts = (text: string) =>
  AI_BLUEKING_SHORTCUTS.filter(shortcut => {
    if (shortcut.id === AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS) return /^[0-9a-f]{32}$/.test(text);
    if (
      shortcut.id === AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS ||
      shortcut.id === AI_BLUEKING_SHORTCUTS_ID.GENERATE_DASHBOARD
    ) {
      return false;
    }
    if (shortcut.id === AI_BLUEKING_SHORTCUTS_ID.PROMQL_HELPER && text) return isPromQL(text);
    return true;
  });

/** 指令消息：正文是指令名，参数放在 property.extra 供后端渲染提示词、前端回显 */
export const buildShortcutMessage = (shortcut: AIBluekingShortcut, formValues: ShortcutValues = {}) => {
  const values: ShortcutValues = {
    ...Object.fromEntries(shortcut.components.map(component => [component.key, component.default ?? ''])),
    ...formValues,
  };
  const label = (component: ComponentConfig) => String(component.name || component.key);
  return {
    content: String(shortcut.name),
    property: {
      extra: {
        cite: {
          data: shortcut.components
            .filter(component => !component.hide)
            .map(component => ({ key: label(component), value: String(values[component.key] ?? '') })),
          title: String(shortcut.name),
          type: 'structured' as const,
        },
        command: shortcut.id,
        context: shortcut.components.map(component => ({
          [component.key]: values[component.key] ?? '',
          __key: component.key,
          __label: label(component),
          __value: values[component.key] ?? '',
          context_type: component.type,
        })),
      },
    },
  };
};

/** 从历史指令消息里取回参数，用于编辑后重发 */
export const getShortcutValues = (property?: Record<string, any>): ShortcutValues =>
  Object.fromEntries(
    (property?.extra?.context || []).map((item: { __key: string; __value: unknown }) => [item.__key, item.__value])
  );
