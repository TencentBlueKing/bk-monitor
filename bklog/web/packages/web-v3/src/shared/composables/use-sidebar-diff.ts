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
  onScopeDispose(() => { session.value = undefined; });

  function initSidebarFormData() {
    const detector = createChangeDetector(() => toValue(formData));
    detector.captureBaseline();
    session.value = detector;
  }

  function isSidebarClosed(): Promise<boolean> {
    const current = session.value;
    return new Promise(resolve => {
      const confirm = () => {
        if (session.value !== current) return resolve(false);
        session.value = undefined;
        resolve(true);
      };
      // 关闭时同步读取，避免同一轮输入尚未触发 watch，或 Date 被原地修改。
      if (!current || current.hasChanges()) {
        showConfirmation({
          extCls: 'sideslider-close-cls',
          title: t('确认离开当前页？'),
          subTitle: t('离开将会导致未保存信息丢失'),
          okText: t('离开'),
          confirmFn: confirm,
          cancelFn: () => resolve(false),
        });
      } else confirm();
    });
  }

  return { isChange, isDataInit, isSidebarClosed, initSidebarFormData, handleCloseSidebar: isSidebarClosed };
}
