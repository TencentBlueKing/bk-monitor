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

import { type Ref, getCurrentInstance, onMounted, onUnmounted, ref, watch } from 'vue';

import { getCharLength } from '@/shared/lib/util';
import RetrieveHelper from '@/features/retrieval/retrieve-helper';
import { isElement } from 'lodash-es';

import type PopInstanceUtil from '@/shared/global/pop-instance-util';
import type { Instance } from 'tippy.js';
import { createOverlayTippy } from '@/shared/global/overlay/index';

type FocusInputOptions<Input, Model> = ConstructorParameters<typeof PopInstanceUtil>[0] & {
  formatModelValueItem: (value: Input) => Model;
  refTarget?: Ref<HTMLElement | null | undefined>;
  refWrapper?: Ref<HTMLElement | null | undefined>;
  onHeightChange?: (height: number) => void;
  addInputListener?: boolean;
  handleWrapperClick?: (event: MouseEvent, context: { getTippyInstance: () => Instance | null }) => boolean;
  onInputFocus?: () => void;
  afterShowKeyEnter?: () => void;
  isShortcutBlocked?: () => boolean;
  showPopoverOnClick?: boolean;
};
export default <Input, Model>(
  props: { value: Input | Input[]; },
  {
    formatModelValueItem,
    refContent,
    refTarget,
    refWrapper,
    onShowFn,
    onHiddenFn,
    arrow = true,
    newInstance = true,
    tippyOptions = {},
    onHeightChange,
    addInputListener = true,
    handleWrapperClick,
    onInputFocus,
    afterShowKeyEnter,
    isShortcutBlocked,
    showPopoverOnClick = true,
  }: FocusInputOptions<Input, Model>,
) => {
  const modelValue = ref([]) as Ref<Model | Model[]>;
  const sectionHeight = ref(0);

  // 是否为父级容器元素点击操作
  // 避免容器元素点击时触发 hideOnclick多次渲染
  const isDocumentMousedown = ref(false);

  // 表示是否聚焦input输入框，如果聚焦在 input输入框，再次点击弹出内容不会重复渲染
  const isInputTextFocus = ref(false);

  let resizeObserver: ResizeObserver | null = null;
  const INPUT_MIN_WIDTH = 12;
  const overlayTippy = createOverlayTippy({
    id: `retrieve-search-suggest-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
    group: 'retrieve-search-suggest',
    tippy: { refContent, onShowFn, onHiddenFn, arrow, newInstance, tippyOptions },
  });
  const popInstanceUtil = overlayTippy.instance;

  const uninstallInstance = () => overlayTippy.uninstall();
  const getTippyInstance = () => popInstanceUtil.getTippyInstance();

  /**
   * 处理多次点击触发多次请求的事件
   */
  const delayShowInstance = (target: EventTarget|null|undefined) => {
    popInstanceUtil?.cancelHide();

    if (popInstanceUtil?.isShown()) {
      return;
    }
    popInstanceUtil?.show(target);
  };

  const setIsInputTextFocus = (val: boolean) => {
    isInputTextFocus.value = val;
  };

  const setModelValue = (val: Input | Input[]) => {
    if (Array.isArray(val)) {
      modelValue.value = (val ?? []).map(formatModelValueItem);
      return;
    }

    modelValue.value = formatModelValueItem(val);
  };

  let instance: any;
  const getRoot = () => {
    return instance?.proxy?.$el;
  };
  const getTargetInput = () => {
    const target = refWrapper?.value ?? getRoot();
    const input = target?.querySelector('.tag-option-focus-input');
    return input as HTMLInputElement;
  };

  const isInstanceShown = () => popInstanceUtil.isShown();

  const resetInputValueAndWidth = (input = getTargetInput()) => {
    if (input) {
      input.value = '';
      input.style.setProperty('width', `${1 * INPUT_MIN_WIDTH}px`);
    }
  };

  const handleContainerClick = (e?: Pick<MouseEvent, 'target'>) => {
    const root = getRoot();
    const clickTarget = e?.target as HTMLElement;
    const isClickOnRoot = root === clickTarget;
    const isClickInsideRoot = root && clickTarget && root.contains(clickTarget);

    if (root !== undefined && (e === undefined || isClickOnRoot || isClickInsideRoot)) {
      const input = root.querySelector('.tag-option-focus-input');

      input?.focus();
      resetInputValueAndWidth(input);

      if (isInstanceShown()) {
        // 如果已经显示，只需要更新位置，不要销毁再重新弹出
        repositionTippyInstance();
        setIsInputTextFocus(true);
        onInputFocus?.();
      } else {
        setIsInputTextFocus(true);
        onInputFocus?.();
        if (showPopoverOnClick) {
          // 是否在点击时显示弹窗
          delayShowInstance(getPopTarget());
        }
      }
      return input;
    }
  };

  const repositionTippyInstance = () => {
    if (isInstanceShown()) {
      popInstanceUtil.repositionTippyInstance();
    }
  };

  const handleFulltextInput = (e: Event) => {
    const input = getTargetInput();
    if (input !== undefined && e.target === input) {
      const value = input.value;
      const charLen = getCharLength(value);
      const maxWidth = 500;
      const width = (charLen || 1) * INPUT_MIN_WIDTH;

      input.style.setProperty('width', `${width > maxWidth ? maxWidth : width}px`);
    }
  };

  const handleInputBlur = (e?: Pick<Event, 'target'>) => {
    const input = getTargetInput();
    if (input !== undefined && (e === undefined || e.target === input)) {
      resetInputValueAndWidth(input);
    }
  };

  const setDefaultInputWidth = () => {
    resetInputValueAndWidth();
  };

  const hideTippyInstance = () => {
    popInstanceUtil?.hide(180);
  };

  const hideTippyInstanceImmediate = () => {
    overlayTippy.notifyAnchorLost();
  };

  const resizeHeightObserver = (target: Element) => {
    if (!target) {
      return;
    }

    // 创建一个 ResizeObserver 实例
    resizeObserver = new ResizeObserver(entries => {
      for (const entry of entries) {
        // 获取元素的新高度
        const newHeight = entry.contentRect.height;

        if (newHeight !== sectionHeight.value) {
          sectionHeight.value = newHeight;
          repositionTippyInstance();
          onHeightChange?.(newHeight);
        }
      }
    });

    // 开始监听元素
    resizeObserver.observe(target);
  };

  watch(
    () => [props.value],
    () => {
      setModelValue(props.value);
    },
    { deep: true, immediate: true },
  );

  const handleWrapperClickCapture = (e: MouseEvent) => {
    isDocumentMousedown.value = handleWrapperClick?.(e, { getTippyInstance }) ?? true;
  };

  const setIsDocumentMousedown = (val: boolean) => {
    isDocumentMousedown.value = val;
  };

  const getPopTarget = () => {
    if (refTarget?.value && isElement(refTarget.value)) {
      return refTarget.value;
    }

    return getRoot();
  };

  const handleKeydown = (event: KeyboardEvent) => {
    if (isShortcutBlocked?.()) return;
    RetrieveHelper.beforeSlashKeyKeyDown(event, () => {
      // 检查按下的键是否是斜杠 "/"（需兼容不同键盘布局）
      const isSlashKey = event.key === '/' || event.keyCode === 191;
      const isEscKey = event.key === 'Escape' || event.keyCode === 27;

      if (isSlashKey && !popInstanceUtil.isShown()) {
        // 阻止浏览器默认行为（如打开浏览器搜索栏）
        event.preventDefault();
        const targetElement = getPopTarget();

        if (refTarget?.value && isElement(refTarget.value)) {
          delayShowInstance(targetElement);
          setTimeout(() => {
            afterShowKeyEnter?.();
          });
          return;
        }

        targetElement?.click?.();
        setTimeout(() => {
          afterShowKeyEnter?.();
        });
        return;
      }

      if (isEscKey && popInstanceUtil.isShown()) {
        setIsInputTextFocus(false);
        popInstanceUtil.hide(100);
      }
    });
  };

  const getTippyUtil = () => popInstanceUtil;

  onMounted(() => {
    instance = getCurrentInstance();
    document.addEventListener('mousedown', handleWrapperClickCapture, { capture: true });
    document?.addEventListener('keydown', handleKeydown);
    document?.addEventListener('click', handleContainerClick);

    setDefaultInputWidth();

    if (addInputListener) {
      document?.addEventListener('input', handleFulltextInput);
    }
    resizeHeightObserver(instance?.proxy?.$el);
  });

  onUnmounted(() => {
    uninstallInstance();
    document?.removeEventListener('click', handleContainerClick);
    if (addInputListener) {
      document?.removeEventListener('input', handleFulltextInput);
    }

    document.removeEventListener('mousedown', handleWrapperClickCapture, { capture: true });
    document?.removeEventListener('keydown', handleKeydown);
    resizeObserver?.disconnect();
    resizeObserver = null;
  });

  return {
    modelValue,
    isDocumentMousedown,
    isInputTextFocus,
    setIsInputTextFocus,
    setIsDocumentMousedown,
    repositionTippyInstance,
    hideTippyInstance,
    hideTippyInstanceImmediate,
    getTippyInstance,
    handleContainerClick,
    handleInputBlur,
    delayShowInstance,
    isInstanceShown,
    getTippyUtil,
  };
};
