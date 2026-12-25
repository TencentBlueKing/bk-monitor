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
import { defineComponent, onBeforeUnmount, onMounted, provide, type PropType, ref, shallowRef } from 'vue';

import { resultRenderQueueKey, resultRenderSettingsKey } from '@/shared/composables/result-render-settings';

import type { ResultSettingsViewport } from './use-result-settings-viewport';

import './row-render.scss';

export default defineComponent({
  props: {
    rowIndex: {
      type: Number,
      default: 0,
    },
    settingsViewport: {
      type: Object as PropType<ResultSettingsViewport>,
      required: true,
    },
  },
  emits: ['row-click', 'row-visible', 'row-mousedown', 'row-mouseup', 'rowClick', 'rowMousedown', 'rowMouseup', 'rowVisible'],
  setup(props, { slots, emit }) {
    const refRootContainer= ref<HTMLElement>();
    const refRowNodeRoot= ref<HTMLElement>();
    const isRowIntersecting = ref(false);
    provide('isRowIntersecting', isRowIntersecting);

    const settings = shallowRef(props.settingsViewport.settings.value);
    const queue = props.settingsViewport.createQueue();
    provide(resultRenderQueueKey, queue);
    provide(resultRenderSettingsKey, settings);

    let unregister: (() => void) | undefined;
    onMounted(() => {
      if (!refRootContainer.value) return;
      unregister = props.settingsViewport.observe(refRootContainer.value, snapshot => {
        settings.value = snapshot;
        // This is a first-render latch, not the current visibility of the row.
        isRowIntersecting.value = true;
      }, queue);
    });
    onBeforeUnmount(() => unregister?.());

    const handleRowClick = (e: MouseEvent) => {
      emit('row-click', e);
    };

    const handleRowMousedown = (e: MouseEvent) => {
      emit('row-mousedown', e);
    };

    const handleRowMouseup = (e: MouseEvent) => {
      emit('row-mouseup', e);
    };

    const renderRowVNode = () => {
      return (
        <div
          ref={refRootContainer}
          data-row-index={props.rowIndex}
          onClick={handleRowClick}
          onMousedown={handleRowMousedown}
          onMouseup={handleRowMouseup}
        >
          <div
            ref={refRowNodeRoot}
            class={['bklog-row-observe', { 'is-pending': false }]}
            data-row-index={props.rowIndex}
          >
            {slots.default?.()}
          </div>
        </div>
      );
    };
    return {
      renderRowVNode,
    };
  },
  render() {
    return this.renderRowVNode();
  },
});
