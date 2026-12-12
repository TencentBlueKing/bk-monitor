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
import { type MaybeRefOrGetter, onBeforeUnmount, shallowRef, toValue, watch } from 'vue';

import { storeToRefs } from 'pinia';

import { getAiWhale, getExistingAiWhale, subscribeAiWhaleEntryEnabled } from '@/components/ai-whale/handle';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';

import type { AiWhaleSidebarHandle } from 'monitor-pc/components/ai-whale/types';

/**
 * 告警详情与 AI 小鲸的联动：
 * - 详情打开期间向小鲸注册侧边栏位置，可通过菜单手动停靠；
 * - 宽屏诊断默认停靠，为详情保留操作空间。窄屏沿用可关闭的浮窗。
 */
export const useAiWhaleSidebar = (enabled: MaybeRefOrGetter<boolean>) => {
  const { alarmId, bizId } = storeToRefs(useAlarmCenterDetailStore());
  /** 是否渲染侧边栏占位节点，小鲸贴合到它上面 */
  const docked = shallowRef(false);
  const entryEnabled = shallowRef(false);
  const stop = subscribeAiWhaleEntryEnabled(value => {
    entryEnabled.value = value;
  });
  let registration: AiWhaleSidebarHandle | null = null;
  let version = 0;

  let resolveDock: ((ready: boolean) => void) | undefined;
  const finishDock = (ready: boolean) => {
    resolveDock?.(ready);
    resolveDock = undefined;
  };

  const unregister = () => {
    finishDock(false);
    version += 1;
    registration?.unregister();
    registration = null;
  };

  /** 小鲸还没加载时不注册，等首次诊断加载完再补 */
  const register = async () => {
    unregister();
    if (!entryEnabled.value || !toValue(enabled) || !alarmId.value) {
      docked.value = false;
      return;
    }
    const current = ++version;
    const whale = await getExistingAiWhale()?.catch(() => null);
    if (!whale || current !== version) return;
    registration = whale.registerSidebar({
      alarmId: alarmId.value,
      bizId: bizId.value,
      onOpen: () => {
        docked.value = true;
      },
    });
  };

  const diagnose = async () => {
    if (!entryEnabled.value || !toValue(enabled) || !alarmId.value) return;
    const current = version;
    const whale = await getAiWhale();
    if (!whale || current !== version || !entryEnabled.value || !toValue(enabled)) return;
    if (resolveDock) return;
    if (!docked.value && window.matchMedia('(min-width: 1200px)').matches) {
      // 等实际停靠后再发起诊断，让小鲸记录诊断前的浮窗可见状态。
      const ready = new Promise<boolean>(resolve => {
        resolveDock = resolve;
      });
      docked.value = true;
      if (!(await ready) || current !== version || !docked.value) return;
    }
    whale.diagnoseAlert({ alarmId: alarmId.value, bizId: bizId.value });
    if (!registration) register();
  };

  const onDocked = () => finishDock(true);

  const closeSidebar = () => {
    finishDock(false);
    docked.value = false;
  };

  watch([entryEnabled, () => toValue(enabled), alarmId, bizId], register, { immediate: true });
  onBeforeUnmount(() => {
    stop?.();
    unregister();
  });

  return { closeSidebar, diagnose, docked, entryEnabled, onDocked };
};
