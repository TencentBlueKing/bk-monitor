<script setup>

import { Popup as TPopup } from 'tdesign-vue-next';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { computed, ref } from 'vue';
  import FieldsSetting from '../result-comp/fields-setting';


  const store = useApplicationStore();
  const isShowFieldsSetting = ref(false);
  const canDismissPopup = ref(true);

  const retrieveParams = computed(() => store.retrieveParams);

  const emit = defineEmits(['update-log-fields', 'fields-updated', 'should-retrieve', "updateLogFields", "fieldsUpdated", "shouldRetrieve"]);

  const handleDropdownHide = () => {
    isShowFieldsSetting.value = false;
    canDismissPopup.value = true;
    requestFiledConfig();
  };
  const requestFiledConfig = () => {
    // !!TODO 用store监听去更新原始日志旁边的快速选中下拉框
  };
  const handleDropdownShow = () => {
    isShowFieldsSetting.value = true;
  };

  const closeDropdown = () => {
    handleDropdownHide();
  };
  const handleVisibleChange = visible => {
    if (visible) handleDropdownShow();
    else if (canDismissPopup.value) handleDropdownHide();
  };
  const modifyFields = (displayFieldNames, showFieldAlias) => {
    emit('fields-updated', displayFieldNames, showFieldAlias);
    emit('should-retrieve');
  };

  const confirmModifyFields = (displayFieldNames, showFieldAlias) => {
    modifyFields(displayFieldNames, showFieldAlias);
    closeDropdown();
  };

  const cancelModifyFields = () => {
    closeDropdown();
  };

  const setCanDismissPopup = (status = true) => {
    canDismissPopup.value = status;
  };
</script>
<template>
  <TPopup
    :visible="isShowFieldsSetting"
    attach="body"
    placement="bottom-right"
    overlay-class-name="bklog-fields-setting-popup"
    :popper-options="{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 15] } }] }"
    show-arrow
    trigger="click"
    @visible-change="handleVisibleChange"
  >
    <slot name="trigger">
      <div class="field-setting">
        <i class="bklog-icon bklog-setting" />
        {{ $t('字段配置') }}
      </div>
    </slot>
    <template #content>
      <div class="fields-setting-container">
        <FieldsSetting
          v-if="isShowFieldsSetting"
          :retrieve-params="retrieveParams"
          @cancel="cancelModifyFields"
          @confirm="confirmModifyFields"
          @modify-fields="modifyFields"
          @set-popper-instance="setCanDismissPopup"
        />
      </div>
    </template>
  </TPopup>
</template>
