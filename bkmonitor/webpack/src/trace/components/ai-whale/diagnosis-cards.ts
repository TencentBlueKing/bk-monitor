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
import { type FunctionalComponent, h } from 'vue';

import type { AlertConclusionData, ContentValue } from '@blueking/ai-whale-cards';
import type { GenerativeUI } from '@blueking/chat-x';

/** Markdown 行内链接和字段跳转共用同一出口。相对路径以当前页面为基准，禁止协议相对地址。 */
export function resolveCardLink(target: string, base: string) {
  const value = target.trim();
  if (!value || value.startsWith('//') || value.includes('\\') || /[\u0000-\u001f]/.test(value)) return '';
  try {
    const url = new URL(value, base);
    if (url.username || url.password || (url.protocol !== 'https:' && url.protocol !== 'http:')) return '';
    return url.href;
  } catch {
    return '';
  }
}

const entityName = (text: string) =>
  text.replace(
    /\$\{(?:APMService|BcsCluster|BcsNamespace|BcsWorkload|BcsService|BcsPod|BkNodeHost|Alert|Strategy):([^{}\n]+)\}/g,
    '$1'
  );

/** 在标准注册器的展示层处理实体，避免改写会话中的卡片原文或丢失卡片的只读状态。 */
export function adaptDiagnosisCards(registry: GenerativeUI['registry']) {
  function adapt<T>(name: string, display: (data: T) => T) {
    const card = registry[name];
    type Element = { props: { data: T } };
    const render: FunctionalComponent<{ element: Element }> = ({ element }, { attrs, slots }) =>
      h(
        card,
        { ...attrs, element: { ...element, props: { ...element.props, data: display(element.props.data) } } },
        slots
      );
    registry[name] = render;
  }

  adapt<AlertConclusionData>('alert.conclusion', data => ({
    ...data,
    fields: data.fields.map(field => ({ ...field, value: displayContent(field.value) })),
  }));
  for (const name of ['alert.dimension', 'alert.trace', 'alert.log', 'alert.event']) {
    adapt<{ summary?: ContentValue }>(name, data =>
      data.summary === undefined ? data : { ...data, summary: displayContent(data.summary) }
    );
  }
}

// 只处理诊断正文中的实体名。format、引用、交互以及日志样例等原始证据都交给卡片包处理。
function displayContent(value: ContentValue): ContentValue {
  if (typeof value === 'string') return entityName(value);
  if (value.format === 'json') return value;
  return { ...value, content: entityName(value.content) };
}
