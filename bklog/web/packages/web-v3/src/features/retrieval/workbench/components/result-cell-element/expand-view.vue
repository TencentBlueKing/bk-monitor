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

<template>
  <div class="expand-view-wrapper">
    <div class="view-tab">
      <div class="tab-left">
        <span
          :class="{ activeKv: activeExpandView === 'kv' }"
          @click="activeExpandView = 'kv'"
        >
          KV
        </span>
        <span
          :class="{ activeJson: activeExpandView === 'json' }"
          @click="activeExpandView = 'json'"
        >
          JSON
        </span>
      </div>
      <div class="tab-right">
        <TInput
          ref="fieldSearchInput"
          v-show="activeExpandView === 'kv'"
          v-model:value="searchKeyword"
          class="search-input"
          clearable
          :placeholder="$t('搜索字段')"
          @enter="handleSearch"
          @clear="handleClearSearch"
          @click="handleInputClick"
          @change="handleInputChange"
        >
          <template #suffix>
            <button
              type="button"
              class="field-search-submit"
              :aria-label="$t('搜索字段')"
              @click.stop="handleSearch"
            >
              <SearchIcon />
            </button>
          </template>
        </TInput>
        <span
          v-log-tooltip="{ content: $t('复制') }"
          class="bklog-icon bklog-data-copy"
          @click="handleCopy"
        ></span>
      </div>
    </div>
    <div
      v-if="activeExpandView === 'kv' && rawRowData"
      class="view-content kv-view-content"
    >
      <kv-list
        :data="rawRowData"
        :field-list="totalFields"
        :kv-show-fields-list="kvShowFieldsList"
        :list-data="rawRowData"
        :total-fields="totalFields"
        :visible-fields="visibleFields"
        :search-keyword="activeSearchKeyword"
        :render-meta="renderMeta"
        :row-key="rowKey"
        @value-click="
          (type, content, isLink, field, depth) => $emit('value-click', type, content, isLink, field, depth)
        "
      />
    </div>
    <div
      v-if="activeExpandView === 'json'"
      style="padding: 2px 12px 10px 39px"
      class="view-content json-view-content"
    >
      <JsonFormatWrapper
        :data="jsonShowData"
        :deep="5"
      />
    </div>
  </div>
</template>

<script>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { Input as TInput, MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { SearchIcon } from 'tdesign-icons-vue-next';

  import { TABLE_LOG_FIELDS_SORT_REGULAR, copyMessage } from '@/shared/lib/util';
  import { getFieldNameByField } from '@/shared/composables/use-field-name';
  import { useTableRowDeepView } from '@/shared/composables/use-table-row-deep-view';
  import { retrieveRowCacheService } from '@/platform/persistence/index';
  import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
  import { perfMeasure } from '@/shared/utils/performance-monitor';

  import KvList from '../../result-comp/kv-list.vue';

  export default {
    setup() { return useTableRowDeepView(); },
    components: {
      TInput,
      SearchIcon,
      KvList,
    },
    inheritAttrs: false,
    props: {
      data: {
        type: Object,
        default: () => {},
      },
      listData: {
        type: Object,
        default: () => {},
      },
      kvShowFieldsList: {
        type: Array,
        require: true,
      },
      rowIndex: {
        type: Number,
      },
      rowKey: {
        type: String,
        default: '',
      },
      renderMeta: {
        type: Object,
        default: null,
      },
    },
    data() {
      return {
        activeExpandView: 'kv',
        searchKeyword: '',
        activeSearchKeyword: '',
        rawRowData: null, // 非响应式数据副本
        jsonShowDataCache: null, // JSON 数据缓存
        jsonShowDataCacheFormatDate: undefined, // 与缓存绑定的时间格式化开关状态
        jsonShowDataCacheShowFieldAlias: undefined, // 与缓存绑定的别名显示开关状态
      };
    },
    computed: {
      visibleFields() {
        return useApplicationStore().resolvedVisibleFields ?? [];
      },
      totalFields() {
        return useApplicationStore().filteredFieldList;
      },
      showFieldAlias() {
        return useApplicationStore().storage[BK_LOG_STORAGE.SHOW_FIELD_ALIAS];
      },
      displayFieldAliasMap() {
        return this.showFieldAlias ? useApplicationStore().displayFieldAliasMap : null;
      },
      // 性能优化：使用 Set 缓存 kvShowFieldsList，提升查找性能
      kvShowFieldsSet() {
        return new Set(this.kvShowFieldsList);
      },
      /** 存在子字段的父路径集合，与 kv-list 保持一致 */
      fieldsWithChildrenSet() {
        const set = new Set();
        const fields = this.totalFields || [];
        for (let i = 0; i < fields.length; i++) {
          const name = fields[i]?.field_name;
          if (!name || name.indexOf('.') === -1) continue;
          let idx = -1;
          while ((idx = name.indexOf('.', idx + 1)) !== -1) {
            set.add(name.slice(0, idx));
          }
        }
        return set;
      },
      kvListData() {
        // 性能监控：记录过滤和排序耗时
        return perfMeasure(
          'expand-view:kvListData',
          () => {
            const kvShowFieldsSet = this.kvShowFieldsSet;
            const totalFields = this.totalFields;

            // 性能优化：使用 for 循环替代 filter，减少函数调用开销
            const filteredFields = [];
            for (let i = 0; i < totalFields.length; i++) {
              if (kvShowFieldsSet.has(totalFields[i].field_name)) {
                filteredFields.push(totalFields[i]);
              }
            }

            // 性能优化：缓存字段名称，避免重复调用 getFieldNameByField
            const fieldNameCache = new Map();
            const getCachedFieldName = field => {
              if (!fieldNameCache.has(field)) {
                fieldNameCache.set(field, getFieldNameByField(field, useApplicationStore()));
              }
              return fieldNameCache.get(field);
            };

            // 性能优化：预计算排序键，避免在排序时重复计算
            const sortKeys = filteredFields.map(field => ({
              field,
              sortKey: getCachedFieldName(field).replace(TABLE_LOG_FIELDS_SORT_REGULAR, 'z'),
            }));

            sortKeys.sort((a, b) => a.sortKey.localeCompare(b.sortKey));

            return sortKeys.map(item => item.field);
          },
          {
            fieldCount: this.totalFields.length,
            kvShowFieldsCount: this.kvShowFieldsList.length,
          },
        );
      },
      jsonList() {
        if (this.rowIndex === undefined) {
          return this.listData ?? this.data;
        }

        return this.listData ?? this.data;
      },
      jsonShowData() {
        const isFormatDate = this.isFormatDate;
        const showFieldAlias = this.showFieldAlias;
        // 时间格式化 / 别名开关变化时，必须让缓存失效
        if (
          this.jsonShowDataCacheFormatDate !== isFormatDate ||
          this.jsonShowDataCacheShowFieldAlias !== showFieldAlias
        ) {
          this.jsonShowDataCache = null;
          this.jsonShowDataCacheFormatDate = isFormatDate;
          this.jsonShowDataCacheShowFieldAlias = showFieldAlias;
        }

        // 如果已有缓存，直接返回缓存（避免重复计算）
        if (this.jsonShowDataCache !== null) {
          return this.jsonShowDataCache;
        }

        // 性能监控：记录 jsonShowData 计算耗时
        const result = perfMeasure(
          'expand-view:jsonShowData',
          () => {
            const kvListData = this.kvListData;
            const jsonList = this.jsonList;
            const computedResult = {};

            // 仅统计实际展示的字段，避免隐藏的对象父节点造成误判。
            const fieldNameCounts = new Map();
            const visibleFields = [];
            const store = useApplicationStore();
            for (const field of kvListData) {
              const isDate = ['date', 'date_nanos'].includes(field.field_type);
              if (!isDate && this.shouldHideExpandableObjectParent(field, jsonList)) continue;

              const name = getFieldNameByField(field, store);
              fieldNameCounts.set(name, (fieldNameCounts.get(name) || 0) + 1);
              visibleFields.push({ field, name, isDate });
            }

            for (const { field: cur, name, isDate } of visibleFields) {
              const fieldKey = cur.field_name;
              let fieldName = name;
              if (fieldNameCounts.get(name) > 1 && name !== fieldKey) {
                const label = name === `${cur.field_alias}(${fieldKey})` ? name : `${name}(${fieldKey})`;
                fieldName = label;
                let suffix = 2;
                while (fieldNameCounts.has(fieldName)) {
                  fieldName = `${label} #${suffix}`;
                  suffix += 1;
                }
                fieldNameCounts.set(fieldName, 1);
              }

              // 时间字段统一走 tableRowDeepView，保证与「时间格式化」开关一致
              if (isDate) {
                computedResult[fieldName] =
                  this.tableRowDeepView(jsonList, fieldKey, cur.field_type, isFormatDate) ?? '';
                continue;
              }

              // 性能优化：简单字段直接访问，复杂字段才调用 tableRowDeepView
              if (fieldKey.indexOf('.') === -1 && fieldKey.indexOf('[') === -1) {
                // 简单字段：直接访问
                let value = jsonList[fieldKey];

                // 处理空值
                if (value === null || value === undefined || value === '') {
                  value = '--';
                } else if (typeof value === 'object') {
                  // 数组等对象需要序列化
                  value = JSON.stringify(value);
                }

                computedResult[fieldName] = value;
              } else {
                // 复杂字段（嵌套字段）：使用 tableRowDeepView
                computedResult[fieldName] =
                  this.tableRowDeepView(jsonList, fieldKey, cur.field_type, isFormatDate) ?? '';
              }
            }

            return computedResult;
          },
          {
            fieldCount: this.kvListData.length,
          },
        );

        // 缓存结果，使用 Object.freeze 创建非响应式副本；避免 JSON.stringify/parse 复制大对象
        this.jsonShowDataCache = Object.freeze(result);
        return this.jsonShowDataCache;
      },
    },
    watch: {
      // 监听数据变化，清空缓存
      data: {
        handler() {
          this.jsonShowDataCache = null;
          this.jsonShowDataCacheFormatDate = undefined;
          this.jsonShowDataCacheShowFieldAlias = undefined;
        },
        deep: false, // 禁止深度监听，避免性能问题
      },
      // 时间格式化开关变化时，强制重建 JSON 视图缓存
      isFormatDate() {
        this.jsonShowDataCache = null;
      },
      // 别名显示开关变化时，重建 JSON KEY 展示缓存
      showFieldAlias() {
        this.jsonShowDataCache = null;
      },
      // 其他字段的别名变化也可能改变当前 JSON 的键名。
      displayFieldAliasMap() {
        this.jsonShowDataCache = null;
      },
      // 监听视图切换，清空 JSON 缓存（如果需要）
      activeExpandView(newVal) {
        if (newVal === 'json' && this.jsonShowDataCache === null) {
          // 切换到 JSON 视图时，如果缓存为空，触发计算
          // computed 会自动计算
        }
      },
    },
    mounted() {
      // 立即创建非响应式数据副本，确保 kv-list 可以立即渲染骨架屏
      // 使用浅拷贝 + Object.freeze 创建非响应式数据副本
      // 防止整行日志对象进入 Vue2 深度响应式系统
      this.rawRowData = Object.freeze({ ...this.data });
    },
    methods: {
      /**
       * flattened 或无子字段的 Object 不隐藏；有子字段的可解析 Object 父字段才隐藏
       */
      shouldHideExpandableObjectParent(field, row) {
        if (!field?.field_name) return false;
        if (field.field_type === 'flattened') return false;
        if (!this.fieldsWithChildrenSet.has(field.field_name)) return false;

        const rawValue = this.getExpandRawFieldValue(row, field.field_name);
        return (
          rawValue !== null &&
          typeof rawValue === 'object' &&
          !Array.isArray(rawValue) &&
          Object.keys(rawValue).length > 0
        );
      },
      /**
       * 获取展开面板字段原始值（不做 Object -> JSON.stringify）
       * 仅用于 expand-view 数据组装，不改动 JsonFormatWrapper 公共组件
       */
      getExpandRawFieldValue(row, fieldKey) {
        if (!row || !fieldKey) return undefined;

        if (Object.prototype.hasOwnProperty.call(row, fieldKey)) {
          return row[fieldKey];
        }

        if (fieldKey.indexOf('.') === -1 && fieldKey.indexOf('[') === -1) {
          return row[fieldKey];
        }

        const keyArr = fieldKey.split('.');
        let data = row;
        for (let index = 0; index < keyArr.length; index++) {
          if (data === undefined || data === null) break;
          if (Array.isArray(data)) return undefined;

          const item = keyArr[index];
          if (data?.[item] !== undefined && data?.[item] !== null) {
            data = data[item];
          } else {
            const validKey = keyArr.slice(index).join('.');
            data = data?.[validKey];
            break;
          }
        }
        return data;
      },
      collectCopyIncludeFields() {
        return (this.kvListData || [])
          .flatMap(field => [
            field.field_name,
            field.query_alias,
            ...(field.is_virtual_alias_field ? (field.source_field_names || []) : []),
          ])
          .filter(Boolean);
      },
      hasCopyableRow(row) {
        return Boolean(row && typeof row === 'object' && Object.keys(row).length);
      },
      copyRowPayload(row) {
        if (!this.hasCopyableRow(row)) return false;
        copyMessage(JSON.stringify(row));
        return true;
      },
      resolveCopyPayloadFromMemory(includeFields) {
        if (!this.rowKey) return undefined;
        const [filteredRow] = retrieveRowCacheService.getCopyRowsFromMemory([this.rowKey], { includeFields });
        if (this.hasCopyableRow(filteredRow)) return filteredRow;
        const [fullRow] = retrieveRowCacheService.getCopyRowsFromMemory([this.rowKey]);
        return this.hasCopyableRow(fullRow) ? fullRow : undefined;
      },
      handleCopy() {
        const includeFields = this.collectCopyIncludeFields();
        // 先走同步内存/展示数据，避免 await IndexedDB 后丢失点击手势导致剪贴板写入失败
        if (this.copyRowPayload(this.resolveCopyPayloadFromMemory(includeFields))) return;
        if (this.copyRowPayload(this.jsonShowData)) return;
        this.copyOriginRowAsync(includeFields);
      },
      async copyOriginRowAsync(includeFields) {
        try {
          if (this.rowKey) {
            const [originRow] = await retrieveRowCacheService.getCopyRows([this.rowKey], { includeFields });
            if (this.copyRowPayload(originRow)) return;
            const [fullRow] = await retrieveRowCacheService.getCopyRows([this.rowKey]);
            if (this.copyRowPayload(fullRow)) return;
          }
        } catch (error) {
          console.warn('[expand-view] copy origin row failed', error);
        }

        TDesignMessage("warning", { content: this.$t('原始日志数据读取失败，请稍后重试') });
      },
      handleSearch() {
        this.activeSearchKeyword = this.searchKeyword.trim();
      },
      handleClearSearch() {
        this.searchKeyword = '';
        this.activeSearchKeyword = '';
      },
      handleInputClick({ e }) {
        // Run after TInput's root-click focus, preserving V2 clear-icon blur.
        if (e.target?.closest?.('.t-input__suffix-clear')) this.$refs.fieldSearchInput?.blur();
      },
      handleInputChange(value) {
        // 当输入框内容被手动删空时，重置搜索
        if (!value?.trim?.()) {
          this.activeSearchKeyword = '';
        }
      },
    },
  };
</script>

<style lang="scss" scoped>
  .expand-view-wrapper {
    width: 100%;
    color: var(--td-text-color-primary);
    background-color: var(--bk-bg-weak);

    .view-tab {
      display: flex;
      justify-content: space-between;
      padding-right: 15px;
      font-size: 0;
      background-color: var(--bk-bg-weak);

      .tab-left {
        span {
          display: inline-block;
          width: 46px;
          height: 23px;
          font-size: 12px;
          line-height: 23px;
          color: var(--td-text-color-primary);
          text-align: center;
          cursor: pointer;

          border-top: 0;

          &:first-child {
            border-left: 0;
          }

          &.activeKv,
          &.activeJson {
            position: relative;
            font-size: 12px;
            font-weight: 500;
          }

          &.activeKv::after {
            position: absolute;
            top: -2px; /* 确保线条在元素的上方 */
            left: 14px;
            width: 17px;
            height: 2px;
            content: ''; /* 必须有content属性，即使为空 */
            background-color: var(--td-text-color-primary); /* 红色横线 */
          }

          &.activeJson::after {
            position: absolute;
            top: -2px; /* 确保线条在元素的上方 */
            left: 10px;
            width: 30px;
            height: 2px;
            content: ''; /* 必须有content属性，即使为空 */
            background-color: var(--td-text-color-primary); /* 红色横线 */
          }
        }
      }

      .tab-right {
        position: sticky;
        right: 20px;
        display: flex;
        align-items: center;

        .search-input {
          width: 200px;
          height: 22px;
          margin-right: 10px;
          background: transparent;

          :deep(.t-input__wrap),
          :deep(.t-input),
          :deep(.t-input__inner) {
            background: transparent;
          }

          :deep(.t-input) {
            height: 22px;
            min-height: 0;
            padding: 0;
            border: 0;
            border-radius: 0;
            box-shadow: inset 0 -1px var(--td-component-stroke);

            &:is(:hover, :focus-within, .t-is-focused, .t-input--focused) {
              background: transparent;
              box-shadow: inset 0 -1px var(--td-component-stroke);
            }
          }

          :deep(.t-input__inner) {
            flex: none;
            width: 200px;
            height: 22px;
            padding: 0 36px 0 0;
            font-size: var(--bklog-font-body, 12px);
            line-height: 22px;
          }

          :deep(.t-input__suffix) {
            position: absolute;
            right: 0;
            margin: 0;
          }

          :deep(.t-input__suffix-icon) {
            right: 18px;
          }
        }

        .field-search-submit {
          display: flex;
          align-items: center;
          justify-content: center;
          width: 16px;
          height: 22px;
          padding: 0;
          color: var(--td-text-color-placeholder);
          cursor: pointer;
          background: transparent;
          border: 0;
        }

        .bklog-icon {
          font-size: 16px;
          color: var(--td-text-color-secondary);
          cursor: pointer;

          &:hover {
            color: var(--td-text-color-link);
          }
        }
      }
    }

    .view-content {
      padding: 2px 15px 14px 15px;
      background-color: var(--bk-bg-weak);

      :deep(.vjs-tree) {
        /* stylelint-disable-next-line declaration-no-important */
        font-size: var(--table-fount-size) !important;

        .vjs-tree-node {
          line-height: 22px;

          .vjs-value {
            &.vjs-value-string {
              white-space: pre-wrap;
            }
          }
        }
      }

      :deep(.kv-content) {
        .bklog-text-segment {
          &.bklog-root-field {
            max-height: fit-content;
          }
        }
      }
    }
  }
</style>
<style lang="scss">
  .json-view-content {
    .vjs-tree-brackets,
    .vjs-key {
      /* stylelint-disable-next-line declaration-no-important */
      color: var(--td-warning-color-7) !important;
    }

    .vjs-value-string {
      color: var(--td-brand-color-9);
    }

    .vjs-value-number {
      color: var(--td-success-color-7);
    }

    .vjs-indent-unit.has-line {
      border-left: 1px solid var(--td-component-stroke);
    }
  }
</style>
