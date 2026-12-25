import type { VNode } from 'vue';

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

import type { IUserMessage } from '@blueking/chat-helper';
import type { Shortcut } from '@blueking/chat-x';

/** 这些指令是一次性分析，放到临时会话里，不污染当前对话 */
const TEMPORARY_SESSION_SHORTCUT_IDS: string[] = [
  AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS,
  AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS,
  AI_BLUEKING_SHORTCUTS_ID.GENERATE_DASHBOARD,
];

/** 划词菜单的固定操作，不允许站点指令覆盖。 */
export const CITE_SHORTCUT_ID = 'ai-whale-cite';

export type ShortcutValues = Record<string, unknown>;

export const isTemporarySessionShortcut = (shortcut: Pick<AIBluekingShortcut, 'id'>) =>
  TEMPORARY_SESSION_SHORTCUT_IDS.includes(shortcut.id);

/** 浮窗可能正在查看其他业务的告警，隐藏业务字段始终取实际会话的业务。 */
export const withPageDefaults = (shortcut: AIBluekingShortcut, bizId: null | number): AIBluekingShortcut => {
  const tracing = shortcut.id === AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS;
  return {
    ...shortcut,
    components: shortcut.components.map(component => {
      if (component.key === 'bk_biz_id') {
        return { ...component, hide: true, default: bizId ?? '' };
      }
      if (!tracing || component.default) return component;
      if (component.key === 'app_name') return { ...component, default: getUrlHashValue('app_name') || '' };
      if (component.key === 'trace_id') return { ...component, default: getUrlHashValue('trace_id') || '' };
      return component;
    }),
  };
};

/** Profiling 查询和仪表盘目录由对应页面提供，不在通用菜单中展示空参数入口。 */
export const getInputShortcuts = (shortcuts: AIBluekingShortcut[], bizId: null | number, onHost: boolean) =>
  shortcuts
    .map(item => withPageDefaults(item, bizId))
    .filter(item => {
      if (!isTemporarySessionShortcut(item)) return true;
      if (!onHost) return false;
      const field = (key: string) => item.components.find(component => component.key === key);
      if (item.id === AI_BLUEKING_SHORTCUTS_ID.TRACING_ANALYSIS) return Boolean(field('app_name')?.default);
      if (item.id === AI_BLUEKING_SHORTCUTS_ID.PROFILING_ANALYSIS) return Boolean(field('query_params')?.default);
      return Boolean(field('category')?.options?.length);
    });

/** 划词内容回填到指令的第一个回填字段 */
export const fillSelectedText = (shortcut: AIBluekingShortcut, text: string): AIBluekingShortcut => {
  if (!text) return shortcut;
  const target = shortcut.components.find(
    component => !component.hide && (shortcut.fillBackKey ? component.key === shortcut.fillBackKey : component.fillBack)
  );
  if (!target) return shortcut;
  return {
    ...shortcut,
    formModel: { ...shortcut.formModel, [target.key]: text },
    components: shortcut.components.map(component =>
      component === target ? { ...component, default: text } : component
    ),
  };
};

/** 表单的默认值、发送参数和失败重试统一取值。隐藏的业务字段只允许由宿主提供。 */
const fieldValue = (shortcut: AIBluekingShortcut, field: ComponentConfig, values?: ShortcutValues) => {
  const empty = field.type === 'checkboxGroup' ? [] : field.type === 'switcher' ? false : '';
  if (field.hide) return field.default ?? empty;
  // 下拉框主动清空时会传入 undefined/null，不能把被清掉的默认值再次提交。
  if (values && Object.hasOwn(values, field.key)) return values[field.key] ?? empty;
  return shortcut.formModel?.[field.key] ?? field.default ?? empty;
};

export const invalidField = (shortcut: AIBluekingShortcut, values?: ShortcutValues) =>
  shortcut.components.find(field => {
    if (field.hide) return false;
    const value = fieldValue(shortcut, field, values);
    if (!String(value).trim()) return field.required;
    if (field.type !== 'number') return false;
    const n = Number(value);
    return !Number.isFinite(n) || (field.min != null && n < field.min) || (field.max != null && n > field.max);
  });

export const toChatShortcut = (shortcut: AIBluekingShortcut, values?: ShortcutValues): Shortcut => {
  const components = shortcut.components
    .filter(field => !field.hide)
    .map(field => ({
      key: field.key,
      type: field.type,
      // chat-x 优先用 fillBack 推断必填。回填由上面的业务逻辑处理，表单仅使用真正的 required。
      formItemProps: { label: String(field.name || field.key), required: Boolean(field.required) },
      props: {
        modelValue: fieldValue(shortcut, field, values),
        options: field.options,
        placeholder: String(field.placeholder ?? ''),
        rows: field.rows,
        min: field.min,
        max: field.max,
      },
    }));
  return {
    alias: shortcut.alias,
    components: components as Shortcut['components'],
    formModel: Object.fromEntries(components.map(field => [field.key, field.props.modelValue])),
    icon: shortcut.iconRender || shortcut.icon,
    id: shortcut.id,
    name: String(shortcut.name),
  };
};

/** chat-x 只在提交时发出表单值。通过字段公开的 modelValue 留存编辑进度，不读取组件私有状态。 */
export const toDraftShortcut = (shortcut: AIBluekingShortcut, values?: ShortcutValues) => {
  const form = toChatShortcut(shortcut, values);
  for (const field of form.components || []) {
    if (!field.props) continue;
    Object.assign(field.props, {
      onVnodeUpdated: (node: VNode) => {
        if (form.formModel && node.props && 'modelValue' in node.props) {
          const value = node.props.modelValue;
          form.formModel[field.key] = Array.isArray(value) ? [...value] : value;
        }
      },
    });
  }
  return form;
};

export const resolveShortcuts = (site: AIBluekingShortcut[], supplied?: AIBluekingShortcut[]) => {
  const items = supplied === undefined ? [...AI_BLUEKING_SHORTCUTS, ...site] : supplied.length ? supplied : site;
  const unique = new Map<string, AIBluekingShortcut>();
  for (const item of items) {
    if (
      !item?.id ||
      item.id === CITE_SHORTCUT_ID ||
      !item.name ||
      !Array.isArray(item.components) ||
      unique.has(item.id)
    )
      continue;
    unique.set(item.id, item);
  }
  return Array.from(unique.values());
};

export const getSelectionShortcuts = (text: string, shortcuts = AI_BLUEKING_SHORTCUTS) =>
  shortcuts.filter(shortcut => {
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
export const buildShortcutMessage = (
  shortcut: AIBluekingShortcut,
  formValues: ShortcutValues = {},
  selectedText?: string
) => {
  const values: ShortcutValues = Object.fromEntries(
    shortcut.components.map(component => [component.key, fieldValue(shortcut, component, formValues)])
  );
  const label = (component: ComponentConfig) => String(component.name || component.key);
  return {
    content: String(shortcut.name),
    property: {
      extra: {
        cite: selectedText || {
          data: shortcut.components
            .filter(component => !component.hide)
            .map(component => ({ key: label(component), value: String(values[component.key] ?? '') })),
          title: shortcut.alias || String(shortcut.name),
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

type MessageProperty = IUserMessage['property'];

export const getShortcutValues = (property?: MessageProperty): ShortcutValues => {
  const context = property?.extra?.context;
  if (!Array.isArray(context)) return {};
  return Object.fromEntries(
    context.flatMap(item => (typeof item?.__key === 'string' ? [[item.__key, item.__value]] : []))
  );
};

// 站点指令是扁平字段，chat-x 的历史快照则将控件属性、表单属性分别保存。只读取允许参与编辑的字段。
type SnapshotField = ComponentConfig & {
  formItemProps?: { label?: string; required?: boolean };
  props?: Pick<ComponentConfig, 'default' | 'max' | 'min' | 'options' | 'placeholder' | 'rows'> & {
    modelValue?: ComponentConfig['default'];
  };
};

/** 编辑按原轮次的字段定义重建。不能把同名的新指令字段悄悄套在历史数据上。 */
export const resolveHistoricalShortcut = (
  property: MessageProperty,
  shortcuts: AIBluekingShortcut[],
  bizId: null | number
) => {
  const { command, shortcut } = property?.extra ?? {};
  const snapshot = shortcut as AIBluekingShortcut | undefined;
  const original =
    snapshot?.name && Array.isArray(snapshot.components) && snapshot.components.every(field => field?.key)
      ? { ...snapshot, id: command || snapshot.id }
      : shortcuts.find(item => item.id === command);
  if (!original?.id) return;
  const previous = getShortcutValues(property);
  return withPageDefaults(
    {
      ...original,
      components: original.components.map((field: SnapshotField) => ({
        key: field.key,
        type: field.type,
        hide: field.hide,
        name: field.formItemProps?.label ?? field.name,
        required: field.formItemProps?.required ?? field.required,
        options: field.props?.options ?? field.options,
        placeholder: field.props?.placeholder ?? field.placeholder,
        min: field.props?.min ?? field.min,
        max: field.props?.max ?? field.max,
        rows: field.props?.rows ?? field.rows,
        default: (previous[field.key] ??
          field.props?.modelValue ??
          field.props?.default ??
          field.default) as ComponentConfig['default'],
      })),
    },
    bizId
  );
};
