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
import { type VNode, computed, defineComponent, render } from 'vue';

import { useI18n } from 'vue-i18n';

import { ENABLED_TABLE_CONDITION_MENU_CLASS_NAME } from '../../../../../trace-explore/components/trace-explore-table/constants';
import CollapseArrayCell from '../collapse-array-cell/collapse-array-cell';

import './action-target-cell.scss';

/**
 * 目标元素单元格：SDK 上报的 selector 是字符串，按顶层 > 切分为路径分段，
 * 按「<分段> <分段> +N」展示（元素之间不再拼接 >）；整块路径可点开条件菜单，
 * 悬浮时展示完整 Selector 与 DOM 层级。
 * 折叠、溢出测量与条件菜单取值都复用 CollapseArrayCell，单元格只负责切分 selector、收敛悬浮热区与弹层。
 */
export default defineComponent({
  name: 'RumActionTargetCell',
  props: {
    /** SDK 上报的完整选择器，按顶层 > 切分为路径分段展示。 */
    selector: { type: String, required: true },
    /** 当前列 id：条件菜单据此回取选择器原值。 */
    colId: { type: String, default: undefined },
    /** 当前记录的表格行标识。 */
    rowId: { type: String, required: true },
  },
  /**
   * @description 将 selector 切分为展示用的路径分段，并准备 Selector 弹层内容。
   * @param props 完整选择器、列 id 与行标识
   * @returns 切分后的路径分段、弹层内容渲染函数与国际化函数
   */
  setup(props) {
    const { t } = useI18n();
    const title = computed(() => t('目标元素 Selector'));
    /** 只按顶层 > 切分，段内空格（如 ::shadow）保持原样，避免破坏 selector 语义。 */
    const values = computed(() =>
      props.selector
        .split('>')
        .map(value => value.trim())
        .filter(Boolean)
    );
    /** 单元格按元素展示：每段包一层尖括号，不再用 > 连接。 */
    const displayValues = computed(() => values.value.map(value => `<${value}>`));

    /**
     * @description 生成 Selector 弹层内容。v-tippy 每次取内容都会重新调用，保证数据变化后不残留旧内容。
     * @returns 已渲染好的弹层根节点
     */
    const renderDetails = () => {
      const container = document.createElement('div');
      // 全局 JSX.Element 与 RootRenderFunction 的 VNode 在 key 定义上不一致，这里收窄为 VNode。
      render(
        (
          <div class='rum-action-target-details'>
            <div class='rum-action-target-title'>{title.value}</div>
            <div class='rum-action-target-content'>
              <div class='rum-action-target-section-title'>{t('完整 Selector')}</div>
              <code class='rum-action-target-selector'>{props.selector}</code>
              <div class='rum-action-target-section-title'>{t('DOM 层级 · 从外到内')}</div>
              <ol class='rum-action-target-path'>
                {values.value.map((value, index) => {
                  const isTarget = index === values.value.length - 1;
                  return (
                    <li
                      key={`${index}:${value}`}
                      class={{ 'is-target': isTarget }}
                    >
                      <span
                        class='rum-action-target-path-dot'
                        aria-hidden='true'
                      />
                      {value}
                      {isTarget && (
                        <span class='rum-action-target-marker'>
                          <i class='icon-monitor icon-last-one' />
                          {t('目标元素')}
                        </span>
                      )}
                    </li>
                  );
                })}
              </ol>
            </div>
          </div>
        ) as unknown as VNode,
        container
      );
      return container;
    };

    return { displayValues, renderDetails, values };
  },
  render() {
    if (!this.values.length) return null;

    return (
      /**
       * 外层只负责整块路径的悬浮层与条件菜单：点击任意分段、分隔符、间隙或 +N
       * 都会冒泡到这里，按 attributes.action.target.selector 整值取条件。
       */
      <span
        class={['rum-action-target-cell', { [ENABLED_TABLE_CONDITION_MENU_CLASS_NAME]: !!this.colId }]}
        v-tippy={{
          appendTo: () => document.body,
          aria: { content: 'describedby' },
          arrow: false,
          content: this.renderDetails,
          delay: 300,
          interactive: true,
          maxWidth: 'none',
          offset: [0, 4],
          placement: 'bottom-start',
          theme: 'light padding-0 rum-action-target-popover',
        }}
        data-col-id={this.colId}
        data-row-id={this.rowId}
      >
        <CollapseArrayCell
          v-slots={{ collapseTag: (count: number) => <>+{count}</> }}
          ellipsisClass=''
          // 折叠标识的提示由外层 Selector 弹层接管，避免同时弹出两个悬浮层。
          ellipsisTippyOptions={{ trigger: 'manual' }}
          minVisibleCount={1}
          separator=''
          values={this.displayValues}
          clickable
        />
      </span>
    );
  },
});
