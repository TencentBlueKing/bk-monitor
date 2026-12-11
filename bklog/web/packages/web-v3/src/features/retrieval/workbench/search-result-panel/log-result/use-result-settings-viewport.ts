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

import { type Ref, watch } from 'vue';

import type { ResultRenderSettings } from '@/shared/composables/result-render-settings';

export function useResultSettingsViewport(settings: Readonly<Ref<ResultRenderSettings>>) {
  type ApplySettings = (snapshot: ResultRenderSettings) => void;
  const rows = new Map<Element, ApplySettings>();
  const visibleRows = new Set<ApplySettings>();

  const updateVisibility = (entries: IntersectionObserverEntry[], applyOnEnter: boolean) => {
    // Only the last record for a row matters if it crossed the edge more than once.
    const visibility = new Map<ApplySettings, boolean>();
    for (const { target, isIntersecting } of entries) {
      const apply = rows.get(target);
      if (apply) visibility.set(apply, isIntersecting);
    }
    for (const [apply, visible] of visibility) {
      if (visible) {
        const entering = !visibleRows.has(apply);
        visibleRows.add(apply);
        if (entering && applyOnEnter) apply(settings.value);
      } else {
        visibleRows.delete(apply);
      }
    }
  };

  // The implicit root accounts for clipping by all scroll ancestors, including embedded hosts.
  const observer = typeof IntersectionObserver === 'undefined'
    ? undefined
    : new IntersectionObserver(entries => updateVisibility(entries, true));
  const stop = watch(settings, snapshot => {
    if (observer) updateVisibility(observer.takeRecords(), false);
    for (const apply of visibleRows) apply(snapshot);
  });

  return {
    settings,
    observe(target: Element, apply: ApplySettings) {
      rows.set(target, apply);
      if (observer) {
        observer.observe(target);
      } else {
        visibleRows.add(apply);
        apply(settings.value);
      }
      return () => {
        observer?.unobserve(target);
        rows.delete(target);
        visibleRows.delete(apply);
      };
    },
    dispose() {
      stop();
      observer?.disconnect();
      rows.clear();
      visibleRows.clear();
    },
  };
}

export type ResultSettingsViewport = ReturnType<typeof useResultSettingsViewport>;
