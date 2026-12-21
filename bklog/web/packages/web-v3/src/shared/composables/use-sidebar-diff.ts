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

import { computed, onScopeDispose, shallowRef, toValue, type MaybeRefOrGetter } from 'vue';
import { createChangeDetector } from '@/shared/lib/change-detector';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import useLocale from '@/shared/composables/use-locale';

export function useSidebarDiff<Form extends object>(formData: MaybeRefOrGetter<Form>) {
  const { t } = useLocale();
  const session = shallowRef<ReturnType<typeof createChangeDetector>>();
  const isDataInit = computed(() => !!session.value);
  const isChange = computed(() => session.value?.hasChanges() ?? false);
  let cancelPending: (() => void) | undefined;
  onScopeDispose(() => {
    cancelPending?.();
    session.value = undefined;
  });

  function initSidebarFormData() {
    cancelPending?.();
    const detector = createChangeDetector(() => toValue(formData));
    detector.captureBaseline();
    session.value = detector;
  }

  function isSidebarClosed(): Promise<boolean> {
    // 重复点击只允许第一次调用方执行关闭，不能共用同一个成功结果。
    if (cancelPending) return Promise.resolve(false);
    if (session.value && !session.value.hasChanges()) {
      session.value = undefined;
      return Promise.resolve(true);
    }
    return new Promise(resolve => {
      const finish = (confirmed: boolean) => {
        if (cancelPending !== cancel) return;
        cancelPending = undefined;
        if (confirmed) session.value = undefined;
        resolve(confirmed);
      };
      const cancel = () => {
        finish(false);
        dialog?.close();
      };
      const dialog = showConfirmation({
        extCls: 'sideslider-close-cls',
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        confirmFn: () => finish(true),
        cancelFn: () => finish(false),
        onClose: () => finish(false),
      });
      cancelPending = cancel;
    });
  }

  return { isChange, isDataInit, isSidebarClosed, initSidebarFormData, handleCloseSidebar: isSidebarClosed };
}
