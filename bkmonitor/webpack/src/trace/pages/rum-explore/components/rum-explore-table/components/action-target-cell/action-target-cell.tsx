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
import { type PropType, type VNode, computed, defineComponent } from 'vue';

import { ENABLED_TABLE_CONDITION_MENU_CLASS_NAME } from '../../../../../trace-explore/components/trace-explore-table/constants';
import { SELECTOR_PANEL_THEME, SelectorPanel } from '../../../../components/supplement-panel/selector-panel';
import CollapseArrayCell from '../collapse-array-cell/collapse-array-cell';

import type { FieldHoverTools } from '../../../../typings';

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
    /** 复用表格的悬浮层控制器，滚动时统一关闭面板。 */
    hoverPopoverTools: { type: Object as PropType<FieldHoverTools>, required: true },
    /** 当前记录的表格行标识。 */
    rowId: { type: String, required: true },
  },
  /**
   * @description 将 selector 切分为展示用的路径分段，并准备 Selector 弹层内容。
   * @param props 完整选择器、列 id、行标识及表格共享的悬浮层控制器
   * @returns 切分后的路径分段与悬浮处理方法
   */
  setup(props) {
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
     * @description 使用当前行的完整 Selector 创建面板，由表格统一管理延迟展示和滚动关闭。
     * @param event 路径区域的鼠标移入事件，控制器以 currentTarget 为面板定位锚点
     */
    const handleMouseEnter = (event: MouseEvent) => {
      const content = (<SelectorPanel selector={props.selector} />) as unknown as VNode;
      props.hoverPopoverTools.showPopover(event, content, {
        aria: { content: 'describedby' },
        arrow: false,
        offset: [0, 4],
        placement: 'bottom-start',
        theme: SELECTOR_PANEL_THEME,
      });
    };

    return { displayValues, handleMouseEnter, values };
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
        data-col-id={this.colId}
        data-row-id={this.rowId}
        onMouseenter={this.handleMouseEnter}
        // 移出路径时只取消待展示的面板，允许鼠标移入已打开的面板选取文本。
        onMouseleave={this.hoverPopoverTools.clearPopoverTimer}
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
