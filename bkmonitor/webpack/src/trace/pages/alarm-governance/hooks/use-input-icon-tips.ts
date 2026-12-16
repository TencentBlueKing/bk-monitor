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
import { watch } from 'vue';

import { type MaybeElementRef, unrefElement } from '@vueuse/core';
import { delegate } from 'tippy.js';
import { useI18n } from 'vue-i18n';

/** 输入组件内部的清空、移除按钮会随内容动态挂载，委托给当前输入区域，保留组件本身的事件处理。 */
export function useInputIconTips(host: MaybeElementRef) {
  const { t } = useI18n();
  watch(
    () => unrefElement(host),
    (element, _, cleanup) => {
      if (!element) return;
      const tips = delegate(element, {
        target: '.bk-input--clear-icon, .remove-tag, .vue3_retrieval__value-tag-input-component .icon-mc-close',
        content: icon => (icon.matches('.bk-input--clear-icon') ? t('清空') : t('移除')),
        theme: 'dark',
        delay: [300, 0],
      });
      cleanup(() => tips.destroy());
    },
    { flush: 'post' }
  );
}
