/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { Drawer, type DrawerProps } from 'tdesign-vue-next';
import { defineComponent, h } from 'vue';

import { t } from '@/shared/composables/use-locale';

export const LogDrawer = defineComponent(
  (_: Omit<DrawerProps, 'closeBtn'>, { attrs, slots, emit }) => {
    // 与原生 Drawer 的点击顺序一致。可见性由调用方控制，保留未保存确认流程。
    const close = (e: MouseEvent) => {
      emit('closeBtnClick', { e });
      emit('close', { trigger: 'close-btn', e });
      emit('update:visible', false);
    };

    return () => {
      if (attrs.placement && attrs.placement !== 'right') return h(Drawer, attrs, slots);
      if (slots.closeBtn || slots['close-btn']) return h(Drawer, { ...attrs, closeBtn: true }, slots);

      const header = attrs.header as DrawerProps['header'];
      if (header === false) return h(Drawer, attrs, slots);

      return h(Drawer, { ...attrs, header: true, closeBtn: false }, {
        ...slots,
        header: () => {
          const title = typeof header === 'function' ? header(h) : typeof header === 'string' ? header : slots.header?.();
          return h('div', { class: 'bklog-drawer-header' }, [
            h('button', {
              type: 'button',
              class: 'bklog-drawer-close',
              'aria-label': t('关闭'),
              onClick: close,
            }, [h('i', { class: 'bk-icon icon-angle-right', 'aria-hidden': 'true' })]),
            h('div', { class: 'bklog-drawer-title' }, [title]),
          ]);
        },
      });
    };
  },
  { name: 'LogDrawer', inheritAttrs: false },
);
