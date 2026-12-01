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
    box-sizing: border-box;
    height: var(--bklog-control-size-medium);
    padding: 0 var(--bklog-space-12);
    font-family: inherit;
    font-size: var(--bklog-font-body);
    font-weight: 400;
    line-height: var(--bklog-line-height-body);
    color: var(--bklog-navigation-header-text);
    white-space: nowrap;
    cursor: pointer;
    background: transparent;
    border: 0;
    border-radius: var(--bklog-standard-control-radius);
    outline: none;
    appearance: none;

    .bklog-icon {
      font-size: var(--bklog-font-large);
      line-height: 1;
    }

    &:hover,
    &:active {
      color: var(--bklog-navigation-selector-text);
      background: var(--bklog-navigation-selector-surface);
    }

    &:focus-visible {
      outline: var(--bklog-border-width) solid var(--bklog-brand-primary);
      outline-offset: var(--bklog-space-2);
    }

    &.is-dark {
      color: var(--bklog-navigation-header-text);
      background: transparent;

      &:hover,
      &:active {
        color: var(--bklog-navigation-selector-text);
        background: var(--bklog-navigation-selector-surface);
      }
    }
  }
</style>
