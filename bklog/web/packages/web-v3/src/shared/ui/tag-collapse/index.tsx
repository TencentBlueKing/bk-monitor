/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { Tag as TTag, Tooltip as TTooltip, type TagProps } from 'tdesign-vue-next';
import { ref, watch } from 'vue';

import { overlayRegistry } from '@/shared/global/overlay/overlay-registry.js';

import { computeCollapsedVisibleCount } from './visible-count';

import './index.scss';

export interface MeasuredTag {
  label: string;
  closable: boolean;
}

/** 与真实控件同级渲染测量行，避免根据已折叠的标签反推宽度。 */
export function useTagCollapse(rightReserve: () => number = () => 0) {
  const measureRef = ref<HTMLElement | null>(null);
  const visibleCount = ref(0);
  const tooltipZIndex = ref(overlayRegistry.nextZIndex());

  function recompute() {
    const measure = measureRef.value;
    const input = measure?.parentElement?.querySelector<HTMLElement>('.t-tag-input > .t-input');
    if (!measure || !input) return;
    const width = input.getBoundingClientRect().width;
    if (!width) return;
    const style = getComputedStyle(input);
    const left = Number.parseFloat(style.paddingLeft) || 0;
    const right = Math.max(Number.parseFloat(style.paddingRight) || 0, rightReserve());
    const editor = input.querySelector<HTMLElement>(':scope > .t-input__inner');
    const editorWidth = editor ? Number.parseFloat(getComputedStyle(editor).minWidth) || 0 : 0;
    const widths = Array.from(measure.children, node => Math.ceil(node.getBoundingClientRect().width));
    const moreBadgeWidth = widths.pop();
    visibleCount.value = computeCollapsedVisibleCount({
      tagWidths: widths,
      availableWidth: Math.max(1, width - left - right - editorWidth - 6),
      gap: Number.parseFloat(getComputedStyle(measure).columnGap) || 4,
      moreBadgeWidth,
    });
  }

  watch(rightReserve, recompute, { flush: 'post' });

  watch(
    measureRef,
    (measure, _, onCleanup) => {
      if (!measure) {
        visibleCount.value = 0;
        return;
      }
      recompute();
      // 测量行宽度可能已经达到容器上限，此时标签替换或排序不会触发尺寸变化。
      const content = new MutationObserver(recompute);
      content.observe(measure, {
        childList: true,
        subtree: true,
        characterData: true,
        attributeFilter: ['class'],
      });
      onCleanup(() => content.disconnect());
      if (typeof ResizeObserver === 'undefined') return;
      const observer = new ResizeObserver(recompute);
      observer.observe(measure);
      const input = measure.parentElement?.querySelector('.t-tag-input > .t-input');
      if (input) {
        observer.observe(input);
        const editor = input.querySelector(':scope > .t-input__inner');
        if (editor) observer.observe(editor);
      }
      onCleanup(() => observer.disconnect());
    },
    { flush: 'post' },
  );

  function renderMeasure(tags: MeasuredTag[]) {
    if (tags.length < 2) return null;
    return (
      <div ref={measureRef} class='bklog-tag-input__measure' aria-hidden='true'>
        {tags.map(tag => (
          <span class={['bklog-tag-input__measure-tag', { 'has-close': tag.closable }]}>{tag.label}</span>
        ))}
        <span class='bklog-tag-input__measure-tag bklog-tag-input__measure-more'>+{tags.length}</span>
      </div>
    );
  }

  const renderBadge = (count: number, tooltipText: string, size: TagProps['size']) => {
    return (
      <TTooltip
        content={tooltipText}
        placement='top'
        theme='default'
        zIndex={tooltipZIndex.value}
        overlayClassName='bklog-popover-stop bklog-tag-input__collapsed-tooltip'
      >
        <span
          class='bklog-tag-input__collapsed-wrap'
          onMouseenter={() => {
            tooltipZIndex.value = overlayRegistry.nextZIndex();
          }}
        >
          <TTag size={size} closable={false} title='' class='bklog-tag-input__collapsed-tag'>
            +{count}
          </TTag>
        </span>
      </TTooltip>
    );
  };

  return { visibleCount, renderMeasure, renderBadge };
}
