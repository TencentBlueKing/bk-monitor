/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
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

import { ErrorCircleFilledIcon } from 'tdesign-icons-vue-next';
import { FormItem, Tooltip, type FormItemProps } from 'tdesign-vue-next';
import { defineComponent, h, ref, type VNode } from 'vue';

const LogFormError = defineComponent({
  name: 'LogFormError',
  props: { message: { type: String, required: true } },
  setup(props) {
    const visible = ref(false);
    return () => h(Tooltip, {
      content: props.message,
      placement: 'top-right',
      destroyOnClose: true,
      visible: visible.value,
      onVisibleChange: (value: boolean) => { visible.value = value; },
    }, () => h('span', {
      class: 'bklog-form-error',
      tabindex: 0,
      role: 'img',
      'aria-label': props.message,
      onFocus: () => { visible.value = true; },
      onBlur: () => { visible.value = false; },
      onKeydown: (event: KeyboardEvent) => {
        if (event.key === 'Escape') visible.value = false;
      },
    }, [h(ErrorCircleFilledIcon)]));
  },
});

// 单独校验的控件不向外层 Form 注册额外字段，保留原有的 div 布局和事件。
export const LogFormField = defineComponent({
  name: 'LogFormField',
  props: { error: String },
  setup(props, { slots }) {
    return () => h('div', { class: { 'bklog-form-field--invalid': !!props.error } }, [
      slots.default?.(),
      props.error ? h(LogFormError, { message: props.error }) : null,
    ]);
  },
});

// TDesign 的 statusIcon 插槽不提供错误文本，Form.onValidate 也不覆盖字段自身的
// blur/change、clearValidate 和 setValidateMessage。只读取当前项已渲染的结果，
// 不重跑规则，不读取组件私有状态。找不到原生消息时保留默认展示。
export const LogFormItem = defineComponent(
  (_: FormItemProps, { attrs, slots }) => {
    const message = ref('');
    const syncMessage = ({ el }: VNode) => {
      const controls = el?.querySelector?.(':scope > .t-form__controls');
      const error = controls?.querySelector(':scope.t-is-error > .t-input__extra')
        ?? controls?.querySelector(':scope > .t-form-item-tips.t-is-error');
      message.value = error?.textContent?.trim() ?? '';
    };
    return () => {
      if (slots.statusIcon || attrs.statusIcon != null || attrs['status-icon'] != null) {
        return h(FormItem, attrs, slots);
      }
      return h(FormItem, {
        ...attrs,
        class: [attrs.class, { 'bklog-form-item--invalid': !!message.value }],
        onVnodeMounted: syncMessage,
        onVnodeUpdated: syncMessage,
        statusIcon: message.value ? () => h(LogFormError, { message: message.value }) : undefined,
      }, slots);
    };
  },
  { name: 'LogFormItem', inheritAttrs: false },
);
