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

interface MenuItem {
  icon?: string;
  label: string;
  select: () => void;
}

export default defineComponent({
  name: 'GovernanceActionMenu',
  props: {
    disabled: Boolean,
    placement: { type: String as PropType<'bottom-end' | 'bottom-start'>, default: 'bottom-start' },
    items: { type: Array as PropType<MenuItem[]>, required: true },
  },
  setup(props) {
    const menu = useTemplateRef<HTMLElement>('menu');
    const trigger = usePopupTrigger(menu, close);
    function close() {
      trigger.value = undefined;
    }
    function toggle(event: MouseEvent) {
      if (!props.disabled) trigger.value = trigger.value ? undefined : (event.currentTarget as HTMLElement);
    }
    watch(() => props.disabled, close);
    return { trigger, close, toggle };
  },
  render() {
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
