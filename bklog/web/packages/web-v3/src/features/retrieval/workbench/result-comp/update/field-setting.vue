<template>
  <div>
    <div class="bklog-common-field-filter fields-container">
      <div class="fields-list-container">
        <div class="total-fields-list">
          <div class="title">
            <span>{{ $t('待选字段') + '(' + toSelectLength + ')' }}</span>
            <span class="text-action add-all" @click="addAllField">{{ $t('全部添加') }}</span>
          </div>
          <div class="common-filter-search">
            <TInput v-model="searchKeyword" :clearable="true" :placeholder="$t('请输入关键字')"
              ><template #prefix-icon><span class="bklog-icon bklog-search" /></template
            ></TInput>
          </div>
          <ul class="select-list">
            <li
              v-for="(item, index) in shadowTotal"
              :key="`${item.field_name}-${index}`"
              style="cursor: pointer"
              class="select-item bklog-v3-popover-tag"
              @click="addField(item)"
            >
              <span
                :style="{
                  backgroundColor: item.is_full_text ? undefined : getFieldIconColor(item.field_type),
                  color: item.is_full_text ? undefined : getFieldIconTextColor(item.field_type),
                }"
                :class="[item.is_full_text ? 'full-text' : getFieldIcon(item.field_type), 'field-type-icon']"
              >
              </span>
              <TTooltip :content="`${item.query_alias || item.field_name}(${item.field_name})`"
                ><div class="display-container rtl-text" :dir="textDir">
                  <bdi>
                    <span class="field-alias">{{ item.first_name }}</span>
                    <span v-if="item.first_name !== item.last_name" class="field-name"> ({{ item.last_name }}) </span>
                  </bdi>
                </div></TTooltip
              >
              <span class="icon bklog-icon bklog-filled-right-arrow"></span>
            </li>
            <log-illustrated-exception
              v-if="emptyType"
              scene="part"
              :type="emptyType === 'search-empty' ? 'search-empty' : 'empty'"
            />
          </ul>
        </div>
        <div class="sort-icon">
          <span class="icon bklog-icon bklog-double-arrow"></span>
        </div>
        <div class="visible-fields-list">
          <div class="title">
            <span>{{ $t('已选字段') + '(' + shadowVisible.length + ')' }}</span>
            <!-- <span
                class="icon bklog-icon bklog-info-fill"
                v-log-tooltip="$t('支持拖拽更改顺序，从上向下对应列表列从左到右顺序')"
              ></span> -->
            <span class="clear-all text-action" @click="deleteAllField">{{ $t('清空') }}</span>
          </div>
          <vue-draggable
            v-bind="dragOptions"
            v-model="shadowVisible"
            item-key="field_name"
            style="height: 295px"
            class="select-list"
          >
            <template #item="{ element: item, index }">
              <li class="select-item" @click="(e) => deleteField(e, item, index)">
                <span class="icon bklog-icon bklog-ketuodong" data-del-disabled></span>
                <span
                  :style="{
                    backgroundColor: item.is_full_text ? undefined : getFieldIconColor(item.field_type),
                    color: item.is_full_text ? undefined : getFieldIconTextColor(item.field_type),
                  }"
                  :class="[item.is_full_text ? 'full-text' : getFieldIcon(item.field_type), 'field-type-icon']"
                >
                </span>
                <TTooltip :content="`${item.query_alias || item.field_name}(${item.field_name})`"
                  ><div class="display-container rtl-text" :dir="textDir">
                    <bdi>
                      <span class="field-alias">{{ item.first_name }}</span>
                      <span v-if="item.first_name !== item.last_name" class="field-name"> ({{ item.last_name }}) </span>
                    </bdi>
                  </div></TTooltip
                >
                <span class="bk-icon icon-close-circle-shape delete"></span>
              </li>
            </template>
          </vue-draggable>
        </div>
      </div>
    </div>
  </div>
</template>
<script setup lang="ts">

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';

import { ref, computed, watch, type PropType } from 'vue';

import { getRegExp } from '@/shared/lib/util';
import useLocale from '@/shared/composables/use-locale';

import type { FieldDefinition, FieldView, FieldTypeStyle } from './field-settings.types';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import VueDraggable from 'vuedraggable-vue3';
import { preserveVue3ComponentModel } from '@/platform/compat/vue3-component-model';
import { Input as TInput, Tooltip as TTooltip } from 'tdesign-vue-next';
preserveVue3ComponentModel(VueDraggable);

// 获取 store
const store = useApplicationStore();
const { $t } = useLocale();
const searchKeyword = ref('');

const props = defineProps({
  initData: {
    type: Array as PropType<string[]>,
    default: () => [],
  },
});
// 定义响应式数据
const fieldList = computed<FieldDefinition[]>(() => store.filteredFieldList as FieldDefinition[]);

/** 将 fieldList 数组转换成 kv 结构(k-field_name,v-fieldItem) ,控制字段渲染顺序使用 */
const fieldListMap = computed(() => {
  return fieldList.value.reduce<Record<string, FieldDefinition>>((prev, curr) => {
    prev[curr.field_name] = curr;
    return prev;
  }, {});
});

const shadowTotal = computed(() => {
  const reg = getRegExp(searchKeyword.value);
  const filterFn = (field: FieldDefinition) =>
    !shadowVisible.value.some((shadowField) => shadowField.field_name === field.field_name) &&
    field.field_type !== '__virtual__' &&
    (reg.test(field.field_name) || reg.test(field.query_alias ?? ''));
  const mapFn = (item: FieldDefinition) =>
    Object.assign({}, item, {
      first_name: item.query_alias || item.field_name,
      last_name: item.field_name,
    });

  return fieldList.value.filter(filterFn).map(mapFn);
});

const emptyType = computed(() => {
  if (shadowTotal?.value?.length) {
    return '';
  }
  if (searchKeyword.value === '') {
    return 'empty';
  }
  return 'search-empty';
});

const shadowVisible = ref<FieldView[]>([]);

const dragOptions = ref({
  animation: 150,
  tag: 'ul',
  handle: '.bklog-ketuodong',
  'ghost-class': 'sortable-ghost-class',
});

// 计算属性
const toSelectLength = computed(() => {
  return shadowTotal.value.length;
});

const textDir = computed(() => {
  const textEllipsisDir = store.storage[BK_LOG_STORAGE.TEXT_ELLIPSIS_DIR];
  return textEllipsisDir === 'start' ? 'rtl' : 'ltr';
});

const fieldTypeMap = computed(() => useGlobalsStore().$state.fieldTypeMap as Record<string, FieldTypeStyle>);
const getFieldIcon = (fieldType: string) => {
  return fieldTypeMap.value?.[fieldType] ? fieldTypeMap.value?.[fieldType]?.icon : 'bklog-icon bklog-unkown';
};

const getFieldIconColor = (type: string) => {
  return fieldTypeMap.value?.[type] ? fieldTypeMap.value?.[type]?.color : 'var(--bklog-surface-component-hover)';
};

const getFieldIconTextColor = (type: string) => {
  return fieldTypeMap.value?.[type]?.textColor;
};

const addField = (fieldInfo: FieldView) => {
  shadowVisible.value.push(fieldInfo);
};

const deleteField = (e: MouseEvent, fieldName: FieldView, index: number) => {
  if (e.target instanceof Element && e.target.hasAttribute('data-del-disabled')) {
    return;
  }

  shadowVisible.value.splice(index, 1);
};

const addAllField = () => {
  shadowTotal.value.forEach((fieldInfo) => {
    if (!shadowVisible.value.includes(fieldInfo)) {
      shadowVisible.value.push(fieldInfo);
    }
  });
};

const deleteAllField = () => {
  shadowVisible.value = [];
};
watch(
  () => props.initData,
  (val) => {
    if (val.length) {
      const mapFn = (item: FieldDefinition) =>
        Object.assign({}, item, {
          first_name: item.query_alias || item.field_name,
          last_name: item.field_name,
        });
      shadowVisible.value = val
        .map((fieldName) => fieldListMap.value[fieldName])
        .filter((item): item is FieldDefinition => Boolean(item))
        .map(mapFn);
    } else {
      shadowVisible.value = [];
    }
  },
  { immediate: true, deep: true },
);
defineExpose({ shadowVisible });
</script>

<style lang="scss">
@use '../../../../../shared/styles/mixins/scroller' as *;

.bklog-common-field-filter {
  .fields-list-container {
    display: flex;
    padding: 0;

    .total-fields-list,
    .visible-fields-list,
    .sort-fields-list {
      width: 320px;
      height: 344px;
      border: none;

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
        padding: 0px 8px 0px 16px;
        font-weight: 500;
        line-height: 40px;
        color: var(--bk-text-strong);
        background: var(--bklog-surface-disabled);
        border-top: 1px solid var(--bk-border-strong);
        border-bottom: 1px solid var(--bk-border-strong);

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

        .t-input__wrap {
          .left-icon {
            color: var(--bklog-text-placeholder, var(--bk-text-caption));
          }
        }
      }

      .select-list {
        height: 255px;
        padding: 8px;
        overflow: auto;

        @include scroller;

        .select-item {
          display: flex;
          align-items: center;
          width: 100%;
          height: 32px;
          padding: 0 8px;
          font-family: Roboto-Regular;
          line-height: 32px;
          cursor: pointer;

          .bklog-ketuodong {
            margin-right: 4px;
            width: 18px;
            font-size: 18px;
            color: hsl(223, 7%, 62%);
            text-align: left;
            cursor: move;
          }

          &.sortable-ghost-class {
            background: var(--bk-color-brand-06);
            transition: background 0.2s linear;
          }

          &:hover {
            background: hsl(220, 100%, 97%);
          }

          .field-type-icon {
            display: inline-flex;
            align-items: center;
            justify-content: center;
            width: 16px;
            height: 16px;
            font-size: 14px;
            background: var(--bk-border-strong);
            border-radius: var(--bklog-standard-control-radius);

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
              color: var(--bk-text-strong);
              letter-spacing: 0;
            }

            .field-name {
              font-size: 12px;
              font-weight: 400;
              line-height: 20px;
              color: #757880;
              letter-spacing: 0;
            }
          }
        }

        .bk-exception {
          justify-content: center;
          height: 100%;
        }
      }
    }

    .total-fields-list {
      border-right: none;
      border-left: 1px solid var(--bk-border-strong);
    }

    .visible-fields-list {
      width: 264px;
      border-right: 1px solid var(--bk-border-strong);
      border-left: none;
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
        right: 8px;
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

    .sort-fields-list {
      flex-shrink: 0;

      .sort-list-header {
        display: flex;
        align-items: center;
        height: 31px;
        font-size: 12px;
        line-height: 30px;
        background: rgba(250, 251, 253, 1);
        border-bottom: 1px solid rgba(221, 228, 235, 1);
      }

      /* stylelint-disable-next-line no-descending-specificity */
      .select-list .select-item {
        .field-name {
          // 16 42 50 38
          width: calc(100% - 146px);
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .status {
          font-weight: 500;

          &.icon-arrows-down-line {
            color: var(--bk-color-danger-02);
          }

          &.icon-arrows-up-line {
            color: #2dcb56;
          }
        }

        .option {
          width: 50px;
          margin: 0 8px;
          color: var(--bklog-brand-primary);
        }

        .delete {
          font-size: 16px;
          color: var(--bk-text-disabled);
          text-align: right;
          cursor: pointer;
        }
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
        background-color: #f1f4ff;
      }
    }

    .sort-icon {
      display: flex;
      flex-shrink: 0;
      align-items: center;
      justify-content: center;
      width: 1px;
      background-color: var(--bk-border-strong);

      .bklog-double-arrow {
        position: absolute;

        display: flex;
        align-items: center;
        justify-content: center;

        width: 33px;
        height: 33px;
        font-size: 12px;
        color: var(--bk-text-disabled);

        pointer-events: none;
        background: var(--bklog-surface-disabled);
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
    background-color: var(--bklog-surface-disabled);
    border-top: 1px solid var(--bk-border-strong);
    border-radius: 0 0 2px 2px;
  }
}
</style>
