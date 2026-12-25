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

import { defineComponent, h, onBeforeUnmount, ref, watch, type PropType } from 'vue';

import './related-log-split-pane.scss';

type Placement = 'left' | 'right' | 'top' | 'bottom';

export default defineComponent({
  name: 'RelatedLogSplitPane',
  compatConfig: { MODE: 3 },
  props: {
    placement: { type: String as PropType<Placement>, default: 'left' },
    initialDivide: { type: [Number, String], default: 240 },
    min: { type: Number, default: 3 },
    max: { type: Number, default: 0 },
  },
  setup(props, { slots }) {
    const size = ref(Number(props.initialDivide) || 0);
    const isDragging = ref(false);
    let stopDrag: (() => void) | undefined;

    onBeforeUnmount(() => stopDrag?.());
    watch(
      () => props.initialDivide,
      value => {
        const next = Number(value);
        if (!Number.isNaN(next)) size.value = next;
      },
    );

    const isVertical = () => props.placement === 'top' || props.placement === 'bottom';
    const isAsideFirst = () => props.placement === 'left' || props.placement === 'top';

    const onPointerDown = (event: PointerEvent) => {
      stopDrag?.();
      event.preventDefault();
      isDragging.value = true;
      const vertical = isVertical();
      const start = vertical ? event.clientY : event.clientX;
      const startSize = size.value;
      const sign = isAsideFirst() ? 1 : -1;
      const move = (ev: PointerEvent) => {
        const current = vertical ? ev.clientY : ev.clientX;
        const next = Math.max(startSize + sign * (current - start), props.min);
        size.value = props.max ? Math.min(next, props.max) : next;
      };
      const stop = () => {
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', stop);
        window.removeEventListener('pointercancel', stop);
        isDragging.value = false;
        stopDrag = undefined;
      };
      stopDrag = stop;
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', stop);
      window.addEventListener('pointercancel', stop);
    };

    return () => {
      const vertical = isVertical();
      const aside = h(
        'div',
        {
          class: 'bk-resize-layout-aside',
          style: vertical ? { height: `${size.value}px`, width: '100%' } : { width: `${size.value}px`, height: '100%' },
        },
        [
          h('div', {
            class: ['bk-resize-trigger', { 'is-dragging': isDragging.value }],
            onPointerdown: onPointerDown,
          }),
          h('div', { class: 'bk-resize-layout-aside-content' }, slots.aside?.()),
        ],
      );
      const main = h('div', { class: 'bk-resize-layout-main' }, slots.main?.());
      // Keep the theme and related-log dialog selectors in place while the component name changes.
      return h(
        'div',
        { class: ['bklog-related-log-split-pane', 'bk-resize-layout', `is-${props.placement}`, vertical ? 'is-vertical' : 'is-horizontal'] },
        isAsideFirst() ? [aside, main] : [main, aside],
      );
    };
  },
});
