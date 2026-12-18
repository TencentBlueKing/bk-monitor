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

import { defineAsyncComponent, defineComponent, h, type AsyncComponentLoader, type Component, type Ref } from 'vue';

type VersionHook = () => Readonly<Ref<boolean>>;

export interface AsyncViewOptions {
  loadingComponent?: Component;
  errorComponent?: Component;
  delay?: number;
}

function mark(name: string, start?: number) {
  try {
    return globalThis.performance?.mark?.(name, { detail: start })?.startTime;
  } catch {
    // User Timing is optional and must never change the loader's result.
  }
}

export function timedManageLoader<T>(stage: 'layout' | 'content', loader: () => Promise<T>) {
  return async () => {
    const start = mark(`bklog:manage-${stage}-start`);
    try {
      return await loader();
    } finally {
      // Nested routes can import multiple child components concurrently.
      mark(`bklog:manage-${stage}-end`, start);
    }
  };
}

const wrapAsyncLoader = (loader: AsyncComponentLoader, options?: AsyncViewOptions) =>
  options?.loadingComponent
    ? defineAsyncComponent({
        loader,
        loadingComponent: options.loadingComponent,
        errorComponent: options.errorComponent,
        delay: options.delay ?? 0,
      })
    : defineAsyncComponent(loader);

// The route chooses one loader reactively; the unselected branch stays lazy.
export function createVersionedAsyncView(
  useVersion: VersionHook,
  currentLoader: AsyncComponentLoader,
  previousLoader: AsyncComponentLoader,
  options?: AsyncViewOptions,
) {
  const current = wrapAsyncLoader(currentLoader, options);
  const previous = wrapAsyncLoader(previousLoader, options);
  return defineComponent({
    compatConfig: { MODE: 3 },
    setup() {
      const isV2Enabled = useVersion();
      return () => h(isV2Enabled.value ? current : previous);
    },
  });
}

export function createManageAsyncView(
  useVersion: VersionHook,
  loader: AsyncComponentLoader,
  options?: AsyncViewOptions,
) {
  const component = wrapAsyncLoader(loader, options);
  return defineComponent({
    compatConfig: { MODE: 3 },
    setup() {
      const isV2Enabled = useVersion();
      return () => h(component, { showSubNav: !isV2Enabled.value });
    },
  });
}
