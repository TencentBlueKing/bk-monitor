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
import { defineComponent, nextTick, onBeforeUnmount, reactive, shallowRef, watch } from 'vue';

import { spanDetail } from 'monitor-api/modules/apm_trace';

import transformTraceTree from '../../../../components/trace-view/model/transform-trace-data';
import useRequestAbort from '../../../../hooks/useRequestAbort';
import { useTraceStore } from '../../../../store/modules/trace';
import SpanDetails from '../../../main/span-details';

import type { Span } from '../../../../components/trace-view/typings';
export default defineComponent({
  name: 'ExploreSpanSlider',
  props: {
    /** 是否显示组件 */
    isShow: {
      type: Boolean,
      required: true,
    },
    /** 当前选中的应用 ID */
    appName: {
      type: String,
    },
    /** 当前选中的 spanID */
    spanId: {
      type: String,
    },
  },
  emits: {
    sliderClose: () => true,
  },
  setup(props, { emit }) {
    const store = useTraceStore();

    /** Span 详情数据 */
    const spanDetails = reactive<Partial<Span>>({});
    /** Span 详情请求 loading */
    const spanDetailLoading = shallowRef(false);
    const { run: runSpanDetail, abort: abortSpanDetail } = useRequestAbort(
      (params: { app_name?: string; span_id?: string }, { signal }) => spanDetail(params, { signal })
    );
    /** 当前 Span 详情请求序号，用于丢弃关闭或重开后的旧响应 */
    let spanDetailRequestSeq = 0;

    /**
     * @description 中止当前 Span 详情请求并复位 loading，避免关闭或重开时旧响应回填
     * @returns {void}
     */
    function cancelPending() {
      abortSpanDetail();
      spanDetailRequestSeq += 1;
      spanDetailLoading.value = false;
    }

    /**
     * @description 等待 show=false 提交后清空缓存数据，避免隐藏态触发详情补算
     * @returns {Promise<void>}
     */
    async function clearOnClose() {
      cancelPending();
      await nextTick();
      if (props.isShow) return;
      for (const key of Object.keys(spanDetails)) {
        delete spanDetails[key];
      }
    }

    /**
     * @description 获取 Span 详情数据；关闭后返回的旧响应会被请求序号丢弃
     * @returns {Promise<void>}
     */
    async function getSpanDetails() {
      cancelPending();
      // cancelPending 已生成新序号；旧响应据此丢弃，避免关闭/重开竞态
      const requestSeq = spanDetailRequestSeq;
      const params = {
        app_name: props.appName,
        span_id: props.spanId,
      };
      spanDetailLoading.value = true;
      try {
        const result = await runSpanDetail(params);
        if (requestSeq !== spanDetailRequestSeq || !props.isShow) return;
        // TODO：这里是东凑西凑出来的数据，代码并不严谨，后期需要调整。
        store.setSpanDetailData(result);

        result.trace_tree.traceID = result?.trace_tree?.spans?.[0]?.traceID;
        Object.assign(spanDetails, transformTraceTree(result.trace_tree)?.spans?.[0]);
      } catch {
        // 请求中止或失败时保持关闭态，避免回填隐藏详情
      } finally {
        if (requestSeq === spanDetailRequestSeq) {
          spanDetailLoading.value = false;
        }
      }
    }

    /**
     * @description 关闭侧边栏回调
     * @param {boolean} isShow 侧边栏显隐状态
     * @returns {void}
     */
    function handleSliderShowChange(isShow: boolean) {
      if (isShow) {
        return;
      }
      emit('sliderClose');
    }

    watch(
      () => props.isShow,
      val => {
        if (val && props.spanId) {
          getSpanDetails();
          return;
        }
        void clearOnClose();
      },
      {
        immediate: true,
      }
    );

    onBeforeUnmount(cancelPending);

    return {
      spanDetails,
      spanDetailLoading,
      handleSliderShowChange,
    };
  },
  render() {
    const { isShow, spanDetails, spanDetailLoading, handleSliderShowChange } = this;

    return (
      <SpanDetails
        isPageLoading={spanDetailLoading}
        show={isShow}
        spanDetails={spanDetails as Span}
        onShow={handleSliderShowChange}
      />
    );
  },
});
