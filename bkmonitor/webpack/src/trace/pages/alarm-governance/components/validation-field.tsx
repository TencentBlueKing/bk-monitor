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
import { defineComponent, useId } from 'vue';

import { ExclamationCircleShape } from 'bkui-vue/lib/icon';

/** 只在本次提交的表单内定位。先滚动再聚焦，让键盘操作也能直接读到错误原因。 */
export function focusFirstError(root?: Element) {
  const tip = root?.querySelector<HTMLButtonElement>('.ag-validation-tip');
  if (!tip) return;
  tip.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  tip.focus({ preventScroll: true });
}

/** 复用 BK Form 的错误图标与提示方式，兼容表格、组合控件和外部校验结果。 */
export default defineComponent({
  name: 'GovernanceValidationField',
  props: { message: String },
  setup() {
    return { description: `ag-validation-${useId()}` };
  },
  render() {
    const { message } = this;
    return (
      <div
        class={['ag-validation', { 'has-error': !!message }]}
        aria-describedby={message ? this.description : undefined}
        aria-invalid={message ? 'true' : undefined}
        role='group'
      >
        {this.$slots.default?.()}
        {message && (
          <button
            class='ag-validation-tip'
            v-tippy={{
              content: message,
              allowHTML: false,
              theme: 'dark text-wrap',
              placement: 'right',
              trigger: 'mouseenter focus',
              zIndex: 4600,
            }}
            aria-label={message}
            type='button'
          >
            <ExclamationCircleShape />
            <span
              id={this.description}
              hidden
            >
              {message}
            </span>
          </button>
        )}
      </div>
    );
  },
});
