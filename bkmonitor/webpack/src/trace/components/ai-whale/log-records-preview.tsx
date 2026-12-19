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
import { type Component, type PropType, defineComponent, h, shallowRef } from 'vue';

import { useI18n } from 'vue-i18n';

import type { LogRecordsData } from '@blueking/ai-whale-cards';

// 复用公共卡片的趋势图、引用与详情交互。旧会话也按需挂载样本，避免长列表撑开整个对话。
type LogElement = { props: { data: LogRecordsData } };
const previewSize = 3;
export const createLogPreview = (logCard: Component) =>
  defineComponent({
    name: 'WhaleLogPreview',
    inheritAttrs: false,
    props: { element: { required: true, type: Object as PropType<LogElement> } },
    setup(props, { attrs, slots }) {
      const { t } = useI18n();
      const expanded = shallowRef(false);
      return () => {
        const { element } = props;
        const { data } = element.props;
        const { result } = data;
        const { samples, pattern } = result;
        const tokens = Array.isArray(pattern) ? pattern : pattern.tokens;
        const patternText = tokens
          .map(token => token.text)
          .join('')
          .trim();
        const noPattern = !patternText || patternText === '*';
        const visibleSamples = expanded.value ? samples : samples.slice(0, previewSize);
        const display = { ...data, result: { ...result, samples: visibleSamples } };
        return (
          <section class={['whale-log-preview', { 'no-pattern': noPattern }]}>
            {noPattern && <strong>{t('共匹配到 {count} 条日志', { count: result.matchCount })}</strong>}
            {h(logCard, { ...attrs, element: { ...element, props: { ...element.props, data: display } } }, slots)}
            {samples.length > previewSize && (
              <button
                aria-expanded={expanded.value}
                type='button'
                onClick={() => {
                  expanded.value = !expanded.value;
                }}
              >
                {expanded.value ? t('收起样本') : t('展开其余 {count} 条样本', { count: samples.length - previewSize })}
              </button>
            )}
          </section>
        );
      };
    },
  });
