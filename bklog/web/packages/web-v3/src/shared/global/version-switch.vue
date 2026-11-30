<script setup lang="ts">import { asDictionary } from '@/shared/utils/typed-record';

  import useLocale from '@/shared/composables/use-locale';
  import { computed } from 'vue';

  const props = defineProps({
    version: {
      type: String,
      default: 'v2',
    },
    theme: {
      type: String,
      default: 'light',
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
  <button
    type="button"
    :class="['bklog-version-switch', { 'is-dark': props.theme === 'dark' }]"
    @click="handleVersionChanged"
  >
    <span class="bklog-icon bklog-qiehuanbanben"></span>
    <span class="version-switch-text">{{ showText }}</span>
  </button>
</template>
<style lang="scss" scoped>
  .bklog-version-switch {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: var(--bklog-space-4);
    height: 100%;
    font-size: 12px;
    color: var(--bklog-brand-primary);
    cursor: pointer;
    background: var(--bklog-surface);

      &:hover {
        color: var(--bklog-text-inverse);
        background: color-mix(in srgb, var(--bklog-brand-primary) 32%, var(--bklog-navigation-selector-surface));
      }
    }
  }
</style>
