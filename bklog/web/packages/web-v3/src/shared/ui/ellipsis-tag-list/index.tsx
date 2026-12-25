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
import { computed, defineComponent, onUnmounted, onUpdated, type PropType, ref, watch, watchPostEffect } from 'vue';

import PopInstanceUtil from '../../global/pop-instance-util';

import type { Placement } from 'tippy.js';

import './index.scss';

export default defineComponent({
  props: {
    list: {
      type: Array,
      required: true,
      default: () => {},
    },
    itemRender: {
      type: Function,
      default: undefined,
    },
    activeEllipsisCount: {
      type: Boolean,
      default: false,
    },
    hiddenClassName: {
      type: String,
      default: 'bklog-v3-ellipsis-hidden',
    },
    tagWidth: {
      type: Number,
      default: 30,
    },
    showFullTooltip: {
      type: String as PropType<'auto' | 'disable' | 'enable'>,
      default: 'auto',
    },
    placement: {
      type: String as PropType<Placement>,
      default: 'auto',
    },
  },
  setup(props, { slots }) {
    const refRootElement = ref<HTMLElement>();
    const refContainerElement = ref<HTMLElement>();
    const refEllipsisNumElement = ref<HTMLElement>();
    const moreItemNum = ref(0);
    const showTooltip = computed(() =>
      props.showFullTooltip === 'enable' || (props.showFullTooltip === 'auto' && moreItemNum.value > 0),
    );

    let toolTipInstance: PopInstanceUtil | undefined;

    const updateOverflow = () => {
      if (!props.activeEllipsisCount && !moreItemNum.value) return;
      const root = refRootElement.value;
      const container = refContainerElement.value;
      if (!root || !container) return;

      const items = Array.from(container.children);
      for (const item of items) item.classList.remove(props.hiddenClassName);
      let visible = items.length;
      // 外层已扣除快捷键等兄弟元素。比较同一坐标系的边界，避免小数像素取整误判。
      const { right, width } = root.getBoundingClientRect();
      const lastRight = () => items[visible - 1].getBoundingClientRect().right;
      if (props.activeEllipsisCount && width && visible > 1 && lastRight() > right) {
        const reserved = Math.max(props.tagWidth, refEllipsisNumElement.value?.getBoundingClientRect().width ?? 0);
        do {
          visible--;
        } while (visible > 1 && lastRight() > right - reserved);
        for (const item of items.slice(visible)) item.classList.add(props.hiddenClassName);
      }
      moreItemNum.value = items.length - visible;
    };

    // 选中项改变时可用宽度不一定变化，窗口拉宽时也要能恢复已折叠项。
    onUpdated(updateOverflow);
    watchPostEffect((onCleanup) => {
      const root = refRootElement.value;
      if (!root || !props.activeEllipsisCount) return;
      const observer = new ResizeObserver(updateOverflow);
      observer.observe(root);
      onCleanup(() => observer.disconnect());
    });

    const handleMouseenter = (e: MouseEvent) => {
      if (!showTooltip.value) return;
      if (!toolTipInstance) {
        toolTipInstance = new PopInstanceUtil({
          refContent: () => {
            if (!refContainerElement.value) return null;
            const div = document.createElement('div');
            div.classList.add('bklog-v3-ellipsis-more-tip');
            const content = refContainerElement.value.cloneNode(true) as HTMLElement;
            for (const item of Array.from(content.children)) item.classList.remove(props.hiddenClassName);
            div.append(content);
            div.onmouseenter = () => toolTipInstance?.cancelHide();
            div.onmouseleave = () => toolTipInstance?.hide();
            return div;
          },
          tippyOptions: {
            placement: props.placement,
            theme: 'log-light',
            appendTo: document.body,
            popperOptions: { strategy: 'fixed' },
          },
        });
      }

      toolTipInstance.cancelHide();
      toolTipInstance.show(e.currentTarget);
    };

    watch([showTooltip, () => props.list], () => toolTipInstance?.hide());
    onUnmounted(() => toolTipInstance?.uninstallInstance());

    return () => (
      <div
        ref={refRootElement}
        class='bklgo-v3-ellipsis-tag-list'
        onMouseenter={handleMouseenter}
        onMouseleave={() => toolTipInstance?.hide(120)}
        onClick={() => toolTipInstance?.hide()}
      >
        <div ref={refContainerElement}>
          {props.list.map(item => {
            if (typeof props.itemRender === 'function') {
              return props.itemRender(item);
            }

            return slots.item?.(item) ?? <span>{item}</span>;
          })}
        </div>
        {moreItemNum.value > 0 ? (
          <span
            ref={refEllipsisNumElement}
            class='bklog-v3-ellipsis-num'
          >
            +{moreItemNum.value}
          </span>
        ) : null}
      </div>
    );
  },
});
