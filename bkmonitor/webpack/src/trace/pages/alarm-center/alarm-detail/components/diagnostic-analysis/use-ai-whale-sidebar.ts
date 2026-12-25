import { type MaybeRefOrGetter, onBeforeUnmount, shallowRef, toValue, watch } from 'vue';

import { storeToRefs } from 'pinia';

import { getAiWhale, getExistingAiWhale, subscribeAiWhaleEntryEnabled } from '@/components/ai-whale/handle';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';

import type { AiWhaleHandle, AiWhaleSidebarHandle } from 'monitor-pc/components/ai-whale/types';

/**
 * 详情页和抽屉共用侧栏位置。「AI 诊断」和手动停靠都通过 onOpen 渲染占位节点，
 * 只有点击诊断入口才提问，切换告警或手动停靠不触发诊断。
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

  const ensureSidebar = (whale: AiWhaleHandle) => {
    registration ??= whale.registerSidebar({
      alarmId: alarmId.value,
      bizId: bizId.value,
      onOpen: () => {
        docked.value = true;
      },
    });
  };

  /** 打开详情时只注册已有的小鲸实例，不提前加载。 */
  const register = async () => {
    unregister();
    if (!entryEnabled.value || !toValue(enabled) || !alarmId.value) {
      docked.value = false;
      return;
    }
    const current = version;
    const whale = await getExistingAiWhale()?.catch(() => null);
    if (whale && current === version) ensureSidebar(whale);
  };

  const diagnose = async () => {
    if (!entryEnabled.value || !toValue(enabled) || !alarmId.value) return;
    const current = version;
    const whale = await getAiWhale();
    if (!whale || current !== version || !entryEnabled.value || !toValue(enabled)) return;
    // 独立详情页可能在首次诊断时才加载小鲸，必须先提供本次告警的停靠位置。
    ensureSidebar(whale);
    whale.diagnoseAlert({ alarmId: alarmId.value, bizId: bizId.value, openInSidebar: true });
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
