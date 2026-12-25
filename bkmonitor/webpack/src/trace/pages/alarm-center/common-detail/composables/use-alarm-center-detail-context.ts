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
import { type InjectionKey, inject, provide } from 'vue';

import { createPinia, disposePinia, getActivePinia, setActivePinia } from 'pinia';

import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';

/** 告警详情 store 实例类型 */
export type AlarmCenterDetailStoreInstance = ReturnType<typeof useAlarmCenterDetailStore>;

/** 局部告警详情 store 注入 key */
const SCOPED_ALARM_DETAIL_STORE_KEY: InjectionKey<AlarmCenterDetailStoreInstance> = Symbol(
  'scopedAlarmCenterDetailStore'
);

/** 创建并向子树提供独立的告警详情 store，避免内嵌面板改写外层全局 store */
export function provideScopedAlarmCenterDetailStore() {
  const previousPinia = getActivePinia();
  const scopedPinia = createPinia();
  const store = useAlarmCenterDetailStore(scopedPinia);
  if (previousPinia) setActivePinia(previousPinia);

  provide(SCOPED_ALARM_DETAIL_STORE_KEY, store);

  return {
    store,
    dispose: () => disposePinia(scopedPinia),
  };
}

/** 获取当前上下文告警详情 store；未提供局部 store 时回退为原全局详情 store */
export function useAlarmCenterDetailStoreContext(): AlarmCenterDetailStoreInstance {
  return inject(SCOPED_ALARM_DETAIL_STORE_KEY, null) || useAlarmCenterDetailStore();
}
