<script setup lang="ts">

import { getFieldDisplayName } from '@/shared/lib/field-display';
import { useApplicationStore } from '@/app/state/domains/application-store';
import type { ConsitionItem } from '@/app/state/store.type';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';

  import { computed, ref, watch } from 'vue';

  import { getOperatorKey } from '@/shared/lib/util';
  import useLocale from '@/shared/composables/use-locale';


  import useFieldEgges from '@/shared/composables/use-field-egges';
  import { storeRuntimeCacheService } from '@/app/state/services/runtime-cache.service.js';
  import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
  import RetrieveHelper, { RetrieveEvent } from '@/features/retrieval/retrieve-helper';
  import { useRoute } from "vue-router";
  import {
    getCommonFilterAddition,
    getCommonFilterFieldsList,
    setStorageCommonFilterAddition,
  } from '../../../../../app/state/helper';
  import { operatorMapping, translateKeys } from '../utils/const-values';
  import { FulltextOperator, FulltextOperatorKey, withoutValueConditionList } from '../utils/const.common.ts';
  import { Select as TSelect } from 'tdesign-vue-next';

  import bklogTagChoice from './bklog-tag-choice';
  import CommonFilterSetting from './common-filter-setting.vue';

  const { $t } = useLocale();
  const store = useApplicationStore();
  const route = useRoute();
  const filterFieldsList = computed(() => getCommonFilterFieldsList(store));
  // 常驻筛选用悬浮提示区分重名字段，标题只取最新的展示名。
  const currentNames = computed(() =>
    Object.fromEntries(store.rawFieldList.map(field => [field.field_name, getFieldDisplayName(field)])),
  );

  // 判定当前选中条件是否需要设置Value
  const isShowConditonValueSetting = (operator: string) => !withoutValueConditionList.includes(operator);
  const commonFilterAddition = ref<((Record<string, any>))[]>([]);

  const setCommonFilterAddition = () => {
    commonFilterAddition.value.length = 0;
    commonFilterAddition.value = [];
    // 合并策略优化
    commonFilterAddition.value = getCommonFilterAddition(store);
  };

  watch(
    () => [filterFieldsList.value, store.indexId], // 同时监听 indexId
    () => {
      setCommonFilterAddition();
    },
    { immediate: true, deep: true },
  );
  const activeIndex = ref(-1);

  const operatorDictionary = computed(() => {
    void store.operatorDictionaryVersion;
    const defVal = {
      [getOperatorKey(FulltextOperatorKey)]: { label: $t('包含'), operator: FulltextOperator },
    };
    return {
      ...defVal,
      ...storeRuntimeCacheService.getOperatorDictionary(store.indexId || 'default'),
    };
  });

  const fieldAggsItems = computed(() => {
    void store.fieldAggsItemsVersion;
    return storeRuntimeCacheService.getFieldAggsItems(store.indexId || 'default');
  });

  const textDir = computed(() => {
    const textEllipsisDir = store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR];
    return textEllipsisDir === 'start' ? 'rtl' : 'ltr';
  });

  /**
   * 获取操作符展示文本
   * @param {*} item
   */
  const getOperatorLabel = (item: { field: string; operator: string|number; }) => {
    if (item.field === '_ip-select_') {
      return '';
    }

    const key = item.field === '*' ? getOperatorKey(`*${item.operator}`) : getOperatorKey(item.operator);
    if (translateKeys.includes(operatorMapping[item.operator])) {
      return $t(operatorMapping[item.operator] ?? item.operator);
    }

    return operatorMapping[item.operator] ?? operatorDictionary.value[key]?.label ?? item.operator;
  };

  const { requestFieldEgges, isRequesting } = useFieldEgges();
  const handleToggle = (visable: unknown, item: { field_name: string|number; }, index: number) => {
    if (visable) {
      activeIndex.value = index;
      requestFieldEgges(item, null, resp => {
        if (typeof resp === 'boolean') {
          return;
        }
        commonFilterAddition.value[index].list = fieldAggsItems.value[item.field_name] ?? [];
      });
    }
  };

  const handleInputVlaueChange = (value: string|undefined, item: { field_name: string|number; }, index: number) => {
    activeIndex.value = index;
    requestFieldEgges(item, value, resp => {
      if (typeof resp === 'boolean') {
        return;
      }
      commonFilterAddition.value[index].list = fieldAggsItems.value[item.field_name] ?? [];
    });
  };

  const handleChange = async () => {
    commonFilterAddition.value.forEach(item => {
      if (!isShowConditonValueSetting(item.operator)) {
        item.value = [];
      }
    });

    setStorageCommonFilterAddition(store, commonFilterAddition.value);

    useRetrieveStore().updateCatchFilterAddition({ addition: commonFilterAddition.value as ConsitionItem[] });

    // 兼容旧版本 graphAnalysis
    if (route.query.tab !== 'graphAnalysis' && route.query.tab !== 'graph_analysis') {
      // 场景化检索模式下条件为空时跳过检索请求
      if (store.isSceneMode && store.isSceneFilterEmpty) return;

      // 检索条件有变更时先加载字段信息
      if (store.indexItem.isSceneFilterChanged) {
        const resp = await store.requestIndexSetFieldInfo();
        if (resp?.ignored) return;
        if (resp?.data?.fields?.length) {
          store.requestIndexSetQuery();
          RetrieveHelper.searchValueChange('filter', commonFilterAddition.value);
        } else {
          RetrieveHelper.fire(RetrieveEvent.SCENE_FIELD_EMPTY);
        }
      } else {
        store.requestIndexSetQuery();
        RetrieveHelper.searchValueChange('filter', commonFilterAddition.value);
      }
    } else {
      RetrieveHelper.searchValueChange('filter', commonFilterAddition.value);
    }
  };

  const handleValueChange = (value: ConsitionItem['value'], index: number) => {
    commonFilterAddition.value[index].value = value;
    return handleChange();
  };

  const focusIndex = ref(null);
  const handleRowFocus = (index: null, e: { target: Element|null; }) => {
    if (document.activeElement === e.target) {
      focusIndex.value = index;
    }
  };

  const isChoiceInputFocus = ref(false);

  const handleChoiceFocus = (index: null) => {
    isChoiceInputFocus.value = true;
    focusIndex.value = index;
  };

  const handleChoiceBlur = (index: null) => {
    if (focusIndex.value === index) {
      focusIndex.value = null;
      isChoiceInputFocus.value = null;
    }
  };

  const handleRowBlur = () => {
    if (isChoiceInputFocus.value) {
      return;
    }

    focusIndex.value = null;
  };

  const handleDeleAllOptions = () => {
    commonFilterAddition.value.forEach(item => {
      item.value = [];
    });

    handleChange();
  };
</script>

<template>
  <div class="filter-container-wrap">
    <div class="filter-setting-btn">
      <CommonFilterSetting />
    </div>
    <div
      v-if="commonFilterAddition.length"
      class="filter-container"
    >
      <div
        v-for="(item, index) in filterFieldsList"
        :key="item.field_name"
        :class="['filter-select-wrap', { 'is-focus': focusIndex === index }]"
      >
        <div
          v-log-tooltip="item.field_name"
          class="title"
          @blur.capture="handleRowBlur"
          @focus.capture="e => handleRowFocus(index, e)"
        >
          {{ getFieldDisplayName(item, currentNames) }}
        </div>
        <t-select
          v-model="commonFilterAddition[index].operator"
          class="operator-select"
          borderless
          auto-width
          :options="(item?.field_operator || []).map(child => ({ label: child.label, value: child.operator }))"
          :popup-props="{ overlayInnerClassName: 'bklog-filter-operator-popup' }"
          @change="handleChange"
          @blur="handleRowBlur"
          @focus="e => handleRowFocus(index, e)"
        >
          <template #valueDisplay>
            <span
              class="operator-label"
              :data-operator="commonFilterAddition[index].operator"
              >{{ getOperatorLabel(commonFilterAddition[index]) }}</span
            >
          </template>
        </t-select>
        <template v-if="isShowConditonValueSetting(commonFilterAddition[index].operator)">
          <bklogTagChoice
            :value="commonFilterAddition[index].value"
            :class="['value-select', { 'is-focus': focusIndex === index }]"
            :foucs-fixed="true"
            :list="commonFilterAddition[index].list"
            :loading="activeIndex === index && isRequesting"
            :placeholder="$t('请选择 或 输入')"
            :bdi-dir="textDir"
            border-color="var(--bk-border-strong)"
            max-width="460px"
            @focus="() => handleChoiceFocus(index)"
            @blur="() => handleChoiceBlur(index)"
            @change="handleValueChange($event, index)"
            @input="val => handleInputVlaueChange(val, item, index)"
            @toggle="visible => handleToggle(visible, item, index)"
            @custom-tag-enter="() => handleToggle(true, item, index)"
          />
        </template>
      </div>
      <span
        class="btn-del-action bklog-icon bklog-qingkong"
        @click="handleDeleAllOptions"
      />
    </div>
    <div
      v-else
      class="empty-tips"
    >
      （{{ $t('暂未设置常驻筛选，请点击左侧设置按钮') }}）
    </div>
  </div>
</template>
<style lang="scss" scoped>
  .filter-container-wrap {
    display: flex;
    align-items: center;
    padding: 0 10px 0px 10px;
    background: var(--bklog-surface);
    border-top: var(--bklog-border-width) solid var(--bk-border-weak);
    border-radius: 0 0 var(--bklog-standard-control-radius) var(--bklog-standard-control-radius);
    box-shadow: 0 2px 4px 0 #19192914;

    .filter-setting-btn {
      min-width: 83px;
      height: 40px;
      font-size: 12px;
      line-height: 40px;
      color: #3880f8;
      cursor: pointer;
    }

    .empty-tips {
      font-size: 12px;
      color: var(--bk-text-disabled);
    }
  }

  .filter-container {
    display: flex;
    flex-wrap: wrap;
    width: calc(100% - 80px);
    max-height: 114px;
    margin-top: 4px;
    overflow: auto;
    position: relative;
    padding-right: 30px;

    .btn-del-action {
      position: absolute;
      right: 5px;
      top: 8px;
      cursor: pointer;
    }
  }

  .filter-select-wrap {
    display: flex;
    flex: 0 0 auto;
    align-items: center;
    width: fit-content;
    max-width: 560px;
    margin-right: 4px;
    margin-bottom: 4px;
    box-sizing: content-box;

    .title {
      flex: 0 0 auto;
      max-width: 120px;
      padding: 0 8px;
      overflow: hidden;
      font-size: 12px;
      color: var(--bk-text-strong);
      white-space: nowrap;
      text-overflow: ellipsis;
      border-top-left-radius: var(--bklog-standard-control-radius);
      border-bottom-left-radius: var(--bklog-standard-control-radius);
      border-left: var(--bklog-border-width) solid var(--bk-border-strong);
      border-top: var(--bklog-border-width) solid var(--bk-border-strong);
      border-bottom: var(--bklog-border-width) solid var(--bk-border-strong);
      line-height: 32px;
      height: 32px;
      border-right: none;
    }

    .operator-select {
      flex: 0 0 auto;
      width: auto;
      height: 32px;
      border: none;
      border-top: var(--bklog-border-width) solid var(--bk-border-strong);
      border-bottom: var(--bklog-border-width) solid var(--bk-border-strong);
      border-left: none;
      border-right: none;
      border-radius: 0;
      line-height: 32px;

      :deep(.t-select-input),
      :deep(.t-input__wrap),
      :deep(.t-input) {
        width: auto;
        height: 32px;
        min-height: 32px;
        min-width: 0;
        padding: 0;
        background: transparent;
        border: none;
        border-radius: 0;
        box-shadow: none;
      }

      :deep(.t-input__inner) {
        height: 32px;
        min-width: 0;
      }

      :deep(.t-input__suffix),
      :deep(.t-input__prefix:empty) {
        display: none;
      }

      .operator-label {
        display: inline-block;
        width: 100%;
        // padding: 4px;
        padding-left: 2px;
        color: var(--bklog-brand-primary);
        white-space: nowrap;

        &[data-operator^='not contains'],
        &[data-operator^='does not exists'],
        &[data-operator^='is false'],
        &[data-operator^='!='] {
          color: var(--bk-color-danger-02);
        }

        &[data-operator^='exists'],
        &[data-operator^='does not exists'] {
          padding-right: 4px;
        }
      }

      &.bk-select.is-focus {
        box-shadow: none;
      }
    }

    .value-select {
      min-width: 120px;
      border-left: none;
      border-radius: 0;

      :deep(ul.bklog-tag-choice-input::after) {
        color: var(--bk-text-disabled);
      }

      &:not(.is-focus) {
        border-top-right-radius: var(--bklog-standard-control-radius);
        border-bottom-right-radius: var(--bklog-standard-control-radius);
        border-right: var(--bklog-border-width) solid var(--bk-border-strong);
        border-top: var(--bklog-border-width) solid var(--bk-border-strong);
        border-bottom: var(--bklog-border-width) solid var(--bk-border-strong);
      }

      &.is-focus {
        border-top-right-radius: var(--bklog-standard-control-radius);
        border-top: var(--bklog-border-width) solid var(--bklog-brand-primary);
        border-bottom: var(--bklog-border-width) solid var(--bklog-brand-primary);

        &.is-ellipsis {
          border-bottom-color: transparent;
        }
      }
    }

    .bk-select-angle {
      font-size: 22px;
      color: var(--bk-text-caption);
    }

    &.is-focus {
      border-color: var(--bklog-brand-primary);
      .title {
        border-left-color: var(--bklog-brand-primary);
        border-top-color: var(--bklog-brand-primary);
        border-bottom-color: var(--bklog-brand-primary);
      }

      .operator-select {
        border-top-color: var(--bklog-brand-primary);
        border-bottom-color: var(--bklog-brand-primary);
      }

      > div {
        &:last-child {
          &:not(.is-choice-active) {
            border-top-right-radius: var(--bklog-standard-control-radius);
            border-bottom-right-radius: var(--bklog-standard-control-radius);
            border-right: var(--bklog-border-width) solid var(--bklog-brand-primary);
            padding-right: 4px;
          }
        }
      }
    }

    > div {
      &:last-child {
        &:not(.value-select) {
          border-top-right-radius: var(--bklog-standard-control-radius);
          border-bottom-right-radius: var(--bklog-standard-control-radius);
          border-right: var(--bklog-border-width) solid var(--bk-border-strong);
          padding-right: 4px;
        }
      }
    }
  }
</style>
