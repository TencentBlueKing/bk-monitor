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
import { shallowRef } from 'vue';

import { useTimeoutFn } from '@vueuse/core';

/** 本地追加的加载动效时长，单位为毫秒。 */
const loadMoreDelay = 300;

/**
 * 管理结果列表的本地展示条数
 * @description 加载时先显示反馈，再按批次扩大切片范围。重置或卸载时取消待追加的批次。
 * @param {number} pageSize - 初始展示条数及每次追加条数
 * @returns 展示条数、加载状态及操作方法
 */
export function useResultLimit(pageSize: number) {
  const limit = shallowRef(pageSize);
  const {
    isPending: loading,
    start,
    stop,
  } = useTimeoutFn(
    () => {
      limit.value += pageSize;
    },
    loadMoreDelay,
    { immediate: false }
  );

  /** 开始追加下一批结果，加载中忽略重复操作。 */
  function loadMore() {
    if (!loading.value) start();
  }

  /** 切换结果或分组时，取消旧批次并恢复初始展示条数。 */
  function reset() {
    stop();
    limit.value = pageSize;
  }

  return { limit, loading, loadMore, reset };
}
