import { type MaybeRefOrGetter, onBeforeUnmount, shallowRef, toValue, watch } from 'vue';

import { storeToRefs } from 'pinia';

import { getAiWhale, getExistingAiWhale, subscribeAiWhaleEntryEnabled } from '@/components/ai-whale/handle';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';

import type { AiWhaleSidebarHandle } from 'monitor-pc/components/ai-whale/types';

/**
 * 告警详情与 AI 小鲸的联动：
 * - 详情打开期间向小鲸注册侧边栏位置，用户在小鲸里选「侧边栏」后才内嵌到详情右侧；
 * - 「AI 诊断」只在当前会话发送诊断提问，不内嵌。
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

  const unregister = () => {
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
    whale.diagnoseAlert({ alarmId: alarmId.value, bizId: bizId.value });
    if (!registration) register();
  };

  const closeSidebar = () => {
    docked.value = false;
  };

  watch([entryEnabled, () => toValue(enabled), alarmId, bizId], register, { immediate: true });
  onBeforeUnmount(() => {
    stop?.();
    unregister();
  });

  return { closeSidebar, diagnose, docked, entryEnabled };
};
