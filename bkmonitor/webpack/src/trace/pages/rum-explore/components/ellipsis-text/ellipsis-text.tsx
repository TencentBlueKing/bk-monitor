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
import {
  type PropType,
  defineComponent,
  nextTick,
  onBeforeUnmount,
  onMounted,
  onUpdated,
  shallowRef,
  useTemplateRef,
  watch,
} from 'vue';

import { RumEllipsisModeEnum } from '../../constants';

import type { RumEllipsisModeType } from '../../constants';

import './ellipsis-text.scss';

/** 中间省略插入的省略号，不参与字符截断计算 */
const ELLIPSIS_DOT = '...';
/** 中间省略时尾部占可用宽度的比例 */
const TAIL_RATIO = 1 / 3;
/** 判断能否放下时的容差，抵消 clientWidth 取整与文本宽度亚像素的差异 */
const WIDTH_TOLERANCE = 0.5;
/** canvas 粗测可能略小于真实布局宽度，DOM 精测回退次数上限 */
const DOM_RETRY_LIMIT = 3;

/** 开头 / 中间省略均由 JS 截断生成文本，div 之后即为已截断态 */
const isJsTruncateMode = (mode: RumEllipsisModeType) =>
  mode === RumEllipsisModeEnum.MIDDLE || mode === RumEllipsisModeEnum.START;

/** 在 [0, max] 内二分出满足限制的最大长度，调用方需保证限制随长度单调（宽度随字符数递增） */
const maxFittingLength = (max: number, fits: (length: number) => boolean) => {
  let low = 0;
  let high = max;
  while (low < high) {
    const middle = Math.ceil((low + high) / 2);
    if (fits(middle)) low = middle;
    else high = middle - 1;
  }
  return low;
};

/** 所有实例共享的隐藏测量节点与 canvas，避免每个单元格都往 body 挂节点 */
let measureElement: HTMLElement = null;
let measureFontKey = '';
let measureContext: CanvasRenderingContext2D = null;

const getMeasureElement = () => {
  if (!measureElement) {
    measureElement = document.createElement('span');
    measureElement.style.cssText =
      'position: absolute; top: 0; left: -9999px; visibility: hidden; white-space: pre; pointer-events: none;';
    document.body.appendChild(measureElement);
  }
  return measureElement;
};

/**
 * 每次截断只取一次计算样式，之后 canvas 粗测与 DOM 精测复用同一套字体。
 * canvas 只用来快速二分，最终结果再用真实布局校验。
 */
const createMeasurer = (source: HTMLElement) => {
  const style = window.getComputedStyle(source);
  const node = getMeasureElement();
  const fontKey = `${style.fontWeight}|${style.fontSize}|${style.fontFamily}|${style.letterSpacing}`;
  if (fontKey !== measureFontKey) {
    measureFontKey = fontKey;
    node.style.fontFamily = style.fontFamily;
    node.style.fontSize = style.fontSize;
    node.style.fontWeight = style.fontWeight;
    node.style.letterSpacing = style.letterSpacing;
  }
  if (!measureContext) measureContext = document.createElement('canvas').getContext('2d');
  measureContext.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  (measureContext as CanvasRenderingContext2D & { letterSpacing: string }).letterSpacing =
    style.letterSpacing === 'normal' ? '0px' : style.letterSpacing;
  return {
    byCanvas: (value: string) => measureContext.measureText(value).width,
    byDom: (value: string) => {
      node.textContent = value;
      return node.getBoundingClientRect().width;
    },
  };
};

/** 共享 ResizeObserver：所有单元格共用一个观察器，按元素分发回调 */
const resizeCallbacks = new WeakMap<Element, Set<(width: number) => void>>();
let sharedResizeObserver: ResizeObserver = null;
/** 本帧待重算的宽度：observer 回调只记录，重算合并到帧末尾统一执行 */
const pendingResizeWidths = new Map<Element, number>();
/** 本帧待补算的单元格：重新进入视口后补做一次截断，与宽度重算共用一个帧任务 */
const pendingVisibleTasks = new Set<() => void>();
let resizeFrameId = 0;

/**
 * 一帧只处理一次：宽度变化与重新进入视口都登记成帧任务统一执行。
 * 放在 rAF 里而不是 deliver 阶段，避免在观察回调中读写布局引发重排抖动。
 */
const flushFrameTasks = () => {
  resizeFrameId = 0;
  pendingResizeWidths.forEach((width, element) => {
    for (const handler of resizeCallbacks.get(element) ?? []) {
      handler(width);
    }
  });
  pendingResizeWidths.clear();
  for (const task of pendingVisibleTasks) task();
  pendingVisibleTasks.clear();
};

const scheduleFrameTask = () => {
  if (!resizeFrameId) resizeFrameId = requestAnimationFrame(flushFrameTasks);
};

const observeResize = (element: Element, callback: (width: number) => void) => {
  if (!sharedResizeObserver) {
    sharedResizeObserver = new ResizeObserver(entries => {
      for (const entry of entries) {
        pendingResizeWidths.set(entry.target, entry.contentRect.width);
      }
      scheduleFrameTask();
    });
  }
  let callbacks = resizeCallbacks.get(element);
  if (!callbacks) {
    callbacks = new Set();
    resizeCallbacks.set(element, callbacks);
    sharedResizeObserver.observe(element);
  }
  callbacks.add(callback);
};

/** 复合单元格一个 td 内有多段省略文本，只移除实例自己的回调，其余实例仍在观察时保持订阅 */
const unobserveResize = (element: Element, callback: (width: number) => void) => {
  const callbacks = resizeCallbacks.get(element);
  if (!callbacks) return;
  callbacks.delete(callback);
  if (callbacks.size > 0) return;
  resizeCallbacks.delete(element);
  sharedResizeObserver?.unobserve(element);
};

/** 不在可视区内的单元格：宽度变化只记下来，测量等回到视口再做 */
const hiddenCells = new Set<Element>();
const visibleCallbacks = new WeakMap<Element, Set<() => void>>();
let sharedIntersectionObserver: IntersectionObserver = null;

/** 未收到过可见性通知的单元格按可见处理，避免首次渲染漏算 */
const isCellHidden = (element: Element) => !!element && hiddenCells.has(element);

const observeVisibility = (element: Element, callback: () => void) => {
  if (!sharedIntersectionObserver) {
    sharedIntersectionObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) {
          hiddenCells.add(entry.target);
          continue;
        }
        hiddenCells.delete(entry.target);
        // 回到视口只登记补算，测量同样放到帧任务里，不在观察回调中读写布局
        for (const handler of visibleCallbacks.get(entry.target) ?? []) {
          pendingVisibleTasks.add(handler);
        }
      }
      if (pendingVisibleTasks.size > 0) scheduleFrameTask();
    });
  }
  let callbacks = visibleCallbacks.get(element);
  if (!callbacks) {
    callbacks = new Set();
    visibleCallbacks.set(element, callbacks);
    sharedIntersectionObserver.observe(element);
  }
  callbacks.add(callback);
};

const unobserveVisibility = (element: Element, callback: () => void) => {
  const callbacks = visibleCallbacks.get(element);
  if (!callbacks) return;
  callbacks.delete(callback);
  if (callbacks.size > 0) return;
  visibleCallbacks.delete(element);
  hiddenCells.delete(element);
  sharedIntersectionObserver?.unobserve(element);
};

/**
 * 单元格文本省略展示，根节点就是文本容器，调用方的 class 与事件通过 attrs 透传。
 * end 只改 CSS，DOM 保留完整文本；middle / start 用二分截断分别生成 head...tail 与 ...tail，
 * 并通过 data-full-text 把完整文本交给悬浮提示。开头省略不走 CSS rtl，避免混排文本下省略号与左边界间出现空白。
 * 根节点的 data-ellipsis-text 与 data-full-text 是省略状态的对外契约，dom-helper 据此判断是否已省略。
 */
export default defineComponent({
  name: 'RumEllipsisText',
  inheritAttrs: false,
  props: {
    /** 完整文本 */
    text: {
      type: String,
      default: '',
    },
    /** 省略方式，默认与控件默认值一致：开头省略 */
    mode: {
      type: String as PropType<RumEllipsisModeType>,
      default: RumEllipsisModeEnum.START,
    },
  },
  setup(props) {
    const rootRef = useTemplateRef<HTMLElement>('rootRef');
    /** 中间 / 开头省略时实际展示的文本，end 直接用完整文本 */
    const displayText = shallowRef(props.text);
    /** 是否被 JS 截断：截断后不再溢出，需要额外标记给悬浮提示 */
    const isTruncated = shallowRef(false);
    /** 观察的列单元格与上次宽度，宽度没变就不重算 */
    let observedElement: Element = null;
    let observedWidth = 0;
    /** 根节点单独观察：外层容器宽度不变但被同级内容挤压时，靠根节点溢出触发重算 */
    let observedRoot: Element = null;

    /**
     * 按真实可用宽度截断文本，开头省略保留尾部、中间省略保留头尾。
     * 根元素宽度只有在完整文本状态下才等于布局给出的可用宽度，宽度为 0 时恢复完整文本。
     */
    const truncateText = (element: HTMLElement, text: string, width: number, round = 0) => {
      if (!width) {
        displayText.value = text;
        isTruncated.value = false;
        return;
      }
      const measurer = createMeasurer(element);
      if (measurer.byDom(text) <= width + WIDTH_TOLERANCE) {
        displayText.value = text;
        isTruncated.value = false;
        verifyTruncation(text, round);
        return;
      }
      // 按码点切分，避免把 emoji 等代理对截断成乱码
      const chars = Array.from(text);
      const limit = Math.max(width - WIDTH_TOLERANCE, 0);
      const tailOf = (length: number) => (length > 0 ? chars.slice(-length).join('') : '');

      if (props.mode === RumEllipsisModeEnum.START) {
        // 开头省略：前缀固定为省略号，按可用宽度尽量多地保留尾部字符
        const buildText = (tailLength: number) => `${ELLIPSIS_DOT}${tailOf(tailLength)}`;
        let tailLength = maxFittingLength(
          Math.max(chars.length - 1, 0),
          length => measurer.byCanvas(buildText(length)) <= limit
        );
        // canvas 宽度与真实布局有偏差时，用共享节点精测并回退
        let retry = 0;
        while (tailLength > 0 && retry < DOM_RETRY_LIMIT && measurer.byDom(buildText(tailLength)) > limit) {
          tailLength -= 1;
          retry += 1;
        }
        displayText.value = buildText(tailLength);
        isTruncated.value = true;
        verifyTruncation(text, round);
        return;
      }

      // 中间省略：尾段按可用宽度的占比切分，窄列里 1/3 字符的尾段可能吃满整行，把头部挤成 0 字符
      const tailWidthBudget = Math.max(limit - measurer.byCanvas(ELLIPSIS_DOT), 0) * TAIL_RATIO;
      let tailLength = maxFittingLength(
        Math.max(chars.length - 1, 0),
        length => measurer.byCanvas(tailOf(length)) <= tailWidthBudget
      );
      // 单个宽字形可能超出 1/3 预算，但「首字 + 省略号 + 尾字」仍放得下时保留中间省略，避免退化成末尾省略
      if (tailLength === 0 && chars.length > 1) {
        const headAndTail = `${chars[0]}${ELLIPSIS_DOT}${tailOf(1)}`;
        // canvas 与 DOM 都放得下才抬高，否则精测会把头部减到 0，反而退化成开头省略
        if (measurer.byCanvas(headAndTail) <= limit && measurer.byDom(headAndTail) <= limit) {
          tailLength = 1;
        }
      }
      const buildText = (headLength: number) =>
        `${chars.slice(0, headLength).join('')}${ELLIPSIS_DOT}${tailOf(tailLength)}`;
      let head = maxFittingLength(chars.length - tailLength, length => measurer.byCanvas(buildText(length)) <= limit);
      // canvas 宽度与真实布局有偏差时，用共享节点精测并回退
      let retry = 0;
      while (head > 0 && retry < DOM_RETRY_LIMIT && measurer.byDom(buildText(head)) > limit) {
        head -= 1;
        retry += 1;
      }
      // 极端窄列下尾段连 1/3 预算都放不下，头部已无字符可减，只能继续收缩尾段
      retry = 0;
      while (head === 0 && tailLength > 0 && retry < DOM_RETRY_LIMIT && measurer.byDom(buildText(0)) > limit) {
        tailLength -= 1;
        retry += 1;
      }
      displayText.value = buildText(head);
      isTruncated.value = true;
      verifyTruncation(text, round);
    };

    /**
     * 渲染后校验真实溢出：flex 布局会随内容收缩，测量时算出的可用宽度可能偏大，
     * 截断文本仍溢出就会再叠出 CSS 省略号，这里按实际宽度再截一次。
     */
    const verifyTruncation = (text: string, round: number) => {
      if (round >= DOM_RETRY_LIMIT) return;
      nextTick(() => {
        const element = rootRef.value;
        if (!element || !isJsTruncateMode(props.mode)) return;
        // scrollWidth 会向上取整，1px 内视为不溢出
        if (element.scrollWidth - element.clientWidth <= 1.5) return;
        truncateText(element, text, element.clientWidth, round + 1);
      });
    };

    const updateText = () => {
      const element = rootRef.value;
      const text = props.text ?? '';
      if (!element || !isJsTruncateMode(props.mode) || !text) {
        displayText.value = text;
        isTruncated.value = false;
        return;
      }
      // 已截断时先恢复完整文本，等布局按全文算完再取可用宽度
      if (displayText.value !== text) {
        displayText.value = text;
        nextTick(() => {
          const current = rootRef.value;
          if (current && isJsTruncateMode(props.mode)) {
            truncateText(current, props.text ?? '', current.clientWidth);
          }
        });
        return;
      }
      truncateText(element, text, element.clientWidth);
    };

    /** 不可见期间攒下的宽度变化，回到视口后补算一次 */
    let pendingRecompute = false;

    /**
     * 宽度变化回调：只有宽度真的变了才重算，避免高度等变化引起无效重排。
     * 不在可视区时只更新宽度，测量等回到视口再补做。
     */
    const handleResize = (width: number) => {
      if (!isJsTruncateMode(props.mode) || Math.abs(width - observedWidth) < 1) return;
      observedWidth = width;
      if (isCellHidden(observedElement)) {
        pendingRecompute = true;
        return;
      }
      updateText();
    };

    /** 重新进入视口：只有屏幕外攒过宽度变化才补算，来回滚动不重复测量 */
    const handleVisible = () => {
      if (!pendingRecompute) return;
      pendingRecompute = false;
      updateText();
    };

    /**
     * 外层容器宽度不变、内部被同级内容挤压时（如 Trace / Session 入口异步出现），
     * 根节点会收缩并溢出；只有检测到实际溢出才重算，截断后根节点随文本收缩不产生溢出，避免循环。
     */
    const handleRootResize = () => {
      if (!isJsTruncateMode(props.mode)) return;
      const element = rootRef.value;
      if (!element || element.scrollWidth - element.clientWidth <= 1.5) return;
      if (isCellHidden(observedElement)) {
        pendingRecompute = true;
        return;
      }
      updateText();
    };

    /** 解绑宽度来源容器，重新绑定时清掉不可见期间攒下的状态 */
    const unbindContainer = () => {
      if (!observedElement) return;
      unobserveResize(observedElement, handleResize);
      unobserveVisibility(observedElement, handleVisible);
      // 已登记但还没执行的补算一并撤销，避免组件卸载后仍触发测量
      pendingVisibleTasks.delete(handleVisible);
      observedElement = null;
      // 置 0 让首次回调通过过滤，列重建后也能重新计算一次
      observedWidth = 0;
      pendingRecompute = false;
    };

    /** 解绑当前单元格的全部观察器 */
    const unbindCell = () => {
      if (observedRoot) {
        unobserveResize(observedRoot, handleRootResize);
        observedRoot = null;
      }
      unbindContainer();
    };

    /**
     * 只有 JS 截断（中间 / 开头省略）需要观察宽度与可见性；观察单元格而不是根元素，根元素会随截断收缩导致循环。
     * 非表格场景下父元素可能也是随内容收缩的包裹层，调用方可就近标记 data-ellipsis-container 指定宽度来源容器。
     * 根节点另作溢出观察，覆盖外层宽度不变但被同级内容挤压的场景。
     */
    const syncResizeObserver = () => {
      const element = rootRef.value;
      if (!isJsTruncateMode(props.mode) || !element) {
        unbindCell();
        return;
      }
      const target = element.closest('td, [data-ellipsis-container]') ?? element.parentElement ?? element;
      if (target !== observedElement) {
        unbindContainer();
        observedElement = target;
        observeResize(target, handleResize);
        observeVisibility(target, handleVisible);
      }
      const rootTarget = target === element ? null : element;
      if (rootTarget !== observedRoot) {
        if (observedRoot) unobserveResize(observedRoot, handleRootResize);
        observedRoot = rootTarget;
        if (rootTarget) observeResize(rootTarget, handleRootResize);
      }
    };

    /**
     * JS 截断模式下 DOM 只保留截断后的文本，划选复制当前节点时以完整文本写回剪贴板。
     */
    const handleCopy = (event: ClipboardEvent) => {
      if (!isJsTruncateMode(props.mode) || !isTruncated.value) return;
      const element = rootRef.value;
      const selection = window.getSelection();
      if (!element || !selection || selection.isCollapsed) return;
      const { anchorNode, focusNode } = selection;
      if (!anchorNode || !focusNode || !element.contains(anchorNode) || !element.contains(focusNode)) return;
      event.clipboardData?.setData('text/plain', props.text ?? '');
      event.preventDefault();
    };

    const refresh = () => {
      updateText();
      syncResizeObserver();
    };

    watch(
      () => [props.text, props.mode],
      () => {
        nextTick(refresh);
      },
      { immediate: true }
    );
    /** 视口内划选复制 JS 截断文本时，以完整文本写回剪贴板；挂在原生事件上避免与 JSX 事件类型冲突 */
    onMounted(() => {
      rootRef.value?.addEventListener('copy', handleCopy);
    });
    /** 列宽拖拽可能重建单元格，组件复用时观察目标会失效，这里按需重新绑定 */
    onUpdated(() => {
      syncResizeObserver();
    });
    onBeforeUnmount(() => {
      rootRef.value?.removeEventListener('copy', handleCopy);
      unbindCell();
    });

    return { rootRef, displayText, isTruncated };
  },
  render() {
    return (
      <span
        ref='rootRef'
        {...this.$attrs}
        class={['rum-ellipsis-text', `is-${this.mode}`, this.$attrs.class]}
        data-ellipsis-text={this.mode}
        data-full-text={this.isTruncated ? this.text : undefined}
      >
        {isJsTruncateMode(this.mode) ? this.displayText : <bdi dir='ltr'>{this.text}</bdi>}
      </span>
    );
  },
});
