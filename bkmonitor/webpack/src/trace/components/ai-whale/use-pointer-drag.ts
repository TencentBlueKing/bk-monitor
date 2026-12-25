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
import { onScopeDispose } from 'vue';

/** 捕获在按下的元素上，鼠标越过 Grafana 等 iframe 时也能收到移动和松手事件。 */
export function usePointerDrag() {
  let finish: (() => void) | undefined;
  const stop = () => finish?.();
  onScopeDispose(stop);

  const start = (event: PointerEvent, move: (dx: number, dy: number) => void, end: () => void) => {
    if (event.button !== 0 || event.isPrimary === false || finish) return;
    event.preventDefault();
    const { clientX, clientY, pointerId } = event;
    const target = event.currentTarget as HTMLElement;
    const handleMove = (next: PointerEvent) => {
      if (next.pointerId === pointerId) move(next.clientX - clientX, next.clientY - clientY);
    };
    const handleEnd = (next: PointerEvent) => {
      if (next.pointerId === pointerId) stop();
    };
    finish = () => {
      finish = undefined;
      window.removeEventListener('pointermove', handleMove);
      window.removeEventListener('pointerup', handleEnd);
      window.removeEventListener('pointercancel', handleEnd);
      window.removeEventListener('blur', stop);
      target.removeEventListener('lostpointercapture', handleEnd);
      if (target.hasPointerCapture(pointerId)) target.releasePointerCapture(pointerId);
      end();
    };
    window.addEventListener('pointermove', handleMove);
    window.addEventListener('pointerup', handleEnd);
    window.addEventListener('pointercancel', handleEnd);
    window.addEventListener('blur', stop);
    target.addEventListener('lostpointercapture', handleEnd);
    try {
      target.setPointerCapture(pointerId);
    } catch {
      // 切换布局时按下的元素可能已离开文档，仍由 window 监听移动、抬起和失焦。
    }
  };

  return { start, stop };
}
