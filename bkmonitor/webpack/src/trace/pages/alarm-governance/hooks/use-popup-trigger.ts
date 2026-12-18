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
import { type Ref, shallowRef, watch } from 'vue';

import { onClickOutside, useEventListener } from '@vueuse/core';

/**
 * 绑定浮层触发器的外部点击与 ESC 关闭监听
 * @description 浮层挂载在触发器之外，通过捕获阶段的 composedPath 同时识别 Shadow DOM 内的触发器和面板；
 * 监听触发器元素出现后注册外部点击与退出键捕获监听，并在触发器变化时统一解绑；
 * ESC 关闭后把焦点归还给仍在文档中的触发器
 * @param {Readonly<Ref<HTMLElement | null>>} panel - 浮层面板元素的只读引用
 * @param {(reason: 'escape' | 'outside') => void} dismiss - 关闭浮层回调，携带关闭原因
 * @returns 供模板绑定的触发器元素引用
 */
export function usePopupTrigger(
  panel: Readonly<Ref<HTMLElement | null>>,
  dismiss: (reason: 'escape' | 'outside') => void
) {
  /** 当前浮层的触发器元素引用 */
  const trigger = shallowRef<HTMLElement>();
  watch(
    trigger,
    (button, _, cleanup) => {
      if (!button) return;
      /** 外部点击监听的清理函数 */
      const stopOutside = onClickOutside(panel, () => dismiss('outside'), { ignore: [button], capture: true });
      /** 退出键监听的清理函数 */
      const stopEscape = useEventListener(
        window,
        'keydown',
        event => {
          if (event.key !== 'Escape' || event.isComposing) return;
          event.preventDefault();
          event.stopPropagation();
          dismiss('escape');
          if (button.isConnected) button.focus({ preventScroll: true });
        },
        { capture: true }
      );
      cleanup(() => {
        stopOutside();
        stopEscape();
      });
    },
    { flush: 'sync' }
  );
  return trigger;
}
