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
import { type MaybeRefOrGetter, type Ref, readonly, shallowRef, toValue, watch } from 'vue';

/**
 * @description useLatch — 首次命中 true 后保持 true 的只读状态
 *
 * 适用于「首次需要时挂载、之后只隐藏不卸载」的懒挂载场景：
 * 显隐状态仍由调用方实时控制，挂载条件由本 Hook 锁定，避免组件在
 * 显隐状态尚未同步到子组件时被父级卸载。
 *
 * 边界：仅支持同步布尔条件；命中后不再复位；不负责卸载和资源释放。
 *
 * @param source 原始显隐或打开条件，支持 ref 或 getter
 * @returns 首次为 true 后恒为 true 的只读引用
 */
export const useLatch = (source: MaybeRefOrGetter<boolean>): Readonly<Ref<boolean>> => {
  /** 首次命中后保持为 true 的只读状态源 */
  const latched = shallowRef(toValue(source));
  if (latched.value) return readonly(latched);

  const stop = watch(
    () => toValue(source),
    value => {
      if (!value) return;
      latched.value = true;
      stop();
    }
  );

  return readonly(latched);
};
