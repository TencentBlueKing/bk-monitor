<!--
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
-->

<script setup>
import { Popup as TPopup } from 'tdesign-vue-next';
import { renderDropdownListSkeleton } from '@/shared/ui/loading/list-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { computed, ref } from 'vue';

  import useLocale from '@/shared/composables/use-locale';

  import { useRoute } from "vue-router";



  const store = useApplicationStore();
  const route = useRoute();
  const { $t } = useLocale();

  const emit = defineEmits(['select-fields-config', "selectFieldsConfig"]);

  const isDropdownShow = ref(false);
  const isLoading = ref(false);
  const configList = ref([]);

  const unionIndexList = computed(() => store.unionIndexList);
  const isUnionSearch = computed(() => store.isUnionSearch);
  const isSceneMode = computed(() => store.isSceneMode);

  const handleVisibleChange = visible => {
    isDropdownShow.value = visible;
    if (visible) getFiledConfigList();
  };

  const getFiledConfigList = async () => {
    isLoading.value = true;
    try {
      const requestName = (isSceneMode.value ? ServicesInstance.retrieve.sceneListConfig : ServicesInstance.retrieve.getFieldsListConfig);
      const data = isSceneMode.value
        ? {
            bk_biz_id: store.bkBizId,
            scene_id: store.indexItem.scene_active,
            scope: 'default',
          }
        : {
            ...(isUnionSearch.value
              ? { index_set_ids: unionIndexList.value }
              : { index_set_id: window.__IS_MONITOR_COMPONENT__ ? route.query.indexId : route.params.indexId }),
            scope: 'default',
            index_set_type: isUnionSearch.value ? 'union' : 'single',
          };
      const res = await requestName({ data });
      configList.value = res.data;
    } catch {
      // 配置加载失败时保留当前列表，错误由请求层统一处理
    } finally {
      isLoading.value = false;
    }
  };
  const handleClickManagementConfig = () => {
    isDropdownShow.value = false;
    store.updateShowFieldsConfigPopoverNum(1);
  };

  const handleClickSelectConfig = item => {
    store.updateIsSetDefaultTableColumn(false);
    store.userFieldConfigChange({
        displayFields: item.display_fields,
        fieldsWidth: {},
      })
      .then(() => {
        store.resetVisibleFields(item.display_fields);
        store.updateIsSetDefaultTableColumn();
        emit('select-fields-config', item.display_fields);
      });
  };
</script>
<template>
  <div class="field-select-config">
    <TPopup
      :visible="isDropdownShow"
      attach="body"
      placement="bottom-left"
      :popper-options="{ strategy: 'fixed' }"
      overlay-class-name="bklog-dropdown-popup"
      trigger="click"
      @visible-change="handleVisibleChange"
    >
      <template #default>
        <div class="dropdown-trigger-text">
          <span class="bklog-icon bklog-overview1"></span>
          <span> {{ $t('字段模板') }} </span>
        </div>
      </template>
      <template #content>
        <ul
          v-loading="{ loading: isLoading, size: 'small', indicator: renderDropdownListSkeleton }"
          class="bk-dropdown-list field-config-menu"
        >
          <li
            v-for="(item, index) in configList"
            :key="index"
          >
            <a
              href="javascript:;"
              @click="() => handleClickSelectConfig(item)"
            >
              {{ item.name }}
            </a>
          </li>
          <li class="field-config-menu-footer">
            <a
              href="javascript:;"
              @click="handleClickManagementConfig"
            >
              {{ $t('管理配置') }}
            </a>
          </li>
        </ul>
      </template>
    </TPopup>
  </div>
</template>
<style lang="scss">
@use './field-select-config.scss' as *;
</style>
