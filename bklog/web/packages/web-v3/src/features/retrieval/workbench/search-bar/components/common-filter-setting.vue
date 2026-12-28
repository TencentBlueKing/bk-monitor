<template>
  <t-popup
    class="common-filter-popper"
    :visible="popoverVisible"
    placement="bottom-left"
    trigger="click"
    overlay-inner-class-name="bklog-filter-setting-overlay"
    :overlay-inner-style="{ padding: '0' }"
    @visible-change="handleVisibleChange"
  >
    <slot name="trigger">
      <div class="operation-icon">
        <span :class="['bklog-icon bklog-shezhi setting-icon']"></span>
        {{ $t('设置筛选') }}
      </div>
    </slot>
    <template #content>
      <div class="bklog-filter-setting-panel">
      <div
        class="bklog-common-field-filter fields-container"
        :class="{ 'is-start-text-ellipsis': isStartTextEllipsis }"
      >
        <div class="fields-list-container">
          <div class="total-fields-list">
            <div class="title">
              <span>{{ $t('待选列表') + '(' + toSelectLength + ')' }}</span>
              <span
                class="text-action add-all"
                @click="addAllField"
                >{{ $t('全部添加') }}</span
              >
            </div>
            <div class="common-filter-search">
              <t-input
                ref="commonFilterSearchInputRef"
                v-model="searchKeyword"
                clearable
                borderless
                :placeholder="$t('请输入关键字')"
              >
                <template #prefix-icon>
                  <span class="bk-icon icon-search left-icon"></span>
                </template>
              </t-input>
            </div>
            <ul
                v-if="shadowTotal.length"
                class="select-list"
              >
                <li
                  v-for="item in shadowTotal"
                  :key="item.field_name"
                  style="cursor: pointer"
                  class="select-item"
                  @click="addField(item)"
                >
                  <span
                    :style="{
                      backgroundColor: item.is_full_text ? false : getFieldIconColor(item.field_type),
                      color: item.is_full_text ? false : getFieldIconTextColor(item.field_type),
                    }"
                    :class="[item.is_full_text ? 'full-text' : getFieldIcon(item.field_type), 'field-type-icon']"
                  >
                  </span>
                  <div
                    v-log-overflow-tips="{ content: getFieldLabel(item, currentNames) }"
                    class="display-container rtl-text"
                    :dir="textDir"
                  >
                    <bdi class="field-alias">{{ item.first_name }}</bdi>
                    <bdi
                      v-if="item.first_name !== item.last_name"
                      class="field-name"
                      >({{ item.last_name }})</bdi
                    >
                  </div>
                  <span class="icon bklog-icon bklog-filled-right-arrow"></span>
                </li>
              </ul>
              <log-illustrated-exception
                v-else
                style="justify-content: center; height: 260px"
                scene="part"
                type="500"
              >
                搜索为空
              </log-illustrated-exception>
          </div>
          <div class="sort-icon">
            <span class="icon bklog-icon bklog-double-arrow"></span>
          </div>
          <div class="visible-fields-list">
            <div class="title">
              <span>{{ $t('常驻筛选') + '(' + shadowVisible.length + ')' }}</span>
              <!-- <span
                class="icon bklog-icon bklog-info-fill"
                v-log-tooltip="$t('支持拖拽更改顺序，从上向下对应列表列从左到右顺序')"
              ></span> -->
              <span
                class="clear-all text-action"
                @click="deleteAllField"
                >{{ $t('清空') }}</span
              >
            </div>
            <vue-draggable
              v-model="shadowVisible"
              class="select-list permanent-list"
              item-key="field_name"
              tag="ul"
              handle=".bklog-ketuodong"
              ghost-class="sortable-ghost-class"
              :animation="150"
            >
              <template #item="{ element: item, index }">
                <li class="select-item">
                  <span class="icon bklog-icon bklog-ketuodong"></span>
                  <span
                    :style="{
                      backgroundColor: item.is_full_text ? false : getFieldIconColor(item.field_type),
                      color: item.is_full_text ? false : getFieldIconTextColor(item.field_type),
                    }"
                    :class="[item.is_full_text ? 'full-text' : getFieldIcon(item.field_type), 'field-type-icon']"
                  >
                  </span>
                  <div
                    v-log-overflow-tips="{ content: getFieldLabel(item, currentNames) }"
                    class="display-container rtl-text"
                  >
                    <span class="field-alias">{{ getFieldDisplayName(item, currentNames) }}</span>
                    <span v-if="getFieldDisplayName(item, currentNames) !== item.field_name" class="field-name">
                      ({{ item.field_name }})
                    </span>
                  </div>
                  <span
                    class="bk-icon icon-close-circle-shape delete"
                    @click="deleteField(item, index)"
                  ></span>
                </li>
              </template>
            </vue-draggable>
          </div>
        </div>
      </div>
      <div class="bklog-common-field-filter fields-button-container">
        <t-button
          class="mr10"
          :loading="isLoading"
          :theme="'primary'"
          type="submit"
          @click="confirmModifyFields"
        >
          {{ $t('确定') }}
        </t-button>
        <t-button
          :theme="'default'"
          type="submit"
          @click="cancelModifyFields"
        >
          {{ $t('取消') }}
        </t-button>
      </div>
      </div>
    </template>
  </t-popup>
</template>
<script setup>

import { getFieldDisplayName, getFieldLabel, matchesField } from '@/shared/lib/field-display';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';

import { useGlobalsStore } from '@/app/state/domains/globals-store';

  import { ref, computed, nextTick } from 'vue';

  import { getRegExp } from '@/shared/lib/util';
  import useLocale from '@/shared/composables/use-locale';

  import { Input as TInput, Popup as TPopup } from 'tdesign-vue-next';
  import VueDraggable from 'vuedraggable-vue3';
  import { preserveVue3ComponentModel } from '@/platform/compat/vue3-component-model';

  import { excludesFields } from '../utils/const.common.ts';
  import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
  preserveVue3ComponentModel(VueDraggable);

  // 获取 store
  const store = useApplicationStore();
  const { $t } = useLocale();
  const searchKeyword = ref('');
  const popoverVisible = ref(false);
  const isStartTextEllipsis = computed(() => store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR] === 'start');

  // 定义响应式数据
  const isLoading = ref(false);
  const fieldList = computed(() => {
    return store.filteredFieldList;
  });

  // 设置面板单独渲染字段名，使用最新的未拼接别名。
  const currentNames = computed(() =>
    Object.fromEntries(store.rawFieldList.map(field => [field.field_name, getFieldDisplayName(field)])),
  );

  const filterFieldsList = computed(() => {
    if (Array.isArray(useRetrieveStore().$state.catchFieldCustomConfig?.filterSetting)) {
      return useRetrieveStore().$state.catchFieldCustomConfig?.filterSetting ?? [];
    }

    return [];
  });

  const textDir = computed(() => {
    const textEllipsisDir = store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR];
    return textEllipsisDir === 'start' ? 'rtl' : 'ltr';
  });

  const shadowTotal = computed(() => {
    const reg = getRegExp(searchKeyword.value);
    const filterFn = field =>
      !shadowVisible.value.some(shadowField => shadowField.field_name === field.field_name) &&
      field.field_type !== '__virtual__' &&
      !excludesFields.includes(field.field_name) &&
      matchesField(field, reg);

    const mapFn = item =>
      Object.assign({}, item, {
        first_name: getFieldDisplayName(item),
        last_name: item.field_name,
      });

    return fieldList.value.filter(filterFn).map(mapFn);
  });

  const shadowVisible = ref([]);

  // 计算属性
  const toSelectLength = computed(() => {
    return shadowTotal.value.length;
  });

  const fieldTypeMap = computed(() => useGlobalsStore().$state.fieldTypeMap);
  const getFieldIcon = fieldType => {
    return fieldTypeMap.value?.[fieldType] ? fieldTypeMap.value?.[fieldType]?.icon : 'bklog-icon bklog-unkown';
  };

  const getFieldIconColor = type => {
    return fieldTypeMap.value?.[type] ? fieldTypeMap.value?.[type]?.color : 'var(--bklog-surface-component-hover)';
  };

  const getFieldIconTextColor = type => {
    return fieldTypeMap.value?.[type]?.textColor;
  };

  // 新建提交逻辑
  const handleCreateRequest = async () => {
    const param = {
      filterSetting: shadowVisible.value,
      filterAddition: [],
    };
    isLoading.value = true;

    store.userFieldConfigChange(param).finally(() => {
      isLoading.value = false;
    });
  };

  const hidePopover = () => {
    popoverVisible.value = false;
  };

  const confirmModifyFields = async () => {
    handleCreateRequest();
    hidePopover();
  };

  const cancelModifyFields = () => {
    hidePopover();
  };

  const addField = fieldInfo => {
    shadowVisible.value.push(fieldInfo);
  };

  const deleteField = (fieldName, index) => {
    shadowVisible.value.splice(index, 1);
  };

  const addAllField = () => {
    shadowTotal.value.forEach(fieldInfo => {
      if (!shadowVisible.value.includes(fieldInfo)) {
        shadowVisible.value.push(fieldInfo);
      }
    });
  };

  const deleteAllField = () => {
    shadowVisible.value = [];
  };

  const setDefaultFilterList = () => {
    shadowVisible.value = [];
    shadowVisible.value.push(...filterFieldsList.value);
  };

  const commonFilterSearchInputRef = ref(null);
  const handlePopoverShow = () => {
    setDefaultFilterList();
    nextTick(() => {
      commonFilterSearchInputRef.value?.focus();
    });
  };
  const handleVisibleChange = visible => {
    popoverVisible.value = visible;
    if (visible) {
      handlePopoverShow();
    }
  };
</script>

<style lang="scss">
  @use '../../../../../shared/styles/mixins/scroller' as *;

  .t-popup__content.bklog-filter-setting-overlay {
    box-sizing: border-box;
    width: 682px;
    overflow: hidden;
    color: var(--bk-text-body);
    background: var(--bklog-surface);
    border: var(--bklog-border-width) solid var(--bk-border-strong);
    border-radius: var(--bklog-standard-control-radius);
    box-shadow: var(--bklog-shadow-popup);
  }

  .bklog-filter-setting-panel {
    width: 100%;
    background: var(--bklog-surface);

  .bklog-common-field-filter {
    .fields-list-container {
      display: flex;
      width: 100%;
      min-width: 0;
      padding: 0;

      .total-fields-list,
      .visible-fields-list {
        flex: 1 1 0;
        min-width: 0;
        width: auto;
        height: 344px;
        border: 0;

        .text-action {
          font-size: 12px;
          color: var(--bklog-brand-primary);
          cursor: pointer;
        }

        .title {
          position: relative;
          display: flex;
          align-items: center;
          height: 44px;
          padding: 0 16px;
          font-weight: 500;
          line-height: 40px;
          color: var(--bk-text-strong);
          background: var(--bk-bg-weak);
          border: 0;
          border-bottom: var(--bklog-border-width) solid var(--bk-border-weak);

          .bklog-info-fill {
            margin-left: 8px;
            font-size: 14px;
            color: var(--bk-text-caption);
            outline: none;
          }

          .add-all,
          .clear-all {
            position: absolute;
            top: 0;
            right: 16px;
            font-weight: normal;
          }
        }

        .common-filter-search {
          height: 32px;
          padding: 0 8px;
          margin-top: 5px;
          overflow: hidden;
          box-sizing: border-box;

          .t-input__wrap,
          .t-input {
            height: 32px;
            background: transparent;
            border: 0;
            border-bottom: 1px solid var(--bk-border-weak);
            border-radius: 0;
            box-shadow: none;
          }

          .left-icon {
            color: var(--bk-text-caption);
          }
        }

        .select-list {
          height: 255px;
          padding: 8px 0;
          overflow: auto;

          @include scroller;

          .select-item {
            display: flex;
            align-items: center;
            width: 100%;
            height: 32px;
            padding: 0 16px;
            line-height: 32px;
            cursor: pointer;

            .bklog-ketuodong {
              margin-right: 4px;
              width: 18px;
              font-size: 14px;
              color: var(--bk-text-body);
              text-align: left;
              cursor: move;
            }

            &.sortable-ghost-class {
              background: var(--bklog-brand-tint);
              transition: background 0.2s linear;
            }

            &:hover {
              background: var(--bklog-brand-tint);
            }

            .field-type-icon {
              display: inline-flex;
              align-items: center;
              justify-content: center;
              width: 16px;
              height: 16px;
              background: var(--bk-border-strong);
              border-radius: var(--bklog-radius-control);

              &.full-text {
                position: relative;

                &::after {
                  position: absolute;
                  top: 1px;
                  left: 5px;
                  width: 4px;
                  height: 4px;
                  content: '*';
                }
              }

              &.bklog-ext {
                font-size: 8px;
              }
            }

            .display-container {
              overflow: hidden;
              text-overflow: ellipsis;
              white-space: nowrap;

              .field-alias {
                display: inline;
                padding: 0 4px;
                font-size: 12px;
                line-height: 20px;
                color: var(--bk-text-body);
                letter-spacing: 0;
              }

              .field-name {
                font-size: 12px;
                font-weight: 400;
                line-height: 20px;
                color: var(--bk-text-caption);
                letter-spacing: 0;
              }
            }
          }
        }
      }

      .total-fields-list {
        border: 0;
      }

      .visible-fields-list {
        border: 0;

        .permanent-list {
          /* stylelint-disable-next-line declaration-no-important */
          height: 290px !important;
        }
      }

      /* stylelint-disable-next-line no-descending-specificity */
      .total-fields-list .select-list .select-item {
        position: relative;

        .display-container {
          width: calc(100% - 16px);
        }

        .bklog-filled-right-arrow {
          position: absolute;
          top: 8px;
          right: 4px;
          z-index: var(--bklog-z-page);
          width: 24px;
          font-size: 16px;
          color: var(--bklog-brand-primary);
          text-align: right;
          cursor: pointer;
          opacity: 0;
          transition: opacity 0.2s linear;
          transform: scale(0.5);
          transform-origin: right center;
        }

        &:hover .bklog-filled-right-arrow {
          opacity: 1;
          transition: opacity 0.2s linear;
        }
      }

      /* stylelint-disable-next-line no-descending-specificity */
      .visible-fields-list .select-list .select-item {
        position: relative;

        .display-container {
          width: calc(100% - 38px);
        }

        .delete {
          position: absolute;
          top: 8px;
          right: 12px;
          display: none;
          font-size: 16px;
          color: var(--bk-text-disabled);
          text-align: right;
          cursor: pointer;
        }

        &:hover .delete {
          display: block;
        }

        .delete:hover {
          color: var(--bk-text-caption);
        }
      }

      .sort-icon {
        display: flex;
        flex-shrink: 0;
        align-items: center;
        justify-content: center;
        width: 1px;
        background-color: var(--bk-border-weak);

        .bklog-double-arrow {
          position: absolute;

          display: flex;
          align-items: center;
          justify-content: center;

          width: 33px;
          height: 33px;
          font-size: 12px;
          color: var(--bk-text-caption);

          pointer-events: none;
          background: var(--bk-bg-weak);
          border-radius: 50%;
        }
      }
    }

    &.fields-button-container {
      display: flex;
      align-items: center;
      justify-content: flex-end;
      width: 100%;
      height: 51px;
      padding: 0 24px;
      background-color: var(--bk-bg-weak);
      border: 0;
      border-top: var(--bklog-border-width) solid var(--bk-border-weak);
      border-radius: 0;
    }
  }
  }

  .common-filter-popper {
    .setting-icon {
      font-size: 16px;
    }
  }
</style>
