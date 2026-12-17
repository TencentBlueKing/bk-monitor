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

import { type ObjectDirective, isVNode, render } from 'vue';

import tippy, { type Instance, type Props } from 'tippy.js';

import type { noop } from '@vueuse/core';

import 'tippy.js/dist/tippy.css';
import './overflow-tips.scss';

type MouseEnterFunc = (e?: MouseEvent) => void;
type OverflowElement = HTMLElement & {
  mouseEnterFunc?: MouseEnterFunc;
  mouseLeaveFunc?: MouseEnterFunc;
  unObserverFunc: typeof noop;
};
const DelayMs = 300;
/** 溢出提示统一带的主题 token，配套换行样式见 overflow-tips.scss */
const OVERFLOW_TIPS_THEME = 'overflow-tips';
type OverflowTipsOptions = Omit<Props, 'content'> & { content?: unknown };
/** 合并主题 token，保留调用方已有的 dark / light 等主题 */
function withOverflowTipsTheme(theme?: string): string {
  const tokens = typeof theme === 'string' ? theme.split(/\s+/).filter(Boolean) : [];
  return tokens.includes(OVERFLOW_TIPS_THEME) ? tokens.join(' ') : [...tokens, OVERFLOW_TIPS_THEME].join(' ');
}
// tippy 的 content 只接受 string / Element，JSX 传入的 content 是 VNode，需要先渲染成真实 DOM
function toTippyContent(content: unknown): Props['content'] {
  if (!isVNode(content)) return content as Props['content'];
  const container = document.createElement('div');
  render(content, container);
  return container;
}
const OverflowTips: ObjectDirective<OverflowElement, Props & { disabled: boolean; text?: string }> = {
  mounted(el, binding) {
    let instance: Instance<Props> = null;
    let isMouseenter = false;
    function getIsEllipsis(el: HTMLElement) {
      // 省略文本组件中间省略会截断 DOM，截断后不再溢出，改按组件留下的完整文本标记判断
      return !!el.dataset.fullText || el.scrollWidth > el.clientWidth;
    }
    function mouseenter(event?: MouseEvent) {
      event?.stopPropagation();
      if (binding.value?.disabled) return;
      if (!getIsEllipsis(el)) {
        return;
      }
      isMouseenter = true;
      if (!instance) {
        const options: OverflowTipsOptions = {
          trigger: 'mouseenter',
          delay: [DelayMs, 0],
          content: binding.value?.text || binding.value?.content || el.dataset.fullText || el.innerText,
          placement: binding.value?.placement || 'auto',
          onShow: () => {
            if (!getIsEllipsis(el)) {
              return false;
            }
          },
          onHidden: () => {
            instance?.hide();
            instance?.destroy();
            instance = null;
          },
          ...binding.value,
        };
        instance = tippy(el, {
          ...options,
          content: toTippyContent(options.content),
          theme: withOverflowTipsTheme(options.theme),
        });
        // 初始化第一次进入时 tippy 可能出现不展示的情况 这里直接延时处理
        setTimeout(() => {
          if (instance && isMouseenter && getIsEllipsis(el) && !instance.state.isShown) {
            instance.clearDelayTimeouts();
            instance.show();
          }
        }, DelayMs + 16);
      }
    }
    function mouseleave() {
      isMouseenter = false;
    }
    const observer = new IntersectionObserver(
      entries => {
        for (const entry of entries) {
          if (entry.isIntersecting) {
            el.addEventListener('mouseenter', mouseenter);
            el.addEventListener('mouseleave', mouseleave);
            el.mouseEnterFunc = mouseenter;
            el.mouseLeaveFunc = mouseleave;
            if (el.matches(':hover')) {
              isMouseenter = true;
              mouseenter();
            }
            return;
          }
          isMouseenter = false;
          instance?.hide();
          el.removeEventListener('mouseenter', mouseenter);
          el.removeEventListener('mouseleave', mouseleave);
        }
      },
      {
        threshold: 0.1, // 当10%的元素可见时触发
      }
    );
    observer.observe(el);
    el.unObserverFunc = () => {
      observer.unobserve(el);
    };
  },
  beforeUnmount(el) {
    el.removeEventListener('mouseenter', el.mouseEnterFunc);
    el.removeEventListener('mouseleave', el.mouseLeaveFunc);
    el.unObserverFunc?.();
    el.mouseEnterFunc = undefined;
    el.mouseLeaveFunc = undefined;
    el.unObserverFunc = undefined;
  },
};
export default OverflowTips;
