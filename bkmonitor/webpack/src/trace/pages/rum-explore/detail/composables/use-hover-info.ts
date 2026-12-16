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
 * documentation files (the "Software") to deal in the Software without restriction, including without limitation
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
import { nextTick, onBeforeUnmount, shallowRef } from 'vue';

import { useTippy } from 'vue-tippy';

import type { IRumHoverInfo } from '../typings';

/** hover 展示延迟（毫秒），与全局 popover 交互习惯一致 */
const SHOW_DELAY = 500;
/** 卡片与触发 Key 的垂直间距 */
const OFFSET_DISTANCE = 10;
/** 交互热区需覆盖卡片与 Key 之间的间距，指针才能从 Key 移入卡片点击链接 */
const INTERACTIVE_BORDER = 16;

const instance = shallowRef<null | ReturnType<typeof useTippy>>(null);
/**
 * 详情区块标题的 hover-info 卡片控制 hook
 *
 * 返回 hoverBindings：有 hover 数据的元素展开成 mouseenter / mouseleave 事件，
 * 悬停到延迟时间后在触发元素上挂载 tippy 并展示 RumHoverInfo 卡片；离开时销毁浮层。
 * 同一时刻只保留一个浮层（单例），无 hover 数据的元素返回空对象，行为不变。
 */
export function useHoverInfo() {
  const hoverData = shallowRef<IRumHoverInfo>(null);
  let delayTimer: null | ReturnType<typeof setTimeout> = null;
  let pending: null | ReturnType<typeof useTippy> = null;
  let isHover = true;
  /** 主动销毁浮层时跳过 onHidden 清理，避免切换卡片时误销毁新实例 */
  let closing = false;

  function destroy(target: null | ReturnType<typeof useTippy>) {
    if (!target) return;
    closing = true;
    target.hide?.();
    target.destroy?.();
    closing = false;
  }

  function clearDelay() {
    if (!delayTimer) return;
    clearTimeout(delayTimer);
    delayTimer = null;
  }

  function hide() {
    clearDelay();
    if (pending) {
      destroy(pending);
      pending = null;
    }
    const current = instance.value;
    instance.value = null;
    destroy(current);
  }

  function show(e: MouseEvent, content: Element, info: IRumHoverInfo) {
    clearDelay();
    if (pending) {
      destroy(pending);
      pending = null;
    }
    const previous = instance.value;
    let current: null | ReturnType<typeof useTippy> = null;
    current = useTippy(e.currentTarget as Element, {
      content: () => content,
      appendTo: () => document.body,
      trigger: 'mouseenter',
      animation: false,
      maxWidth: 'none',
      arrow: false,
      interactive: true,
      placement: 'bottom',
      offset: [0, OFFSET_DISTANCE],
      interactiveBorder: INTERACTIVE_BORDER,
      /** 卡片自带深色背景，浮层容器去底色与内边距，样式见 hover-info.scss */
      theme: 'rum-hover-info-popover',
      onHidden() {
        if (closing || !current) return;
        if (pending === current) {
          clearDelay();
          pending = null;
        }
        if (instance.value === current) {
          clearDelay();
          instance.value = null;
        }
        current.destroy?.();
      },
    });
    pending = current;
    delayTimer = setTimeout(() => {
      delayTimer = null;
      if (pending !== current) return;
      pending = null;
      /** 指针在延迟期间离开新 Key（如移入当前卡片）则取消切换，保留原卡片 */
      if (!isHover) {
        destroy(current);
        return;
      }
      if (previous && previous !== current) {
        if (instance.value === previous) instance.value = null;
        destroy(previous);
      }
      instance.value = current;
      /** 等卡片内容切换到新 Key 后再展示，避免沿用上一张卡片的内容或尺寸 */
      hoverData.value = info;
      nextTick(() => {
        if (instance.value === current) current?.show?.();
      });
    }, SHOW_DELAY);
  }

  onBeforeUnmount(hide);

  function hoverBindings(content: Element, info?: IRumHoverInfo) {
    return {
      /** 有 info 数据的元素提示可交互（JSX spread 走 mergeProps，class 与元素自身类名合并） */
      class: info ? 'cursor-pointer' : undefined,
      onMouseenter: (e: MouseEvent) => {
        isHover = true;
        if (info) {
          show(e, content, info);
        }
      },
      onMouseleave: () => {
        isHover = false;
      },
    };
  }

  return { hoverData, hoverBindings };
}
