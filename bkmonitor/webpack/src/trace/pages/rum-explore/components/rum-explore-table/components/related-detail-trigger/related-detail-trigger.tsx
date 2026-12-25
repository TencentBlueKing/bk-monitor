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
import { type PropType, defineComponent } from 'vue';

import CellIcon from '../cell-icon/cell-icon';

import type { FieldHoverTools } from '../../../../typings';

import './related-detail-trigger.scss';

export default defineComponent({
  name: 'RumRelatedDetailTrigger',
  props: {
    /** 关联记录的可见名称，如 Session 或 Trace。 */
    label: { type: String, required: true },
    /** 详情入口的悬浮提示。 */
    tooltip: { type: String, required: true },
    /** 复用表格的悬浮层控制器。 */
    hoverPopoverTools: { type: Object as PropType<FieldHoverTools>, required: true },
  },
  emits: {
    /** 通知字段规则打开关联记录的详情。 */
    click: () => true,
  },
  /**
   * @description 复用表格的悬浮提示，并将详情点击交给调用方处理。
   * @param props 详情入口使用的提示与悬浮层控制器
   * @param context 用于派发点击事件的组件上下文
   * @returns 悬浮和点击处理方法
   */
  setup(props, { emit }) {
    const handleMouseEnter = (event: MouseEvent) => {
      props.hoverPopoverTools.showPopover(event, props.tooltip, {
        theme: 'dark',
        placement: 'bottom',
        interactive: false,
      });
    };

    /** 阻止点击详情入口时同时触发表格行交互。 */
    const handleClick = (event: MouseEvent) => {
      event.stopPropagation();
      props.hoverPopoverTools.hidePopover();
      emit('click');
    };

    return { handleClick, handleMouseEnter };
  },
  render() {
    return (
      <span
        class='rum-related-detail-trigger'
        onClick={this.handleClick}
        onMouseenter={this.handleMouseEnter}
        onMouseleave={this.hoverPopoverTools.clearPopoverTimer}
      >
        <span class='rum-related-detail-trigger-label'>{this.label}</span>
        <CellIcon
          class='rum-related-detail-trigger-icon'
          icon='icon-Jump'
        />
      </span>
    );
  },
});
