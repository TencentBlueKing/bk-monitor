<template>
  <div class="create-form">
    <div class="form-title">
      <span>{{ $t('字段设置') }}</span>
      <span class="title-tips">
        <i class="bk-icon icon-exclamation-circle"></i>
        <span>{{ $t('未匹配到对应字段，请手动指定字段后提交') }}</span>
      </span>
    </div>
    <!-- 目标字段 -->
    <t-form-item :required-mark="false"
      :label="$t('目标字段')"
      :name="'target_fields'"
      :help="$t('用于标识日志文件来源及唯一性')"
    >
      <t-select
        clearable
        :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
        v-model:value="targetFields"
        style="width: 500px"
        multiple
        filterable
      >
        <t-option
          v-for="option in targetFieldSelectList"
          :value="option.id"
          :key="option.id"
          :label="String(option.name ?? option.id ?? '')"
        >
        </t-option>
      </t-select>
    </t-form-item>
    <!-- 排序字段 -->
    <t-form-item :required-mark="false"
      :label="$t('排序字段')"
      :name="'sort_fields'"
      :help="$t('用于控制日志排序的字段')"
    >
      <div class="collection-select sort-box">
        <vue-draggable
          v-model="sortFields"
          :item-key="(item: string) => item"
          animation="150"
          handle=".icon-grag-fill"
        >
          <template #item="{ element: item, index }">
            <t-tag variant="light" data-v2-display="tag"
              :class="'tag-items'"
              closable
              @close="({e}) => handleCloseSortFiled(item, index)"
            >
              <i class="bk-icon icon-grag-fill"></i>
              {{ item }}
            </t-tag>
          </template>
        </vue-draggable>
        <t-select
          :class="`add-sort-btn ${!sortFields.length && 'not-sort'}`"
          :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '240px' } }"
          :clearable="false"
          filterable
          style="width: 500px"
          @change="handleAddSortFields"
        >
          <template #valueDisplay>
            <t-button class="king-button">
              <template #icon><span :class="`bk-icon icon-${'plus'}`"></span></template>
            </t-button>
          </template>
          <t-option
            v-for="option in targetFieldSelectList"
            :value="option.id"
            :key="option.id"
            :disabled="getSortDisabledState(option.id)"
            :label="option.name"
          />
        </t-select>
      </div>
    </t-form-item>
  </div>
</template>
<script setup lang="ts">import { ServicesInstance } from '@/platform/services';

  import { computed, ref, watch } from 'vue';
  import VueDraggable from 'vuedraggable-vue3';
  

  const props = defineProps({
    value: {
      type: Object,
      default: () => ({}),
      required: true,
    },
  });

  const emit = defineEmits(['update:value']);

  const targetFields = computed({
    get: () => props.value.targetFields || [],
    set: value => emit('update:value', { ...props.value, targetFields: value }),
  });
  const sortFields = computed({
    get: () => props.value.sortFields || [],
    set: value => emit('update:value', { ...props.value, sortFields: value }),
  });

  // 获取字段设置数据列表
  const targetFieldSelectList = ref([]);

  const initTargetFieldSelectList = async () => {
    const res = await ServicesInstance.retrieve.getLogTableHead({
      params: {
        index_set_id: props?.value?.indexSetId,
      },
      query: {
        is_realtime: 'True',
      },
    });
    targetFieldSelectList.value = res?.data?.fields.map((item: { field_name: any; }) => {
      return {
        id: item.field_name,
        name: item.field_name,
      };
    });
  };

  watch(
    () => props.value,
    newVal => {
      if (newVal && newVal?.indexSetId) {
        initTargetFieldSelectList();
      }
    },
    {
      immediate: true,
      deep: true,
    },
  );

  const getSortDisabledState = (id: unknown) => {
    return sortFields.value.includes(id);
  };

  const handleAddSortFields = (val: unknown) => {
    sortFields.value = [...sortFields.value, val];
  };

  const handleCloseSortFiled = (item: unknown, index: unknown) => {
    sortFields.value = sortFields.value.filter((_: unknown, sortIndex: unknown) => sortIndex !== index);
  };
</script>
<style lang="scss" scoped>
  .sort-box {
    display: inline-flex;
    align-items: center;

    .add-sort-btn {
      display: inline-block;
      margin-left: 6px;
      border: none;
      box-shadow: none;
    }

    .not-sort {
      margin-left: 0;
    }
  }

  .title-tips {
    margin-left: 16px;
    font-size: 12px;
    font-weight: normal;

    .icon-exclamation-circle {
      font-size: 16px;
      color: #ea3636;
    }
  }

  .collection-select {
    .tag-items {
      height: 32px;
      line-height: 32px;

      .icon-grag-fill {
        display: inline-block;
        cursor: move;
        transform: translateY(-1px);
      }
    }
  }
</style>
