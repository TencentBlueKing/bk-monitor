<!-- eslint-disable vue/no-deprecated-slot-attribute -->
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
  <t-dialog
    attach="body"
    close-on-esc-keydown
    v-model:visible="showDialog"
    :z-index="dialogZIndex"
    :close-on-overlay-click="false"
    :footer="false"
    :header="$t('新增索引')"
    :width="680"
  >
    <div class="slot-container">
      <t-form
        required-mark-position="right"
        ref="formRef"
        :label-width="100"
        :data="formData"
        :rules="formRules"
      >
        <t-form-item
          class="add-index-input-container"
          :label="$t('索引')"
          name="resultTableId"
          required-mark
        >
          <t-input
            v-model.trim="formData.resultTableId"
            class="king-input"
            placeholder="log_search_*"
            @enter="handleSearch"
            @focus="(value, {e}) => handleFocus(value, e)"
          ></t-input>
          <t-button
            class="king-button"
            :disabled="!formData.resultTableId || formData.resultTableId === '*'"
            :loading="searchLoading"
            @click="handleSearch"
          >
            {{ $t('搜索') }}
          </t-button>
          <div
            v-if="indexErrorText"
            class="error-tips-container"
          >
            <span
              v-log-tooltip="{ width: 440, content: indexErrorText }"
              class="bklog-icon bklog-info-fill"
            ></span>
          </div>
          <div class="input-tips">{{ $t('支持“*”匹配，不支持其他特殊符号') }}</div>
        </t-form-item>
        <t-form-item :required-mark="false" label="">
          <div
            v-if="matchedTableIds.length"
            class="result-tips"
          >
            <i class="bk-icon icon-check-circle-shape"></i>
            {{ $t('成功匹配 {x} 条索引', { x: matchedTableIds.length }) }}
          </div>
          <ManagementListLoading :loading="tableLoading">
            <TTable
              class="bklog-legacy-table"
              :data="matchedTableIds"
              :columns="[{ colKey: 'result_table_id', title: $t('索引'), minWidth: 490 }]"
              max-height="400"
              row-key="result_table_id"
              hover
            >
              <template #empty>
                <div class="bklog-table-empty-region">
                  <empty-status
                    v-if="!tableLoading"
                    :empty-type="emptyType"
                    @operation="handleOperation"
                  />
                </div>
              </template>
            </TTable>
          </ManagementListLoading>
        </t-form-item>
        <t-form-item
          :label="$t('时间字段')"
          name="time_field"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            :clearable="false"
            :value="formData.time_field"
            filterable
            @change="handleSelectedTimeField"
          >
            <t-option
              v-for="item in timeFields"
              :value="item.field_name"
              :key="item.field_name"
              :label="String(item.field_name ?? item.field_name ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <t-form-item
          v-if="formData.time_field_type === 'long'"
          :label="$t('时间精度')"
          name="time_field_unit"
          required-mark
        >
          <t-select
            :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
            v-model:value="formData.time_field_unit"
            :clearable="false"
            filterable
          >
            <t-option
              v-for="item in timeUnits"
              :value="item.id"
              :key="item.id"
              :label="String(item.name ?? item.id ?? '')"
            >
            </t-option>
          </t-select>
        </t-form-item>
        <template #empty>
          <div>
            <empty-status
              :empty-type="emptyType"
              @operation="handleOperation"
            />
          </div>
        </template>
      </t-form>
      <div
        slot="footer"
        class="button-footer"
      >
        <t-button
          class="king-button"
          :loading="confirmLoading"
          theme="primary"
          @click="handleConfirm"
        >
          {{ $t('添加') }}
        </t-button>
        <t-button
          class="king-button"
          @click="handleCancel"
          >{{ $t('取消') }}</t-button
        >
      </div>
    </div>
  </t-dialog>
</template>

<script>
import { allocateOverlayZIndex } from '@/shared/global/overlay';
  import { Table as TTable } from 'tdesign-vue-next';
  import { assertValidForm } from '@/shared/ui/form/validate';
  import { mapState as mapPiniaState } from 'pinia';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import EmptyStatus from '@/shared/ui/empty-status/index';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';


  export default {
  emits: ["selected","update:time-index","update:timeIndex"],

    components: {
      EmptyStatus,
      ManagementListLoading,
      TTable,
    },
    props: {
      parentData: {
        type: Object,
        required: true,
      },
      timeIndex: {
        type: Object,
        default: null,
      },
    },
    watch: {
      showDialog: {
        immediate: true,
        handler(visible) {
          if (visible) this.dialogZIndex = allocateOverlayZIndex('DIALOG');
        },
      },
    },
    data() {
      const scenarioId = this.$route.name.split('-')[0];
      return {
        scenarioId,
        dialogZIndex: undefined,
        showDialog: false,
        tableLoading: false,
        searchLoading: false,
        confirmLoading: false,
        indexErrorText: '',
        emptyType: 'empty',
        matchedTableIds: [], // 匹配到的索引 id，result table id list
        timeFields: [], // 字段类型为 date 或 long 的字段
        formData: {
          resultTableId: '',
          time_field: '',
          time_field_type: '',
          time_field_unit: 'microsecond',
        },
        timeUnits: [
          { name: this.$t('秒（second）'), id: 'second' },
          { name: this.$t('毫秒（millisecond）'), id: 'millisecond' },
          { name: this.$t('微秒（microsecond）'), id: 'microsecond' },
        ],
        formRules: {
          resultTableId: [
            {
              required: true,
              trigger: 'blur',
            },
            {
              validator: val => val && val !== '*',
              trigger: 'blur',
            },
          ],
          time_field: [
            {
              required: true,
              trigger: 'change',
            },
            {
              validator: val => {
                if (!this.timeIndex) return true;
                return this.timeIndex.time_field === val;
              },
              message: this.$t('时间字段需要保持一致'),
              trigger: 'change',
            },
          ],
          time_field_unit: [
            {
              required: true,
              trigger: 'change',
            },
          ],
        },
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, ['spaceUid', 'bkBizId']),
    },
    methods: {
      openDialog() {
        this.showDialog = true;
        this.$refs.formRef.clearValidate();
        this.emptyType = 'empty';
        Object.assign(this, {
          tableLoading: false,
          searchLoading: false,
          confirmLoading: false,

          indexErrorText: '',
          matchedTableIds: [], // 匹配到的索引 id，result table id list
          timeFields: [], // 字段类型为 date 或 long 的字段
          formData: {
            resultTableId: '',
            time_field: '',
            time_field_type: '',
            time_field_unit: 'microsecond',
          },
        });
      },
      handleOperation(type) {
        if (type === 'clear-filter') {
          this.formData.resultTableId = '*';
          this.emptyType = 'empty';
          this.handleSearch();
          return;
        }

        if (type === 'refresh') {
          this.emptyType = 'empty';
          this.handleSearch();
          return;
        }
      },
      // 如果result_table_id为空，在光标后自动追加*
      handleFocus(value, event) {
        if (!this.formData.resultTableId) {
          this.formData.resultTableId = '*';
          setTimeout(() => {
            event.target.setSelectionRange(0, 0);
          }, 50);
        }
      },
      // 匹配索引和字段
      async handleSearch() {
        if (!this.formData.resultTableId || this.formData.resultTableId === '*') {
          return;
        }
        this.emptyType = 'search-empty';
        this.indexErrorText = '';
        this.formData.time_field = '';
        this.formData.time_field_type = '';
        this.formData.time_field_unit = 'microsecond';
        this.searchLoading = true;
        this.tableLoading = true;
        const [idRes, fieldRes] = await Promise.all([this.fetchList(), this.fetchInfo()]);
        this.matchedTableIds = idRes;
        this.timeFields = fieldRes;
        this.searchLoading = false;
        this.tableLoading = false;
      },
      async fetchList() {
        try {
          const res = await ServicesInstance.resultTables.list({
            query: {
              scenario_id: this.scenarioId,
              bk_biz_id: this.bkBizId,
              storage_cluster_id: this.parentData.storage_cluster_id,
              result_table_id: this.formData.resultTableId,
            },
          });
          return res.data;
        } catch (e) {
          console.warn(e);
          this.indexErrorText += e.message;
          this.emptyType = '500';
          return [];
        }
      },
      async fetchInfo(foreignParams) {
        try {
          const res = await ServicesInstance.resultTables.info(
            foreignParams
              ? foreignParams
              : {
                  params: {
                    result_table_id: this.formData.resultTableId,
                  },
                  query: {
                    scenario_id: this.scenarioId,
                    bk_biz_id: this.bkBizId,
                    storage_cluster_id: this.parentData.storage_cluster_id,
                  },
                },
          );
          if (foreignParams) return res;
          const timeFields = res.data.fields.filter(item => item.field_type === 'date' || item.field_type === 'long');
          // 如果已经添加了索引，回填三个字段（禁止更改字段名）
          if (this.timeIndex) {
            const find = timeFields.find(item => item.field_name === this.timeIndex.time_field);
            if (find) {
              Object.assign(this.formData, this.timeIndex);
            }
          }
          return timeFields;
        } catch (e) {
          console.warn(e);
          this.indexErrorText += e.message;
          this.emptyType = '500';
          return [];
        }
      },
      // 选择时间字段
      handleSelectedTimeField(fieldName) {
        this.formData.time_field = fieldName;
        this.formData.time_field_type = this.timeFields.find(item => item.field_name === fieldName).field_type;
      },
      // 确认添加
      async handleConfirm() {
        try {
          await assertValidForm(this.$refs.formRef);
          this.confirmLoading = true;
          const data = {
            scenario_id: this.scenarioId,
            bk_biz_id: this.bkBizId,
            storage_cluster_id: this.parentData.storage_cluster_id,
            basic_indices: this.parentData.indexes.map(item => ({
              index: item.result_table_id,
              time_field: this.formData.time_field,
              time_field_type: this.formData.time_field_type,
            })),
            append_index: {
              index: this.formData.resultTableId,
              time_field: this.formData.time_field,
              time_field_type: this.formData.time_field_type,
            },
          };
          await ServicesInstance.resultTables.adapt({ data });
          this.$emit('selected', {
            bk_biz_id: this.bkBizId,
            result_table_id: this.formData.resultTableId,
          });
          this.$emit('update:time-index', {
            time_field: this.formData.time_field,
            time_field_type: this.formData.time_field_type,
            time_field_unit: this.formData.time_field_unit,
          });
          this.showDialog = false;
        } catch (e) {
          console.warn(e);
        } finally {
          this.confirmLoading = false;
        }
      },
      handleCancel() {
        this.showDialog = false;
      },
    },
  };
</script>

<style scoped lang="scss">
  .slot-container {
    padding-right: 40px;

    :deep(.bk-form) {
      .bk-label {
        text-align: left;
      }

      .bk-form-content {
        position: relative;
      }
    }

    .add-index-input-container {
      position: relative;

      .king-input {
        width: calc(100% - 90px);
      }

      .king-button {
        position: absolute;
        top: 0;
        right: 0;
      }

      .error-tips-container {
        position: absolute;
        top: 0;
        right: -32px;
      }

      .bklog-icon {
        font-size: 18px;
        color: #ea3636;
        cursor: pointer;
      }

      .input-tips {
        margin-top: 2px;
        font-size: 12px;
        line-height: 14px;
        color: var(--bk-text-caption);
      }
    }

    .result-tips {
      position: absolute;
      top: 7px;
      right: 14px;
      z-index: var(--bklog-z-page);
      padding-left: 12px;
      font-size: 12px;
      color: #2dcb56;
    }

    .button-footer {
      margin-top: 20px;
      text-align: right;

      .king-button {
        width: 86px;

        &:first-child {
          margin-right: 8px;
        }
      }
    }
  }
</style>
