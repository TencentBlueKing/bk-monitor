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

import CellIcon from '../../../cell-icon/cell-icon';

import type { FieldHoverTools } from '../../../../../../typings';

import './composite-url-link.scss';

export default defineComponent({
  name: 'RumCompositeUrlLink',
  props: {
    /** 复用表格的悬浮层控制器。 */
    hoverPopoverTools: { type: Object as PropType<FieldHoverTools>, required: true },
    /** 链接的悬浮提示，同时作为无障碍标签。 */
    tooltip: { type: String, required: true },
    /** 链接的跳转地址。 */
    url: { type: String, required: true },
  },
  setup(props) {
    /**
     * @description 阻止点击链接时同时触发表格行交互，并收起当前提示。
     * @param event 链接的点击事件
     */
    const handleClick = (event: MouseEvent) => {
      event.stopPropagation();
      props.hoverPopoverTools.hidePopover();
    };

    /**
     * @description 在链接下方展示不可交互的深色提示。
     * @param event 链接的鼠标移入事件，作为提示的定位锚点
     */
    const handleMouseEnter = (event: MouseEvent) => {
      props.hoverPopoverTools.showPopover(event, props.tooltip, {
        theme: 'dark',
        placement: 'bottom',
        interactive: false,
      });
    };

    return { handleClick, handleMouseEnter };
  },
  render() {
    return (
      <a
        class='rum-composite-url-link'
        aria-label={this.tooltip}
        href={this.url}
        rel='noopener noreferrer'
        target='_blank'
        onClick={this.handleClick}
        onMouseenter={this.handleMouseEnter}
        onMouseleave={this.hoverPopoverTools.clearPopoverTimer}
      >
        <CellIcon
          class='rum-composite-url-link-icon'
          icon='icon-fenxiang'
        />
      </a>
    );
  },
});
