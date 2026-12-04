/* eslint-disable @typescript-eslint/naming-convention */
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
import { ref as deepRef, onUnmounted } from 'vue';

/**
 * 拖拽期间的全局鼠标手势控制。
 *
 * 用全屏透明 overlay 覆盖视口，让鼠标始终落在 overlay 上，cursor 就是 overlay
 * 的 inline cursor，不需要覆盖任何 CSS 规则。
 *
 * 为什么不用 CSS 方案：
 * - 项目内部分元素（ECharts canvas、按钮、bkui-vue 组件等）带有较高特异性或
 *   !important 的 cursor 规则，部分还会在 mousemove 时通过 JS 实时改写 inline
 *   cursor，纯 CSS 方案（无论堆叠多高特异性）都无法保证 100% 覆盖。
 * - overlay 方案让鼠标碰不到下面那些元素，从根本上绕开 CSS 优先级问题。
 *
 * 生命周期：
 * - setDragCursor(cursor)：拖拽开始时调用，创建/复用 overlay 并设置手势
 * - clearDragCursor()：拖拽结束时调用，移除 overlay
 * - 组件卸载时自动清理（onUnmounted 兜底）
 *
 * 事件流：
 * - overlay 默认 pointer-events:auto，接收鼠标事件但冒泡到 document，
 *   不影响在 document 上监听的 mousemove/mouseup。
 */
export default function useDragCursor() {
  const dragCursorOverlay = deepRef<HTMLDivElement | null>(null);

  const setDragCursor = (cursor: 'grab' | 'ew-resize') => {
    if (!dragCursorOverlay.value) {
      const el = document.createElement('div');
      el.setAttribute('data-metric-drag-overlay', '');
      el.style.position = 'fixed';
      el.style.top = '0';
      el.style.right = '0';
      el.style.bottom = '0';
      el.style.left = '0';
      el.style.zIndex = '2147483647';
      el.style.background = 'transparent';
      document.body.appendChild(el);
      dragCursorOverlay.value = el;
    }
    dragCursorOverlay.value.style.cursor = cursor;
  };

  const clearDragCursor = () => {
    if (dragCursorOverlay.value) {
      dragCursorOverlay.value.remove();
      dragCursorOverlay.value = null;
    }
  };

  onUnmounted(() => {
    clearDragCursor();
  });

  return { setDragCursor, clearDragCursor };
}
