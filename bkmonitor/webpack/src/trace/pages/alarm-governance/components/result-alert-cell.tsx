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
import { defineComponent, onBeforeUnmount, watch } from 'vue';

import { Loading } from 'bkui-vue';
import tippy, { type Instance } from 'tippy.js';

import './result-alert-cell.scss';

const typeIcons: Record<string, string> = {
  time_series: 'icon-zhibiaojiansuo',
  event: 'icon-shijianjiansuo',
  log: 'icon-a-logrizhi',
};

export default defineComponent({
  name: 'GovernanceResultAlertCell',
  props: {
    /** 用于列表和溢出提示的命中样本文字。 */
    content: String,
    /** 告警存档或历史样本提供的数据类型。 */
    dataType: String,
    /** 当前行是否正在等待存档补数。 */
    loading: Boolean,
  },
  emits: {
    /** 透传原始点击事件供抽屉定位只读浮层。 */
    click: (_event: MouseEvent) => true,
  },
  setup(props, { emit }) {
    let tooltip: Instance | undefined;

    function hideTooltip() {
      const instance = tooltip;
      tooltip = undefined;
      if (instance && !instance.state.isDestroyed) instance.destroy();
    }

    /** 只有正文真实溢出时才创建纯文本提示。 */
    function showTooltip(event: MouseEvent) {
      const target = event.currentTarget as HTMLButtonElement;
      const wrapper = target.parentElement;
      if (
        !wrapper ||
        props.loading ||
        !props.content ||
        target.getAttribute('aria-expanded') === 'true' ||
        target.scrollWidth <= target.clientWidth
      ) {
        return;
      }
      hideTooltip();
      // 详情浮层使用正文按钮作为锚点，避免悬停提示占用同一个 Tippy 引用。
      tooltip = tippy(wrapper, {
        allowHTML: false,
        appendTo: () => document.body,
        content: props.content,
        hideOnClick: false,
        placement: 'top',
        theme: 'dark text-wrap',
        trigger: 'manual',
      });
      tooltip.show();
    }

    function openContent(event: MouseEvent) {
      hideTooltip();
      emit('click', event);
    }

    watch([() => props.loading, () => props.content], hideTooltip);
    onBeforeUnmount(hideTooltip);
    return { hideTooltip, showTooltip, openContent };
  },
  render() {
    const icon = Object.hasOwn(typeIcons, this.dataType) ? typeIcons[this.dataType] : undefined;
    return (
      <div
        class='ag-result-alert-cell'
        aria-busy={this.loading || undefined}
      >
        <span
          class='ag-result-alert-icon-slot'
          aria-hidden='true'
        >
          {this.loading ? (
            <Loading
              class='ag-result-alert-spin'
              mode='spin'
              size='mini'
              theme='primary'
              loading
            />
          ) : (
            icon && <i class={['ag-result-alert-icon', 'icon-monitor', icon]} />
          )}
        </span>
        <button
          class='ag-result-alert-text'
          disabled={this.loading}
          type='button'
          onClick={this.openContent}
          onMouseenter={this.showTooltip}
          onMouseleave={this.hideTooltip}
        >
          {this.content || '--'}
        </button>
      </div>
    );
  },
});
