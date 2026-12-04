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
  <div
    :aria-busy="isExtracting"
    class="field-table-container"
  >
    <div
      v-if="!isPreviewMode"
      class="field-method-head"
    >
      <!-- <span class="field-method-link fr mr10" @click.stop="isReset = true">{{ 重置 }}</span> -->
      <div :class="{ 'table-setting': true, 'disabled-setting': isSettingDisable || isSetDisabled }">
        <div class="fr form-item-flex bk-form-item">
          <!-- <label class="bk-label has-desc" v-log-tooltip="$t('确认保留原始日志,会存储在log字段. 其他字段提取内容会进行追加')">
            <span>{{ $t('保留原始日志') }}</span>
          </label> -->
          <div class="bk-form-content">
            <t-checkbox
              v-if="!isPreviewMode && retainExtraJsonIsOpen && !isTempField"
              v-model="builtFieldVisible"
              :checked="false"


              @change="handleBuiltField"
            >
              <span style="margin-right: 20px; line-height: 30px">{{ $t('显示内置字段') }}</span>
            </t-checkbox>
          </div>
        </div>
        <!-- <bk-switcher
          size="small"
          theme="primary"
          class="visible-deleted-btn"
          v-model="deletedVisible"
          @change="visibleHandle">
        </bk-switcher> -->
        <div @click="visibleHandle">
          <span
            :class="`bk-icon toggle-icon icon-${deletedVisible ? 'eye-slash' : 'eye'}`"
            data-test-id="fieldExtractionBox_span_hideItem"
          >
          </span>
          <span class="visible-deleted-text">
            {{ $t('已隐藏 {n} 项', { n: deletedNum }) }}
          </span>
        </div>
      </div>
    </div>

    <div class="preview-panel-left">
      <bk-form
        ref="fieldsForm"
        :label-width="0"
        :model="formData"
      >
        <management-list-loading :loading="isExtracting" :row-height="isPreviewMode ? 43 : 51">
          <bk-table
            class="field-table"
            :class="!isPreviewMode ? 'add-field-table' : ''"
            :data="changeTableList"
            :empty-text="$t('暂无内容')"
            row-key="field_index"
            size="small"
            col-border
          >
            <template>
              <!-- <bk-table-column
                v-if="!isPreviewMode && extractMethod === 'bk_log_delimiter'"
                width="40"
                :resizable="false"
                align="center"
                label=""
              >
                <template #default="props">
                  <span>{{ props.row.field_index }}</span>
                </template>
              </bk-table-column> -->
              <!-- 来源 -->
              <bk-table-column
                native-cell-slot
                :label="$t('来源')"
                align="center"
                :resizable="false"
                width="60"
              >
                <template #default="props">
                  <div class="source-box">
                    <span
                      v-if="props.row.is_built_in"
                      class="source-built"
                      >{{ $t('内置') }}</span
                    >
                    <span
                      v-else-if="props.row.is_add_in"
                      class="source-add"
                      >{{ $t('添加') }}</span
                    >
                    <span
                      v-else
                      class="source-debug"
                      >{{ $t('调试') }}</span
                    >
                  </div>
                </template>
              </bk-table-column>
              <!-- 字段名 -->
              <bk-table-column
                native-cell-slot
                :label="$t('字段名')"
                :render-header="$renderHeader"
                :resizable="false"
                min-width="140"
              >
                <template #default="props">
                  <div
                    v-if="isPreviewMode || props.row.is_objectKey"
                    v-log-tooltip.top="props.row.field_name"
                    class="overflow-tips-field-name"
                  >
                    <span
                      v-if="props.row.is_objectKey"
                      class="ext-btn bklog-icon bklog-subnode"
                    ></span>
                    <span>{{ props.row.field_name }}</span>
                  </div>
                  <bk-form-item
                    v-else
                    :class="{ 'is-required is-error': props.row.fieldErr, 'disable-background': props.row.is_built_in }"
                    class="participle-form-item"
                  >
                    <span
                      v-if="canExpandObjectField(props.row) && !props.row.expand"
                      class="ext-btn rotate bklog-icon bklog-arrow-down-filled"
                      @click="expandObject(props.row, true)"
                    ></span>
                    <span
                      v-if="canExpandObjectField(props.row) && props.row.expand"
                      class="ext-btn bklog-icon bklog-arrow-down-filled"
                      @click="expandObject(props.row, false)"
                    ></span>
                    <!-- 如果为内置字段且有alias_name则优先展示alias_name -->
                    <t-input
                      v-if="props.row.is_built_in && props.row.alias_name"
                      v-model.trim="props.row.alias_name"
                      class="participle-field-name-input-pl5"
                      :disabled="getFieldEditDisabled(props.row)"
                      :status="props.row.fieldErr && !props.row.btnShow ? 'error' : 'default'"
                      @blur="checkFieldNameItem(props.row)"
                    >
                      <template v-if="props.row.fieldErr && !props.row.btnShow" #suffixIcon>
                        <i
                          v-log-tooltip.top="props.row.fieldErr"
                          :aria-label="props.row.fieldErr"
                          class="bk-icon icon-exclamation-circle-shape field-name-error-icon"
                        ></i>
                      </template>
                    </t-input>
                    <t-input
                      v-else
                      v-model.trim="props.row.field_name"
                      :class="props.row.alias_name || props.row.alias_name_show ? 'participle-field-name-input' : ''"
                      class="participle-field-name-input-pl5"
                      :disabled="getFieldEditDisabled(props.row)"
                      :status="props.row.fieldErr && !props.row.btnShow ? 'error' : 'default'"
                      @blur="checkFieldNameItem(props.row)"
                    >
                      <template v-if="props.row.fieldErr && !props.row.btnShow" #suffixIcon>
                        <i
                          v-log-tooltip.top="props.row.fieldErr"
                          :aria-label="props.row.fieldErr"
                          class="bk-icon icon-exclamation-circle-shape field-name-error-icon"
                        ></i>
                      </template>
                    </t-input>
                    <template v-if="(props.row.alias_name || props.row.alias_name_show) && !props.row.is_built_in">
                      <div
                        class="participle-icon"
                        :class="getFieldEditDisabled(props.row) ? 'participle-icon-color' : ''"
                      >
                        <i
                          style="color: var(--bklog-brand-primary); margin: 0 10px"
                          class="bk-icon bklog-icon bklog-yingshe"
                        ></i>
                      </div>
                      <t-input
                        v-model.trim="props.row.alias_name"
                        class="participle-alias-name-input"
                        :disabled="getFieldEditDisabled(props.row)"
                        @blur="checkAliasNameItem(props.row)"
                      ></t-input>
                    </template>
                    <!-- 重命名按钮，在json格式下重复内置字段或非法字符触发 -->
                    <!-- <template v-if="selectEtlConfig === 'bk_log_json' && props.row.btnShow && !props.row.alias_name"> -->
                    <template
                      v-if="
                        selectEtlConfig === 'bk_log_json' &&
                        props.row.fieldAliasErr &&
                        !props.row.alias_name &&
                        !props.row.alias_name_show
                      "
                    >
                      <t-button
                        v-log-tooltip.top="
                          {
                            width: props.row.width,
                            content: props.row.fieldAliasErr,
                          } || '点击定义字段名映射'
                        "
                        :theme="'danger'"
                        class="tooltips-btn"
                        @click="handlePopoverRename(props.row)"
                      >
                        {{ $t('字段映射') }}
                      </t-button>
                    </template>
                  </bk-form-item>
                </template>
              </bk-table-column>

              <!-- 字段说明 -->
              <!-- <bk-table-column
                :render-header="renderHeaderDescription"
                :resizable="false"
                min-width="100"
              >
                <template #default="props">
                  <div
                    v-if="isPreviewMode"
                    class="overflow-tips"
                    v-log-overflow-tips
                  >
                    <span>{{ props.row.description }}</span>
                  </div>
                  <bk-input
                    v-else
                    v-model.trim="props.row.description"
                    :disabled="props.row.is_delete || isSetDisabled"
                  ></bk-input>
                </template>
              </bk-table-column> -->
              <!-- 类型 -->
              <bk-table-column
                native-cell-slot
                :label="$t('类型')"
                :render-header="$renderHeader"
                :resizable="false"
                min-width="100"
              >
                <template #default="props">
                  <div
                    v-if="isPreviewMode"
                    v-log-overflow-tips
                    class="overflow-tips"
                  >
                    <span>{{ props.row.field_type }}</span>
                  </div>
                  <!-- <bk-form-item v-else
                    :required="true"
                    :rules="props.row.is_delete ? notCheck : rules.field_type"
                    :property="'tableList.' + props.$index + '.field_type'">
                    <bk-select
                      :clearable="false"
                      :disabled="props.row.is_delete"
                      v-model="props.row.field_type"
                      @selected="(value) => {
                        fieldTypeSelect(value, props.row, props.$index)
                      }">
                      <bk-option v-for="option in globalsData.field_data_type"
                        :key="option.id"
                        :id="option.id"
                        :name="option.name">
                      </bk-option>
                    </bk-select>
                  </bk-form-item> -->
                  <!-- 替代方案 -->
                  <!-- <bk-form-item v-else
                  :class="{ 'is-required is-error': props.row.typeErr }"
                   :rules="props.row.is_delete ? notCheck : rules.field_type"
                   :property="'tableList.' + props.$index + '.field_type'"> -->
                  <bk-form-item
                    v-else
                    :class="{ 'is-required is-error': props.row.typeErr }"
                  >
                    <div class="field-type-control">
                      <bk-select
                        v-model="props.row.field_type"
                        class="field-type-select"
                        :clearable="false"
                        :disabled="props.row.is_delete || isSetDisabled || props.row.is_built_in"
                        :status="props.row.typeErr ? 'error' : 'default'"
                        @selected="
                          value => {
                            fieldTypeSelect(value, props.row, props.$index);
                          }
                        "
                      >
                        <bk-option
                          v-for="option in globalsData.field_data_type"
                          :id="option.id"
                          :key="option.id"
                          :disabled="isTypeDisabled(props.row, option)"
                          :name="option.name"
                        >
                        </bk-option>
                      </bk-select>
                      <i
                        v-if="props.row.typeErr"
                        v-log-tooltip.top="$t('必填项')"
                        :aria-label="$t('必填项')"
                        class="bk-icon icon-exclamation-circle-shape field-name-error-icon"
                      ></i>
                    </div>
                  </bk-form-item>
                </template>
              </bk-table-column>
              <!--<bk-table-column :label="聚合" align="center" :resizable="false" width="50">
                <template slot-scope="props">
                  <bk-popover v-if="props.row.is_time" :content="$t('时间字段默认设置可以聚合')">
                    <bk-checkbox
                      disabled
                      v-model="props.row.is_dimension">
                    </bk-checkbox>
                  </bk-popover>
                  <bk-checkbox v-else
                    :disabled="isPreviewMode || props.row.is_delete || props.row.is_analyzed"
                    v-model="props.row.is_dimension">
                  </bk-checkbox>
                </template>
              </bk-table-column>-->
              <!-- 字符串类型下才能设置分词， 分词和维度只能选其中一个，且分词和时间不能同时存在, 选定时间后就同时勾选维度-->
              <!-- 分词 -->
              <!-- <bk-table-column
                :render-header="renderHeaderParticipleName"
                :resizable="false"
                :width="getParticipleWidth"
                align="center"
              >
                <template #default="props">
                  <bk-checkbox
                    v-model="props.row.is_analyzed"
                    :disabled="getCustomizeDisabled(props.row, 'analyzed')"
                    @change="() => handelChangeAnalyzed(props.row.is_analyzed, props.$index)"
                  >
                  </bk-checkbox>
                </template>
              </bk-table-column> -->
              <!-- 分词符 -->
              <bk-table-column
                native-cell-slot
                :render-header="renderHeaderParticipleName"
                :resizable="false"
                align="left"
                min-width="200"
              >
                <template #default="props">
                  <!-- 预览模式-->
                  <template v-if="isPreviewMode">
                    <template v-if="props.row.is_analyzed">
                      <div>
                        {{ props.row.participleState === 'custom' ? props.row.tokenize_on_chars : '自然语言分词' }}；
                        {{ $t('大小写敏感') }}: {{ props.row.is_case_sensitive ? '是' : '否' }}
                      </div>
                    </template>
                    <div v-else>{{ $t('不分词') }}</div>
                  </template>
                  <template v-else>
                    <div v-if="props.row.field_type === 'string' && !props.row.is_built_in">
                      <bk-popconfirm
                        class="participle-popconfirm"
                        :is-show="isShowParticiple"
                        trigger="click"
                        @confirm="handleConfirmParticiple(props.row, props.$index)"
                      >
                        <div slot="content">
                          <div>
                            <bk-form
                              class="participle-form"
                              :label-width="95"
                              :model="formData"
                            >
                              <bk-form-item
                                :label="$t('分词')"
                                :property="'source_name'"
                              >
                                <t-switch
                                  v-model="currentIsAnalyzed"
                                  :disabled="getCustomizeDisabled(props.row, 'analyzed')"

                                  @change="() => handelChangeAnalyzed()"
                                ></t-switch>
                              </bk-form-item>
                              <bk-form-item
                                :label="$t('分词符')"
                                :property="'participle'"
                              >
                                <div class="bk-button-group" data-bklog-button-group="connected">
                                  <t-button
                                    v-for="option in participleList"
                                    :key="option.id"
                                    class="participle-btn"
                                    :aria-pressed="currentParticipleState === option.id"
                                    :data-test-id="`fieldExtractionBox_button_filterMethod${option.id}`"
                                    :disabled="getCustomizeDisabled(props.row)"
                                    @click="handleChangeParticipleState(option.id, props.$index)"
                                  >
                                    {{ option.name }}
                                  </t-button>
                                </div>
                                <t-input
                                  v-if="currentParticipleState === 'custom'"
                                  v-model="currentTokenizeOnChars"
                                  style="margin-top: 10px"
                                  :disabled="getCustomizeDisabled(props.row)"
                                >
                                </t-input>
                              </bk-form-item>
                              <bk-form-item
                                :label="$t('大小写敏感')"
                                :property="'is_case_sensitive'"
                              >
                                <t-switch
                                  v-model="currentIsCaseSensitive"
                                  :disabled="getCustomizeDisabled(props.row)"

                                ></t-switch>
                              </bk-form-item>
                            </bk-form>
                          </div>
                        </div>
                        <div
                          class="participle-cell-wrap"
                          @click="handlePopover(props.row, props.$index)"
                        >
                          <div
                            v-if="props.row.is_analyzed"
                            style="width: 85%"
                          >
                            <div
                              v-log-tooltip="
                                props.row.participleState === 'custom' ? props.row.tokenize_on_chars : '自然语言分词'
                              "
                              class="participle_content"
                            >
                              {{ props.row.participleState === 'custom' ? props.row.tokenize_on_chars : '自然语言分词' }}
                            </div>
                            <div style="margin-top: -10px">
                              {{ $t('大小写敏感') }}: {{ props.row.is_case_sensitive ? '是' : '否' }}
                            </div>
                          </div>
                          <div
                            v-else
                            style="width: 85%"
                          >
                            {{ $t('不分词') }}
                          </div>
                          <div class="participle-select-icon bk-icon icon-angle-down"></div>
                        </div>
                      </bk-popconfirm>
                    </div>
                    <div v-else>
                      <t-input
                        class="participle-disabled-input"
                        :placeholder="$t('无需设置')"
                        disabled
                      >
                      </t-input>
                    </div>
                  </template>
                </template>
              </bk-table-column>
              <!-- 操作 -->
              <bk-table-column
                native-cell-slot
                v-if="getOperatorDisabled && !isPreviewMode"
                width="60"
                :label="$t('操作')"
                :render-header="$renderHeader"
                :resizable="false"
                align="center"
                prop="plugin_version"
              >
                <template #default="props">
                  <span
                    :style="`color:${isSetDisabled ? 'var(--bk-border-strong)' : 'var(--bklog-brand-primary)'};`"
                    class="table-link"
                    @click="isDisableOperate(props.row)"
                  >
                    <!-- {{ props.row.is_delete ? $t('复原') : $t('隐藏') }} -->
                    <i
                      v-if="props.row.is_delete"
                      v-log-tooltip.top="$t('复原')"
                      class="bk-icon bklog-icon bklog-eye"
                    ></i>
                    <i
                      v-else
                      v-log-tooltip.top="$t('隐藏')"
                      class="bk-icon bklog-icon bklog-eye-slash"
                    ></i>
                  </span>

                  <i
                    v-if="props.row.is_add_in"
                    v-log-tooltip.top="$t('删除')"
                    class="bk-icon bklog-icon bklog-log-delete"
                    @click="deleteField(props.row)"
                  ></i>
                </template>
              </bk-table-column>
              <div
                slot="empty"
                class="empty-text"
              >
                {{ $t('请先选择字段提取模式') }}
              </div>
            </template>
          </bk-table>
        </management-list-loading>
      </bk-form>
    </div>

    <div class="preview-panel-right" :class="{ 'is-editable': !isPreviewMode }">
      <div class="preview-title preview-item">
        {{ $t('预览（值）') }}
      </div>
      <template v-if="isExtracting">
        <div v-for="row in 6" :key="row" class="preview-item preview-skeleton-row" aria-hidden="true">
          <item-skeleton :rows="1" :columns="1" type="list" gap="0px" row-height="14px" />
        </div>
      </template>
      <template v-else-if="deletedVisible">
        <div
          v-for="(row, index) in hideDeletedTable"
          :key="index"
          v-log-tooltip.top="{ content: row.value || $t('暂无数据'), allowHTML: false }"
          class="preview-item"
        >
          {{ row.value }}
        </div>
      </template>
      <template v-else>
        <div
          v-for="(row, index) in tableList"
          :key="index"
          v-log-tooltip.top="{ content: row.value || $t('暂无数据'), allowHTML: false }"
          class="preview-item"
        >
          {{ row.value }}
        </div>
      </template>
    </div>

    <bk-dialog
      v-model="isReset"
      :title="$t('重置确认')"
      theme="primary"
      @confirm="resetField"
    >
      {{ $t('重置将丢失当前的配置信息，重置为上一次保存的配置内容。确认请继续。') }}
    </bk-dialog>
  </div>
</template>

<script>
import { mapState as mapPiniaState } from 'pinia';
import { useCollectionStore } from '@/app/state/domains/collection-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import { useApplicationStore } from '@/app/state/domains/application-store';

  import { isFieldTypeDisabled, judgeNumber } from '@/shared/lib/util';
  import ItemSkeleton from '@/app/skeleton/item-skeleton';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
  export default {
  emits: ["handle-table-data","handleTableData","reset","delete-visible","deleteVisible","handle-keep-log","handleKeepLog","handle-built-field","handleBuiltField","delete-field","deleteField"],

    name: 'FieldTable',
    components: { ItemSkeleton, ManagementListLoading },
    props: {
      isEditJson: {
        type: Boolean,
        default: undefined,
      },
      tableType: {
        type: String,
        default: 'edit',
      },
      extractMethod: {
        type: String,
        default: 'bk_log_json',
      },
      deletedVisible: {
        type: Boolean,
        default: true,
      },
      // jsonText: {
      //     type: Array
      // },
      fields: {
        type: Array,
        default: () => [],
      },
      isTempField: {
        type: Boolean,
        default: false,
      },
      isExtracting: {
        type: Boolean,
        default: false,
      },
      originalTextTokenizeOnChars: {
        type: String,
        default: '',
      },
      retainExtraJson: {
        type: Boolean,
        default: false,
      },
      builtFieldShow: {
        type: Boolean,
        default: false,
      },
      selectEtlConfig: {
        type: String,
        default: 'bk_log_json',
      },
      isSetDisabled: {
        type: Boolean,
        default: false,
      },
    },
    data() {
      return {
        isReset: false,
        dialogDate: false,
        curRow: {},
        formData: {
          tableList: [],
        },
        isShowParticiple: false,
        // timeCheckResult: false,
        checkLoading: false,
        retainOriginalText: true, // 保留原始日志
        builtFieldVisible: false,
        currentIsAnalyzed: false,
        currentParticipleState: '',
        currentTokenizeOnChars: '',
        currentIsCaseSensitive: false,
        participleList: [
          {
            id: 'default',
            name: this.$t('自然语言分词'),
            placeholder: this.$t('自然语言分词，按照日常语法习惯进行分词'),
          },
          {
            id: 'custom',
            name: this.$t('自定义'),
            placeholder: this.$t('支持自定义分词符，可按需自行配置符号进行分词'),
          },
        ],
        rules: {
          field_name: [
            // 存在bug，暂时启用
            // {
            //     required: true,
            //     trigger: 'blur'
            // },
            // {
            //     validator: this.checkFieldNameFormat,
            //     trigger: 'blur'
            // },
            // {
            //     validator: this.checkFieldName,
            //     trigger: 'blur'
            // }
          ],
          field_type: [
            // {
            //     required: true,
            //     trigger: 'change'
            // }
          ],
          notCheck: [
            {
              validator() {
                return true;
              },
              trigger: 'change',
            },
          ],
        },
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
      }),
      ...mapPiniaState(useCollectionStore, ['curCollect']),
      ...mapPiniaState(useGlobalsStore, ['globalsData']),
      isSettingDisable() {
        return !this.fields.length;
      },
      deletedNum() {
        return this.formData.tableList.filter(item => item.is_delete).length;
      },
      isPreviewMode() {
        return this.tableType === 'preview';
      },
      tableList() {
        return this.formData.tableList;
      },
      hideDeletedTable() {
        return this.formData.tableList.filter(item => !item.is_delete);
      },
      changeTableList() {
        return this.deletedVisible ? this.hideDeletedTable : this.tableList;
      },
      getParticipleWidth() {
        return useApplicationStore().isEnLanguage ? '65' : '50';
      },
      retainExtraJsonIsOpen() {
        return this.globalsData?.retain_extra_json ?? false;
      },
      getOperatorDisabled() {
        if (this.selectEtlConfig === 'bk_log_json') return true;
        return !this.isPreviewMode && this.extractMethod !== 'bk_log_regexp';
      },
    },
    watch: {
      fields: {
        deep: true,
        handler() {
          this.reset();
        },
      },
      builtFieldShow(newVal) {
        this.builtFieldVisible = newVal;
      },
    },
    async mounted() {
      this.builtFieldVisible = this.builtFieldShow;
      this.reset();
      this.$emit('handle-table-data', this.changeTableList);
    },
    methods: {
      reset() {
        const arr = [];
        const copyFields = structuredClone(this.fields); // option指向地址bug
        const errTemp = {
          fieldErr: '',
          typeErr: false,
          aliasErr: '',
        };
        if (this.extractMethod !== 'bk_log_json') {
          errTemp.aliasErr = false;
        }
        copyFields.reduce((list, item) => {
          list.push(Object.assign({}, errTemp, item));
          return list;
        }, arr);
        arr.forEach(item => (item.previous_type = item.field_type));
        // if (!this.isPreviewMode) {
        // arr = arr.filter(item => !item.is_built_in);
        // }
        if (this.isEditJson === false && !this.isTempField) {
          // 新建JSON时，类型如果不是数字，则默认为字符串
          arr.forEach(item => {
            if (typeof item.value !== 'number') {
              item.field_type = item.field_type || 'string';
              item.previous_type = 'string';
            }
          });
        }

        // 根据预览值 value 判断不是数字，则默认为字符串
        arr.forEach(item => {
          const { value, field_type: fieldType } = item;
          item.participleState = item.tokenize_on_chars ? 'custom' : 'default';

          if (fieldType === '' && value !== '' && this.judgeNumber(value)) {
            item.field_type = 'string';
            item.previous_type = 'string';
          }
          this.validateInput(item);
        });
        this.formData.tableList.splice(0, this.formData.tableList.length, ...arr);
      },
      resetField() {
        this.$emit('reset');
      },
      // 当前字段类型是否禁用（公共实现见 @/common/util）
      isTypeDisabled: isFieldTypeDisabled,
      fieldTypeSelect(val, $row, $index) {
        const fieldName = $row.field_name;
        const fieldType = $row.field_type;
        const previousType = $row.previous_type;
        const isAnalyzed = $row.is_analyzed;
        const isCaseSensitive = $row.is_case_sensitive;
        const participleState = $row.participleState;
        const tokenizeOnChars = $row.tokenize_on_chars;
        if (val !== 'string') {
          const assignObj = {
            is_analyzed: false,
            participleState: 'default',
            tokenize_on_chars: '',
            is_case_sensitive: false,
          };
          Object.assign(this.changeTableList[$index], assignObj);
        }
        if (fieldType && this.curCollect.table_id) {
          const row = this.fields.find(item => item.field_name === fieldName);
          if (row?.field_type && row.field_type !== val) {
            const h = this.$createElement;
            this.$bkInfo({
              // title: '修改',
              // subTitle: '修改类型后，会影响到之前采集的数据',
              subHeader: h(
                'p',
                {
                  style: {
                    whiteSpace: 'normal',
                  },
                },
                this.$t('更改字段类型后在同时检索新老数据时可能会出现异常，确认请继续'),
              ),
              type: 'warning',
              confirmFn: () => {
                this.changeTableList[$index].field_type = val;
                this.changeTableList[$index].previousType = val;
                this.checkTypeItem($row);
              },
              cancelFn: () => {
                const assignObj = {
                  field_type: previousType,
                  is_analyzed: isAnalyzed,
                  participleState,
                  tokenize_on_chars: tokenizeOnChars,
                  is_case_sensitive: isCaseSensitive,
                };
                Object.assign(this.changeTableList[$index], assignObj);
                this.checkTypeItem($row);
              },
            });
            return false;
          }
        } else {
          this.changeTableList[$index].field_type = val;
        }
        this.checkTypeItem($row);
      },
      handlePopover(row) {
        this.currentParticipleState = row.participleState;
        this.currentIsCaseSensitive = row.is_case_sensitive;
        this.currentTokenizeOnChars = row.tokenize_on_chars;
        this.currentIsAnalyzed = row.is_analyzed;
      },
      handleConfirmParticiple(row) {
        this.$set(row, 'is_analyzed', this.currentIsAnalyzed);
        this.$set(row, 'is_case_sensitive', this.currentIsCaseSensitive);
        this.$set(row, 'tokenize_on_chars', this.currentTokenizeOnChars);
        this.$set(row, 'participleState', this.currentParticipleState);
      },
      handlePopoverRename(row) {
        this.$set(row, 'alias_name_show', true);
      },
      handelChangeAnalyzed() {
        if (!this.currentIsAnalyzed) {
          this.currentIsCaseSensitive = false;
          this.currentTokenizeOnChars = '';
          this.currentParticipleState = 'default';
        }
      },
      handleChangeParticipleState(state) {
        this.currentParticipleState = state;
        this.currentTokenizeOnChars = state === 'custom' ? this.originalTextTokenizeOnChars : '';
      },
      // formatChange(val) {
      //   this.timeCheckResult = false;
      //   this.dialogField.time_format = val;
      // },
      // viewStandard() {
      //   if (this.isSettingDisable) return;

      //   this.$emit('standard');
      // },
      judgeNumber,
      getData() {
        const data = structuredClone(this.formData.tableList);
        data.forEach(item => {
          if (Object.prototype.hasOwnProperty.call(item, 'fieldErr')) {
            delete item.fieldErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'aliasErr')) {
            delete item.aliasErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'typeErr')) {
            delete item.typeErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'fieldAliasErr')) {
            delete item.fieldAliasErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'alias_name_show')) {
            delete item.alias_name_show;
          }
        });
        return data;
      },
      getAlltData() {
        const data = structuredClone(this.formData.tableList);

        data.forEach(item => {
          if (Object.prototype.hasOwnProperty.call(item, 'fieldErr')) {
            delete item.fieldErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'aliasErr')) {
            delete item.aliasErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'typeErr')) {
            delete item.typeErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'fieldAliasErr')) {
            delete item.fieldAliasErr;
          }

          if (Object.prototype.hasOwnProperty.call(item, 'alias_name_show')) {
            delete item.alias_name_show;
          }
        });
        return data;
      },
      // checkFieldNameFormat (val) {
      //     return /^(?!_)(?!.*?_$)^[A-Za-z0-9_]+$/ig.test(val)
      // },
      // checkFieldName (val) {
      //     return this.extractMethod === 'bk_log_json' ?
      //             true : !this.globalsData.field_built_in.find(item => item.id === val.toLocaleLowerCase())
      // },
      checkTypeItem(row) {
        if (row.is_objectKey) {
          return true;
        }
        row.typeErr = row.is_delete ? false : !row.field_type;
        return !row.typeErr;
      },
      checkType() {
        return new Promise((resolve, reject) => {
          try {
            let result = true;
            this.formData.tableList.forEach(row => {
              if (!this.checkTypeItem(row)) {
                result = false;
              }
            });
            if (result) {
              resolve();
            } else {
              console.warn('Type校验错误');
              reject(result);
            }
          } catch (err) {
            console.warn('Type校验错误');
            reject(err);
          }
        });
      },
      checkFieldNameItem(row) {
        this.validateInput(row);
        if (row.alias_name) {
          return;
        }
        const { field_name: fieldName, is_delete: isDelete, field_index, is_time } = row;
        let result = '';
        let aliasResult = '';
        let width = 220;
        let btnShow = false;
        if (!isDelete) {
          if (!fieldName) {
            result = this.$t('必填项');
          } else if (!/^(?!_)(?!.*?_$)^[A-Za-z0-9_]+$/gi.test(fieldName)) {
            if (this.selectEtlConfig === 'bk_log_json') {
              btnShow = true;
              aliasResult = this.$t(
                '检测到字段名称包含异常值，只能包含a-z、A-Z、0-9和_，且不能以_开头和结尾。请重命名，命名后原字段将被覆盖；',
              );
              width = 300;
            } else {
              result = this.$t('只能包含a-z、A-Z、0-9和_，且不能以_开头和结尾');
            }
          } else if (
            this.extractMethod !== 'bk_log_json' &&
            this.globalsData.field_built_in.find(item => item.id === fieldName.toLocaleLowerCase())
          ) {
            result =
              this.extractMethod === 'bk_log_regexp'
                ? this.$t('字段名与系统字段重复，必须修改正则表达式')
                : this.$t('字段名与系统内置字段重复');
          } else if (
            this.extractMethod === 'bk_log_json' &&
            this.globalsData.field_built_in.find(item => item.id === fieldName.toLocaleLowerCase())
          ) {
            btnShow = true;
            aliasResult = this.$t('检测到字段名与系统内置名称冲突。请重命名,命名后原字段将被覆盖');
            width = 220;
          } else if (this.extractMethod === 'bk_log_delimiter' || this.selectEtlConfig === 'bk_log_json') {
            result = this.filedNameIsConflict(field_index, fieldName, is_time) ? this.$t('字段名称冲突, 请调整') : '';
          } else {
            result = '';
          }
        } else {
          result = '';
        }
        if (!row.alias_name) {
          this.$set(row, 'btnShow', btnShow);
        }
        row.fieldErr = result;
        this.$set(row, 'fieldAliasErr', aliasResult);
        this.$set(row, 'width', width);
        this.$emit('handle-table-data', this.changeTableList);
        return result || aliasResult;
      },
      checkAliasNameItem(row) {
        const { alias_name: aliasName, is_delete: isDelete, field_index } = row;
        let queryResult = '';
        row.btnShow = false;
        if (!aliasName) {
          this.$set(row, 'alias_name_show', false);
          row.btnShow = true;
          return false;
        }
        if (!isDelete) {
          if (!/^[A-Za-z0-9_]+$/g.test(aliasName)) {
            queryResult = this.$t('重命名只能包含a-z、A-Z、0-9和_');
          } else if (this.globalsData.field_built_in.find(item => item.id === aliasName.toLocaleLowerCase())) {
            queryResult = this.$t('重命名与系统内置字段重复');
          } else if (aliasName === row.field_name) {
            queryResult = this.$t('重命名与字段名重复');
          } else if (this.selectEtlConfig === 'bk_log_json') {
            // 此处对比还是字段名，要改成重名间对比

            queryResult = this.filedNameIsConflict(field_index, aliasName) ? this.$t('重命名字段名称冲突, 请调整') : '';
          } else {
            queryResult = '';
          }
        } else {
          queryResult = '';
        }
        this.$set(row, 'fieldErr', queryResult);
        this.$emit('handle-table-data', this.changeTableList);
        return queryResult;
      },
      checkFieldName() {
        return new Promise((resolve, reject) => {
          try {
            let result = true;
            this.formData.tableList.forEach(row => {
              // 如果有别名，不判断字段名，判断别名，如果为内置字段不判断
              if (!row.is_built_in && !row.is_objectKey) {
                const hasAliasNameIssue = row.alias_name && this.checkAliasNameItem(row);
                const hasFieldNameIssue = this.checkFieldNameItem(row);
                if (hasAliasNameIssue || hasFieldNameIssue) {
                  result = false;
                }
              }
            });
            if (result) {
              resolve();
            } else {
              console.warn('FieldName或aliasName校验错误');
              reject(result);
            }
          } catch (err) {
            console.warn('FieldName校验错误');
            reject(err);
          }
        });
      },
      checkAliasName() {
        return new Promise((resolve, reject) => {
          try {
            let result = true;
            this.formData.tableList.forEach(row => {
              if (!row.is_built_in) {
                if (this.checkAliasNameItem(row)) {
                  result = false;
                }
              }
            });
            if (result) {
              resolve();
            } else {
              console.warn('AliasName校验错误');
              reject(result);
            }
          } catch (err) {
            console.warn('AliasName校验错误');
            reject(err);
          }
        });
      },

      validateFieldTable() {
        const promises = [];
        promises.push(this.checkAliasName());
        promises.push(this.checkFieldName());
        promises.push(this.checkType());
        return promises;
      },
      visibleHandle() {
        if (this.isSettingDisable) return;

        this.$emit('delete-visible', !this.deletedVisible);
      },
      handleKeepLog(value) {
        this.$emit('handle-keep-log', value);
      },
      // 表格展示内置字段
      handleBuiltField(value) {
        this.$emit('handle-built-field', value);
        this.builtFieldVisible = !this.builtFieldVisible;
      },

      renderHeaderDescription(h) {
        return h(
          'div',
          {
            class: 'render-header',
          },
          [
            h('span', { directives: [{ name: 'log-overflow-tips' }], class: 'title-overflow' }, [this.$t('字段说明')]),
            h('span', this.$t('(选填)')),
          ],
        );
      },
      renderHeaderParticipleName(h) {
        return h(
          'span',
          {
            directives: [
              {
                name: 'log-tooltip',
                value: this.$t('选中分词,适用于分词检索,不能用于指标和维度'),
              },
            ],
          },
          [
            h(
              'span',
              {
                class: 'render-Participle title-overflow',
                directives: [{ name: 'log-overflow-tips' }],
              },
              [this.$t('分词符')],
            ),
          ],
        );
      },
      isDisableOperate(row) {
        if (this.isSetDisabled) return;
        row.is_delete = !row.is_delete;
        this.$emit('handle-table-data', this.changeTableList);
      },

      filedNameIsConflict(fieldIndex, fieldName, isTime = false) {
        const otherFieldNameList = this.formData.tableList.filter(item => {
          // 指定日志时间的字段名会重复
          return item.field_index !== fieldIndex && (!isTime || !item.is_time);
        });
        return otherFieldNameList.some(item => item.field_name === fieldName);
      },
      /** 当前字段是否禁用 */
      getFieldEditDisabled(row) {
        if (row?.is_delete) return true;
        if (row?.is_built_in) return true;
        // if (row?.field_type === 'object') return true;
        if (this.selectEtlConfig === 'bk_log_json') return false;
        return this.extractMethod !== 'bk_log_delimiter' || this.isSetDisabled;
      },
      /**
       * @desc: 判断当前分词符或者分词符有关的子项是否禁用
       * @param {Any} row 字段信息
       * @param {String} type 是分词还是分词有关的子项
       * @returns {Boolean}
       */
      getCustomizeDisabled(row, type = 'analyzed-item') {
        const { is_delete: isDelete, field_type: fieldType } = row;
        let atLastAnalyzed = this.currentIsAnalyzed;
        if (type === 'analyzed') atLastAnalyzed = true;
        return this.isPreviewMode || isDelete || fieldType !== 'string' || !atLastAnalyzed || this.isSetDisabled;
      },
      /** 动态对象边界字段不展开内部 mapping */
      canExpandObjectField(row) {
        return row.field_type === 'object' && !!row.children?.length;
      },
      expandObject(row, show) {
        if (!this.canExpandObjectField(row)) {
          return;
        }
        row.expand = show;
        const index = this.formData.tableList.findIndex(item => item.field_name === row.field_name);
        if (show) {
          if (index !== -1) {
            this.formData.tableList.splice(index + 1, 0, ...row.children);
          }
        } else {
          if (index !== -1) {
            const childrenCount = row.children.length;
            this.formData.tableList.splice(index + 1, childrenCount);
          }
        }
      },
      deleteField(row) {
        this.$emit('delete-field', row);
      },
      // isShowFieldDateIcon(row) {
      //   return ['string', 'int', 'long'].includes(row.field_type);
      // },
      // 不满足特定正则表达式时添加双引号，并且确保已经添加过的不会再重复添加
      validateInput(row) {
        if (!row.field_name || this.extractMethod !== 'bk_log_json') {
          return;
        }
        const quotedPattern = /^".*"$/;
        // 定义正则，用于检测字段名称的合法性
        const validFieldPattern = /^[A-Za-z_][0-9A-Za-z_]*$/;

        if (!quotedPattern.test(row.field_name)) {
          // 如果未被引号包裹
          if (!validFieldPattern.test(row.field_name)) {
            // 且不符合字段名称的合法性
            row.field_name = `"${row.field_name}"`; // 则添加引号
          }
        }
      },
    },
  };
</script>

<style lang="scss" scoped>
@use '@/shared/styles/mixins/clearfix' as *;
  @use '@/shared/styles/mixins/overflow-tips.scss' as *;
  /* stylelint-disable no-descending-specificity */
  .field-table-container {
    position: relative;
    display: flex;

    .field-method-head {
      position: absolute;
      top: -30px;
      right: 0;
    }

    :deep(.add-field-table .overflow-tips-field-name) {
      display: flex;
      gap: var(--bklog-space-4);
      align-items: center;
      min-width: 0;
      min-height: var(--bklog-table-header-medium);
      padding-inline: var(--bklog-space-16);
      background-color: var(--bklog-standard-control-surface-disabled, var(--td-bg-color-secondarycontainer));

      > span:last-child {
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }

      .ext-btn {
        flex: none;
        font-size: var(--bklog-space-16);
      }
    }

    :deep(.field-type-control) {
      display: flex;
      gap: var(--bklog-space-4);
      align-items: center;

      .field-type-select {
        flex: 1;
        min-width: 0;
      }

      .field-name-error-icon {
        flex: none;
      }
    }

    :deep(.field-name-error-icon) {
      color: var(--td-error-color);
      font-size: var(--bklog-space-16);
    }

    :deep(.add-field-table .participle-form-item.disable-background) {
      background-color: var(--bklog-standard-control-surface-disabled, var(--td-bg-color-component-disabled));
    }

    :deep(.field-table.add-field-table) {
      .bk-table-body {
        .cell {
          display: contents;
          height: 100%;

          /* stylelint-disable-next-line declaration-no-important */
          padding: 0 !important;
          .participle-form-item {
            .ext-btn {
              cursor: pointer;
              font-size: 18px;
              position: absolute;
              z-index: var(--bklog-z-nav);
              bottom: 14px;
            }
            .rotate {
              transform: rotate(-90deg);
            }
            .t-input__inner[disabled] {
              border-color: transparent !important;
            }
            .bk-form-content {
              display: flex;
              align-items: center;
            }
          }
          .participle-field-name-input {
            width: 50%;
            border-right: 1px solid rgb(223, 224, 229);
          }
          .participle-icon {
            font-size: 18px;
            left: 42%;
            width: 10%;
            background-color: white;
            position: absolute;
            z-index: var(--bklog-z-nav);
          }
          .participle-icon-color {
            background-color: rgb(250, 251, 253) !important;
          }
          .participle-alias-name-input {
            width: 50%;
            .t-input__inner {
              padding-left: 15px;
            }
          }
          .participle-field-name-input-pl5 {
            input {
              padding-left: 15px;
            }
          }
          .red-icon {
            color: #ea3636;
          }
          .tooltips-icon2 {
            cursor: pointer;
            font-size: 16px;
            &:hover {
              color: #ea3636;
            }
          }
          .tooltips-btn {
            position: absolute;
            right: 5px;
            background: #ea3636;
            border-radius: 2px;
          }
          .participle-popconfirm-btn {
            position: absolute;
            top: 10px;
            right: 8px;
          }
        }
      }

      .t-input__inner {
        height: 50px;
        border: 1px solid transparent;
      }

      .participle-disabled-input {
        .t-input__inner[disabled] {
          /* stylelint-disable-next-line declaration-no-important */
          border-color: transparent !important;
        }
      }

      .bk-select {
        height: 50px;
        border: 1px solid transparent;

        .bk-select-name {
          height: 50px;
          padding: 7px 38px 0 13px;
        }

        .bk-select-angle {
          top: 12px;
        }

        &.is-default-trigger.is-unselected:before {
          top: 8px;
        }
      }

      .participle-select-icon {
        font-size: 20px;
        font-weight: 500;
        color: var(--bk-text-caption);
      }
    }

    .field-table {
      .bk-table-body {
        .cell {
          padding-right: 5px;
          padding-left: 5px;
        }
      }

      .bk-label {
        display: none;
      }

      .render-header {
        display: flex;
        align-items: center;
        height: 100%;

        span:nth-child(2) {
          color: var(--bk-text-caption);
        }

        .render-Participle {
          display: inline-block;
          width: 100%;
          text-align: center;
        }

        span:nth-child(3) {
          display: flex;
          align-items: center;
          justify-content: center;
          width: 14px;
          height: 14px;
          margin-top: 2px;
          font-size: 14px;
          outline: none;
        }
      }

      .bk-table-empty-text {
        padding: 12px 0;
      }

      .bk-table-empty-block {
        min-height: 32px;
      }

      .empty-text {
        color: var(--bk-text-caption);
      }

      .participle-popconfirm {
        width: 100%;

        :deep(.bk-tooltip-ref) {
          width: 100%;
        }

        .participle-cell-wrap {
          display: flex;
          align-items: center;
          margin-left: 10px;
          .participle_content {
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
          }
        }
      }
      :deep(thead tr th:first-child .cell) {
        padding-left: 15px;
      }

      :deep(tbody tr td:first-child .t-input__inner) {
        padding-left: 15px;
      }
    }

    .preview-panel-left {
      flex: 1;
    }

    .preview-panel-right {
      width: 335px;
      font-size: 12px;
      color: var(--bk-text-disabled);
      background: var(--bk-text-body);
      border-bottom: 1px solid #72757d;
      border-radius: 0 2px 2px 0;

      .preview-item {
        height: 43px;
        padding: 0 10px;
        overflow: hidden;
        line-height: 43px;
        text-overflow: ellipsis;
        white-space: nowrap;
        border-top: 1px solid #72757d;

        &:first-child {
          height: 43px;
          border-top: 1px solid transparent;
        }
      }

      &.is-editable .preview-title {
        height: var(--bklog-table-header-medium);
        line-height: var(--bklog-table-header-medium);
      }

      &.is-editable .preview-item:not(.preview-title) {
        height: 51px;
        line-height: 51px;
      }

      .preview-skeleton-row {
        display: grid;
        align-items: center;
      }

      .preview-title {
        color: var(--bk-text-reverse);
      }
    }

    .bk-table {
      .table-link {
        cursor: pointer;
      }
      .bklog-eye {
        font-size: 16px;
        color: var(--bklog-brand-primary);
      }
      .bklog-eye-slash {
        font-size: 16px;
        color: var(--bklog-brand-primary);
      }
      .bklog-log-delete {
        font-size: 17px;
        color: #ea3636;
      }
    }

    .field-date {
      display: inline-block;
      padding: 0 10px;
      font-size: 14px;
      outline: none;

      &:hover {
        color: var(--bklog-brand-primary);
        cursor: pointer;
      }

      &.field-date-active {
        color: var(--bklog-brand-primary);

        .icon-date-picker {
          color: var(--bklog-brand-primary);
        }
      }

      &.field-date-disable {
        color: var(--bk-border-strong);
        cursor: not-allowed;
      }
    }

    .icon-date-picker {
      color: var(--bk-text-caption);

      &.active {
        color: var(--bklog-brand-primary);
      }
    }
    .source-box {
      height: 100%;
      padding-top: 10px;
      background-color: rgb(250, 251, 253);
      .source-built {
        background: #f0f1f5;
        border-radius: 2px;
        font-size: 12px;
        color: var(--bk-text-body);
        padding: 4px 6px;
      }
      .source-add {
        background: #daf6e5;
        border-radius: 2px;
        font-size: 12px;
        color: #299e56;
        padding: 4px 6px;
      }
      .source-debug {
        background: #e1ecff;
        border-radius: 2px;
        font-size: 12px;
        color: var(--bklog-brand-primary);
        padding: 4px 6px;
      }
    }
  }
  .popconfirm-content {
    .participle-popconfirm-btn-input {
      margin: 5px 0;
    }
  }
  .field-date-dialog {
    .prompt {
      padding: 6px 7px;
      margin-bottom: 20px;
      font-size: 12px;
      color: var(--bk-text-body);
      background: #f6f6f6;

      span {
        font-weight: 600;
        color: var(--bk-text-strong);
      }
    }

    .bk-label {
      text-align: left;
    }
  }

  .field-dropdown-list {
    padding: 7px 0;
    margin: -7px -14px;

    .dropdown-item {
      padding: 0 10px;
      font-size: 12px;
      line-height: 32px;
      color: var(--bk-text-body);
      cursor: pointer;

      &:hover {
        color: var(--bklog-brand-primary);
        background: #e1ecff;
      }
    }
  }

  .header {
    /* stylelint-disable-next-line declaration-no-important */
    white-space: normal !important;
  }

  .participle-form {
    margin-right: 10px;

    .t-input__wrap {
      width: 200px;
    }

    .bk-form-item {
      margin-top: 5px;

      .bk-label {
        padding: 0 13px 0 0;
      }
    }

    .participle-btn {
      padding: 0 8px;
      font-size: 12px;
    }
  }
</style>
