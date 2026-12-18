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
import { type PropType, defineComponent, useTemplateRef, watch } from 'vue';

import { Dropdown } from 'bkui-vue';

import { usePopupTrigger } from '../hooks/use-popup-trigger';

import './action-menu.scss';

/**
 * 下拉操作菜单的单项配置
 */
interface MenuItem {
  /** 菜单项图标类名，与 icon-monitor 组合使用，可选 */
  icon?: string;
  /** 菜单项展示文案，同时作为渲染 key，列表内需唯一 */
  label: string;
  /** 点击菜单项时执行的回调，由菜单组件在关闭浮层之后调用 */
  select: () => void;
}

export default defineComponent({
  name: 'GovernanceActionMenu',
  props: {
    /** 是否禁用菜单；禁用时收起浮层且不响应切换 */
    disabled: Boolean,
    /** 菜单浮层相对触发按钮的展开方向，默认 bottom-start */
    placement: { type: String as PropType<'bottom-end' | 'bottom-start'>, default: 'bottom-start' },
    /** 菜单项列表，必传 */
    items: { type: Array as PropType<MenuItem[]>, required: true },
  },
  setup(props) {
    /** 菜单内容容器的模板引用，用于判定点击是否发生在浮层内部 */
    const menu = useTemplateRef<HTMLElement>('menu');
    /** 浮层触发器，值为当前锚点元素，空值表示收起；外部点击或 Esc 时清空 */
    const trigger = usePopupTrigger(menu, close);
    /**
     * 收起菜单浮层
     * @description 清空触发锚点，展示状态由 render 依据该值推导，同时解绑外部点击与 Esc 监听
     */
    function close() {
      trigger.value = undefined;
    }
    /**
     * 点击触发按钮时切换菜单展开状态
     * @description 禁用状态下不改变状态；已展开时再次点击收起
     * @param {MouseEvent} event - 触发按钮的鼠标事件，用于取得锚点元素
     */
    function toggle(event: MouseEvent) {
      if (!props.disabled) trigger.value = trigger.value ? undefined : (event.currentTarget as HTMLElement);
    }
    watch(() => props.disabled, close);
    return { trigger, close, toggle };
  },
  render() {
    /** 当前菜单是否展开 */
    const expanded = !!this.trigger;
    return (
      <Dropdown
        class={{ 'is-open': expanded }}
        v-slots={{
          default: () => this.$slots.default?.({ expanded, toggle: this.toggle }),
          content: () => (
            <div
              ref='menu'
              style={{ minWidth: this.trigger && `${this.trigger.offsetWidth}px` }}
              class='ag-menu-content'
            >
              <Dropdown.DropdownMenu>
                {this.items.map(item => (
                  <Dropdown.DropdownItem
                    key={item.label}
                    onClick={() => {
                      this.close();
                      item.select();
                    }}
                  >
                    {item.icon && <i class={['icon-monitor', item.icon]} />}
                    {item.label}
                  </Dropdown.DropdownItem>
                ))}
              </Dropdown.DropdownMenu>
            </div>
          ),
        }}
        isShow={expanded}
        placement={this.placement}
        popoverOptions={{ extCls: 'ag-menu-popover', offset: 4, popoverDelay: 0 }}
        trigger='manual'
      />
    );
  },
});
