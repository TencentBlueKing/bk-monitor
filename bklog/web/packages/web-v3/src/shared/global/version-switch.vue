<script setup lang="ts">import { asDictionary } from '@/shared/utils/typed-record';

  import useLocale from '@/shared/composables/use-locale';
  import { computed } from 'vue';

  const props = defineProps({
    version: {
      type: String,
      default: 'v2',
    },
  });

  const { t } = useLocale();

  const textMap = asDictionary({
    v2: t('回到旧版'),
    v1: t('切换新版'),
  });
  const showText = computed(() => {
    return textMap[props.version];
  });

  const handleVersionChanged = () => {
    const nextVersion = props.version === 'v2' ? 'v1' : 'v2';
    localStorage.setItem('retrieve_version', nextVersion);
    window.location.reload();
  };
</script>
<template>
  <div
    class="bklog-version-switch"
    @click="handleVersionChanged"
  >
    <span class="bklog-icon bklog-qiehuanbanben"></span>{{ showText }}
  </div>
</template>
<style lang="scss" scoped>
  .bklog-version-switch {
    display: flex;
    align-items: center;
    justify-content: center;
    width: 90px;
    height: 100%;
    font-size: 12px;
    color: var(--bklog-brand-primary);
    cursor: pointer;
    background: var(--bklog-surface);

    span {
      margin-right: 6px;
      font-size: 16px;
    }
  }
</style>
