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
import { computed, defineComponent } from 'vue';
import type { PropType } from 'vue';

import './selector-panel.scss';

/** 目标元素 Selector 悬浮面板的 tippy 主题 */
export const SELECTOR_PANEL_THEME = 'light padding-0 rum-selector-panel-popover';

/**
 * 目标元素 Selector 悬浮面板：完整 Selector 代码块 + 「DOM 层级 · 从外到内」节点列表，
 * 最后一项为目标元素。RUM 检索表格与链路上下文事件列表共用。
 * 面板由 tippy content 在独立容器中渲染，不依赖组件实例上下文，文案取全局 i18n。
 */
export const SelectorPanel = defineComponent({
  name: 'RumSelectorPanel',
  props: {
    /** 完整 Selector */
    selector: {
      type: String,
      required: true,
    },
    /** DOM 层级分段（从外到内），缺省时按 selector 顶层 > 拆分 */
    path: {
      type: Array as PropType<string[]>,
      default: undefined,
    },
  },
  setup(props) {
    /** 只按顶层 > 切分，段内空格（如 ::shadow）保持原样，避免破坏 selector 语义 */
    const segments = computed(() =>
      props.path?.length
        ? props.path
        : props.selector
            .split('>')
            .map(value => value.trim())
            .filter(Boolean)
    );

    return () => (
      <div class='rum-selector-panel'>
        <div class='selector-panel-title'>{window.i18n.t('目标元素 Selector')}</div>
        <div class='selector-panel-content'>
          <div class='selector-panel-section-title'>{window.i18n.t('完整 Selector')}</div>
          <code class='selector-panel-selector'>{props.selector}</code>
          <div class='selector-panel-section-title'>{window.i18n.t('DOM 层级 · 从外到内')}</div>
          <ol class='selector-panel-path'>
            {segments.value.map((value, index) => {
              const isTarget = index === segments.value.length - 1;
              return (
                <li
                  key={`${index}:${value}`}
                  class={{ 'is-target': isTarget }}
                >
                  <span
                    class='selector-panel-path-dot'
                    aria-hidden='true'
                  />
                  {value}
                  {isTarget && (
                    <span class='selector-panel-marker'>
                      <i class='icon-monitor icon-last-one' />
                      {window.i18n.t('目标元素')}
                    </span>
                  )}
                </li>
              );
            })}
          </ol>
        </div>
      </div>
    );
  },
});
