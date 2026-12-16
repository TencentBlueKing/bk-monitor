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

/** 浮层挂载在触发器之外。用捕获阶段的 composedPath 同时识别 Shadow DOM 内的触发器和面板。 */
export function usePopupTrigger(
  panel: Readonly<Ref<HTMLElement | null>>,
  dismiss: (reason: 'escape' | 'outside') => void
) {
  const trigger = shallowRef<HTMLElement>();
  watch(
    trigger,
    (button, _, cleanup) => {
      if (!button) return;
      const stopOutside = onClickOutside(panel, () => dismiss('outside'), { ignore: [button], capture: true });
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
