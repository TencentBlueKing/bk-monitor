<template>
  <div
    v-loading="{ loading: isExtracting }"
    class="field-table-container"
  >
    <div
      v-if="tableType === 'indexLog'"
      class="field-header"
    >
      <div
        class="field-add-btn"
        @click="batchAddField"
      >
        {{ $t('前往清洗') }}<span class="bklog-icon bklog-jump"></span>
      </div>
      <div style="display: flex; align-items: center">
        <t-checkbox
          v-model:checked="builtFieldVisible"
          class="visible-built-btn"
          size="small"
          theme="primary"
        >
          {{ $t('显示内置字段') }}
        </t-checkbox>

        <t-input
          v-model="keyword"
          style="width: 220px"
          class="field-header-search"
          :placeholder="$t('请输入字段名/别名')"
          clearable
        >
          <template #suffix>
            <i class="bk-icon icon-search"></i>
          </template>
        </t-input>
      </div>
    </div>
    <div>
      <t-form
        required-mark-position="right"
        ref="fieldsForm"
        :label-width="0"
        :data="formData"
      >
        <t-table
          ref="fieldsTable"
          :data="changeTableList"
          row-key="field_index"
          :bordered="true"
          :expand-row-keys="expandRowKeys"
          :class="['bklog-legacy-table', 'field-table add-field-table']"
          :size="'small'"
          :hover="true"
          :columns="[
            { colKey: 'column-1', title: tableTitle(renderHeaderFieldName, ''), width: '250' },
            { colKey: 'column-2', title: tableTitle(renderHeaderDataType, ''), width: '160', align: 'center' },
            { colKey: 'column-3', title: tableTitle(renderHeaderParticipleName, ''), width: '200', align: 'left' },
          ]"
        >
          <template #column-1="props">
                <div
                  v-if="!props.row.is_edit"
                  v-log-overflow-tips
                  class="field-name-overflow-tips"
                >
                  <span
                    v-if="props.row.children?.length && !props.row.expand"
                    class="ext-btn rotate bklog-icon bklog-arrow-down-filled"
                    @click="expandObject(props.row, true)"
                  >
                  </span>
                  <span
                    v-if="props.row.children?.length && props.row.expand"
                    class="ext-btn bklog-icon bklog-arrow-down-filled"
                    @click="expandObject(props.row, false)"
                  >
                  </span>

                  <!-- 如果为内置字段且有alias_name则优先展示alias_name -->
                  <div
                    v-if="aliasShow(props.row)"
                    v-log-tooltip.top="$t('字段名不支持快速修改')"
                    class="field-name"
                  >
                    <span
                      v-if="props.row.is_objectKey"
                      class="bklog-icon bklog-subnode"
                    ></span>
                    {{ props.row.field_name }}
                  </div>
                  <div
                    v-else-if="props.row.is_built_in && props.row.alias_name"
                    v-log-tooltip.top="$t('字段名不支持快速修改')"
                    class="field-name"
                  >
                    {{ props.row.alias_name }}
                  </div>
                  <div
                    v-else
                    class="field-name-box"
                  >
                    <div class="alias-name">{{ props.row.field_name }}</div>
                    <div
                      class="participle-icon"
                      :class="getFieldEditDisabled(props.row) ? 'participle-icon-color' : ''"
                    >
                      <i
                        style="margin: 0 10px; color: #3a84ff"
                        class="bk-icon bklog-icon bklog-yingshe"
                      ></i>
                    </div>
                    <div
                      v-if="isPreviewMode || props.row.is_built_in"
                      class="alias-name"
                    >
                      {{ props.row.alias_name }}
                    </div>
                    <t-input
                      v-else
                      v-model.trim="props.row.alias_name"
                      class="alias-name"
                      :status="props.row.fieldErr ? 'error' : 'default'"
                      @focus="editingAliasRow = props.row"
                      @blur="handleAliasBlur(props.row)"
                    ></t-input>
                    <template v-if="!isPreviewMode && props.row.fieldErr">
                      <i
                        v-log-tooltip.top="props.row.fieldErr"
                        style="right: 8px"
                        class="bk-icon icon-exclamation-circle-shape tooltips-icon"
                      >
                      </i>
                    </template>
                  </div>
                </div>
                <t-form-item :required-mark="false"
                  v-else
                  :class="{ 'is-required is-error': props.row.fieldErr }"
                >
                  <t-input
                    :ref="`fieldName-${props.row.field_index}`"
                    v-model.trim="props.row.field_name"
                    class="field-name-input participle-disabled-input"
                    :status="props.row.fieldErr ? 'error' : 'default'"
                    :disabled="getFieldEditDisabled(props.row)"
                    @blur="checkFieldNameItem(props.row)"
                  ></t-input>
                  <template v-if="props.row.fieldErr">
                    <i
                      v-log-tooltip.top="props.row.fieldErr"
                      style="right: 8px"
                      class="bk-icon icon-exclamation-circle-shape tooltips-icon"
                    >
                    </i>
                  </template>
                </t-form-item>
              </template>
          <template #column-2="props">
                <div
                  v-if="!props.row.is_edit"
                  v-log-overflow-tips
                  class="overflow-tips"
                >
                  <span v-log-tooltip.top="$t('字段类型不支持快速修改')">{{ props.row.field_type }}</span>
                </div>
                <t-form-item :required-mark="false"
                  v-else
                  :class="{ 'is-required is-error': props.row.typeErr }"
                >
                  <t-select
                    :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
                    v-model:value="props.row.field_type"
                    :clearable="false"
                    :status="props.row.typeErr ? 'error' : 'default'"
                    :disabled="props.row.is_delete || isSetDisabled"
                    @change="
                      value => {
                        fieldTypeSelect(value, props.row, props.rowIndex);
                      }
                    "
                  >
                    <t-option
                      v-for="option in globalsData.field_data_type"
                      :value="option.id"
                      :key="option.id"
                      :disabled="isTypeDisabled(props.row, option)"
                      :label="String(option.name ?? option.id ?? '')"
                    >
                    </t-option>
                  </t-select>
                  <template v-if="props.row.typeErr">
                    <i
                      v-log-tooltip.top="$t('必填项')"
                      style="right: 8px"
                      class="bk-icon icon-exclamation-circle-shape tooltips-icon"
                    ></i>
                  </template>
                </t-form-item>
              </template>
          <template #column-3="props">
                <!-- 预览模式-->
                <template
                  v-if="(isPreviewMode && !props.row.is_edit) || (tableType === 'indexLog' && props.row.is_built_in)"
                >
                  <div
                    v-if="props.row.is_analyzed"
                    style="width: 85%"
                  >
                    <div>
                      {{ props.row.participleState === 'custom' ? props.row.tokenize_on_chars : $t('自然语言分词') }}
                    </div>
                    <div>{{ $t('大小写敏感') }}: {{ props.row.is_case_sensitive ? $t('是') : $t('否') }}</div>
                  </div>
                  <div
                    v-else-if="props.row.is_built_in"
                    v-log-tooltip.top="$t('内置字段不支持快速修改')"
                    style="width: 85%"
                  >
                    {{ $t('不分词') }}
                  </div>
                  <div
                    v-else
                    style="width: 85%"
                  >
                    {{ $t('不分词') }}
                  </div>
                </template>
                <template v-else>
                  <div v-if="props.row.field_type === 'string'">
                    <BklogPopover
                      v-if="isTemplateBound"
                      :ref="`templateBoundPopover-${props.rowIndex}`"
                      class="participle-template-bound-popover"
                      :options="templateBoundPopoverOptions"
                      trigger="hover"
                    >
                      <template #content>
                        <div class="template-bound-tip-content">
                          <span>{{ $t('当前清洗配置处于模版绑定状态，无法修改采集配置。如需修改，请点击') }}</span>
                          <span
                            class="template-unbind-link"
                            @click.stop="handleTemplateUnbind(props.rowIndex)"
                          >
                            {{ $t('解除绑定') }}
                          </span>
                        </div>
                      </template>
                      <div
                        aria-disabled="true"
                        class="participle-cell-wrap is-template-bound"
                      >
                        <div
                          v-if="props.row.is_analyzed"
                          style="width: 85%"
                        >
                          <div>
                            {{
                              props.row.participleState === 'custom' ? props.row.tokenize_on_chars : $t('自然语言分词')
                            }}
                          </div>
                          <div>{{ $t('大小写敏感') }}: {{ props.row.is_case_sensitive ? $t('是') : $t('否') }}</div>
                        </div>
                        <div
                          v-else
                          style="width: 85%"
                        >
                          {{ $t('不分词') }}
                        </div>
                        <div class="participle-select-icon bk-icon icon-angle-down"></div>
                      </div>
                    </BklogPopover>
                    <t-popconfirm
                      v-else
                      class="participle-popconfirm"
                      :icon="() => []"
                      :popup-props="{ overlayInnerClassName: 'index-participle-popconfirm' }"
                      placement="top"
                      theme="warning"
                      :confirm-btn="$t('确定', {}, { locale: 'zh-cn' })"
                      :cancel-btn="$t('取消', {}, { locale: 'zh-cn' })"
                      @confirm="handleConfirmParticiple(props.row, props.rowIndex)"
                    >
                      <template #content>
                        <div>
                          <div>
                            <t-form
                              required-mark-position="right"
                              class="participle-form"
                              :label-width="95"
                              :data="formData"
                            >
                              <t-form-item :required-mark="false"
                                :label="$t('分词')"
                                :name="'source_name'"
                              >
                                <t-switch
                                  v-model:value="currentIsAnalyzed"
                                  :disabled="getCustomizeDisabled(props.row, 'analyzed')"

                                  @change="() => handelChangeAnalyzed()"
                                ></t-switch>
                              </t-form-item>
                              <t-form-item :required-mark="false"
                                class="participle-mode-form-item"
                                :label="$t('分词符')"
                                :name="'participle'"
                              >
                                <div class="bk-button-group" data-bklog-button-group="connected">
                                  <t-button
                                    v-for="option in participleList"
                                    :key="option.id"
                                    class="participle-btn"
                                    theme="default"
                                    :aria-pressed="currentParticipleState === option.id"
                                    :data-test-id="`fieldExtractionBox_button_filterMethod${option.id}`"
                                    :disabled="getCustomizeDisabled(props.row)"
                                    @click="handleChangeParticipleState(option.id, props.rowIndex)"
                                  >
                                    {{ option.name }}
                                  </t-button>
                                </div>
                                <t-input
                                  v-if="currentParticipleState === 'custom'"
                                  v-model:value="currentTokenizeOnChars"
                                  style="margin-top: 10px"
                                  :disabled="getCustomizeDisabled(props.row)"
                                >
                                </t-input>
                              </t-form-item>
                              <t-form-item :required-mark="false"
                                :label="$t('大小写敏感')"
                                :name="'is_case_sensitive'"
                              >
                                <t-switch
                                  v-model:value="currentIsCaseSensitive"
                                  :disabled="getCustomizeDisabled(props.row)"

                                ></t-switch>
                              </t-form-item>
                            </t-form>
                          </div>
                        </div>
                      </template>
                      <div
                        class="participle-cell-wrap"
                        @click="handlePopover(props.row, props.rowIndex)"
                      >
                        <div
                          v-if="props.row.is_analyzed"
                          style="width: 85%"
                        >
                          <div>
                            {{
                              props.row.participleState === 'custom' ? props.row.tokenize_on_chars : $t('自然语言分词')
                            }}
                          </div>
                          <div>{{ $t('大小写敏感') }}: {{ props.row.is_case_sensitive ? $t('是') : $t('否') }}</div>
                        </div>
                        <div
                          v-else
                          style="width: 85%"
                        >
                          {{ $t('不分词') }}
                        </div>
                        <div class="participle-select-icon bk-icon icon-angle-down"></div>
                      </div>
                    </t-popconfirm>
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
          <div
              slot="empty"
              class="empty-text"
            >
              {{ $t('暂无数据') }}
            </div>
          <template #empty>{{ $t('暂无内容') }}</template>
        </t-table>
      </t-form>
    </div>
  </div>
</template>
<script>
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { tableTitle } from '@/shared/ui/table/table-state';

import { mapState as mapPiniaState } from 'pinia';
import { useCollectionStore } from '@/app/state/domains/collection-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import {cloneReactiveData} from '@/shared/lib/clone-reactive-data';

  import { isFieldTypeDisabled, judgeNumber } from '@/shared/lib/util';
  import BklogPopover from '@/shared/ui/bklog-popover/index';

  export default {
  emits: ["handle-table-data","handleTableData","reset","unbind-template","unbindTemplate","handle-keep-log","handleKeepLog","handle-keep-field","handleKeepField"],

    name: 'SettingTable',
    components: {
      BklogPopover,
    },
    props: {
      isEditJson: {
        type: Boolean,
        default: undefined,
      },
      isPreviewMode: {
        type: Boolean,
        default: true,
      },
      // 分为原始日志表格和索引日志表格
      tableType: {
        type: String,
        default: 'originLog',
      },
      extractMethod: {
        type: String,
        default: 'bk_log_json',
      },
      // jsonText: {
      //     type: Array
      // },
      fields: {
        type: Array,
        default: () => [],
      },
      builtFields: {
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
      selectEtlConfig: {
        type: String,
        default: 'bk_log_json',
      },
      isSetDisabled: {
        type: Boolean,
        default: false,
      },
      isTemplateBound: {
        type: Boolean,
        default: false,
      },
      collectorConfigId: {
        type: [Number, String],
        default: '',
      },
    },
    data() {
      return {
        isReset: false,
        dialogDate: false,
        templateBoundPopoverOptions: {
          placement: 'top',
          theme: 'dark',
          appendTo: document.body,
          offset: [0, 8],
        },
        curRow: {},
        formData: {
          tableList: [],
        },
        // timeCheckResult: false,
        checkLoading: false,
        retainOriginalText: true, // 保留原始日志
        currentIsAnalyzed: false,
        currentParticipleState: '',
        currentTokenizeOnChars: '',
        currentIsCaseSensitive: false,
        builtFieldVisible: false,
        keyword: '',
        editingAliasRow: null,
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
          query_alias: [
            // 目前组件不能拿到其他字段的值，不能通过validator进行验证
            // {
            //     validator: this.checkAliasName,
            //     trigger: 'blur'
            // }
            {
              max: 50,
              trigger: 'blur',
            },
            {
              regex: /^[A-Za-z0-9_]+$/,
              trigger: 'blur',
            },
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
        expandRowKeys: [],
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
      tableList() {
        return this.formData.tableList;
      },
      tableAllList() {
        return [...this.tableList, ...this.builtFields];
      },
      changeTableList() {
        const currentTableList = this.builtFieldVisible ? this.tableAllList : this.tableList;
        const query = this.keyword?.toLowerCase();
        const matches = row =>
          !query ||
          row === this.editingAliasRow ||
          [row.field_name, row.alias_name, row.query_alias].some(name => name?.toLowerCase().includes(query));
        const rows = [];
        for (const row of currentTableList) {
          const matched = matches(row);
          if (matched) rows.push(row);
          if (row.expand && row.children?.length) {
            rows.push(...(matched ? row.children : row.children.filter(matches)));
          }
        }
        return rows;
      },
      getParticipleWidth() {
        return useApplicationStore().isEnLanguage ? '65' : '50';
      },
    },
    watch: {
      fields: {
        deep: true,
        handler() {
          this.reset();
        },
      },
    },
    async mounted() {
      this.reset();
      this.$emit('handle-table-data', this.changeTableList);
      this.addObject();
    },
    methods: {
    tableTitle,
      reset() {
        this.editingAliasRow = null;
        const arr = [];
        const copyFields = cloneReactiveData(this.fields); // option指向地址bug
        const errTemp = {
          fieldErr: '',
          typeErr: false,
          aliasErr: '',
        };
        if (this.extractMethod !== 'bk_log_json') {
          errTemp.aliasErr = false;
        }
        copyFields.reduce((list, item) => {
          // 采集路径分割正则不展示
          if (item.option?.metadata_type !== 'path') {
            list.push(Object.assign({}, errTemp, item));
          }
          return list;
        }, arr);
        arr.forEach(item => (item.previous_type = item.field_type));

        if (this.isEditJson === false && !this.isTempField) {
          // 新建JSON时，类型如果不是数字，则默认为字符串
          arr.forEach(item => {
            if (typeof item.value !== 'number') {
              item.field_type = 'string';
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
      batchAddField() {
        const indexSetList = useRetrieveStore().flatIndexSetList;
        const indexSetId = this.$route.params?.indexId;
        const currentIndexSet = indexSetList.find(item => `${item.index_set_id}` === indexSetId);

        if (!this.collectorConfigId) return;
        const newURL = this.$router.resolve({
          name: 'clean-edit',
          params: {
            collectorId: this.collectorConfigId,
          },
          query: {
            spaceUid: currentIndexSet?.space_uid,
          },
        });
        window.open(newURL.href, '_blank', 'noopener,noreferrer');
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
            showConfirmation({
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
      handleTemplateUnbind(index) {
        const popoverRef = this.$refs[`templateBoundPopover-${index}`];
        const popover = Array.isArray(popoverRef) ? popoverRef[0] : popoverRef;
        popover?.hide();
        setTimeout(() => this.$emit('unbind-template'), 0);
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
      judgeNumber,
      async appendField(field) {
        this.keyword = '';
        let maxIndex = 0;
        for (const row of this.tableAllList) {
          maxIndex = Math.max(maxIndex, Number(row.field_index) || 0);
          for (const child of row.children ?? []) {
            maxIndex = Math.max(maxIndex, Number(child.field_index) || 0);
          }
        }
        const fieldIndex = maxIndex + 1;
        this.tableList.push({ ...field, field_index: fieldIndex, fieldErr: '', aliasErr: '', typeErr: false });
        await this.$nextTick();
        const input = this.$refs[`fieldName-${fieldIndex}`];
        input?.$el?.scrollIntoView?.({ block: 'nearest' });
        input?.focus?.();
      },
      getData() {
        // 搜索、内置字段开关和子行展开只影响展示，不改变编辑快照或提交范围。
        const data = cloneReactiveData(this.tableList);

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
        });
        return data;
      },
      getAllData() {
        const data = cloneReactiveData(this.tableAllList);
        // 子行只在展示时展开，原始列表始终只包含父行。
        data.forEach(field => {
          if (field.children?.length) data.push(...field.children);
        });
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
        row.typeErr = row.is_delete ? false : !row.field_type;
        return !row.typeErr;
      },
      checkType() {
        return new Promise((resolve, reject) => {
          try {
            let result = true;
            this.formData.tableList.forEach(row => {
              if (!this.checkTypeItem(row)) {
                this.revealInvalidField(row);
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
        const {
          field_name: fieldName,
          is_delete: isDelete,
          field_index,
          is_built_in: isBuiltIn,
          alias_name: aliasName,
        } = row;
        let result = '';
        if (!isDelete && !isBuiltIn && !aliasName) {
          if (!fieldName) {
            result = this.$t('必填项');
          } else if (this.extractMethod !== 'bk_log_json' && !/^(?!_)(?!.*?_$)^[A-Za-z0-9_]+$/gi.test(fieldName)) {
            result = this.$t('只能包含a-z、A-Z、0-9和_，且不能以_开头和结尾');
          } else if (
            this.extractMethod !== 'bk_log_json' &&
            this.globalsData.field_built_in.find(item => item.id === fieldName.toLocaleLowerCase())
          ) {
            result =
              this.extractMethod === 'bk_log_regexp'
                ? this.$t('字段名与系统字段重复，必须修改正则表达式')
                : this.$t('字段名与系统内置字段重复');
          } else if (this.extractMethod === 'bk_log_delimiter' || this.selectEtlConfig === 'bk_log_json') {
            result = this.filedNameIsConflict(field_index, fieldName) ? this.$t('字段名称冲突, 请调整') : '';
          } else {
            result = '';
          }
        } else {
          result = '';
        }
        row.fieldErr = result;
        this.$emit('handle-table-data', this.changeTableList);
        return result;
      },
      checkFieldName() {
        return new Promise((resolve, reject) => {
          try {
            let result = true;
            this.formData.tableList.forEach(row => {
              // 如果有重命名，不判断字段名，判断重命名，如果为内置字段不判断
              if (!row.is_built_in) {
                const isValid = row.alias_name ? this.checkAliasNameItem(row) : !this.checkFieldNameItem(row);
                if (!isValid) {
                  this.revealInvalidField(row);
                  result = false;
                }
              }
            });
            if (result) {
              resolve();
            } else {
              console.warn('FieldName校验错误');
              reject(result);
            }
          } catch (err) {
            console.warn('FieldName校验错误');
            reject(err);
          }
        });
      },
      handleAliasBlur(row) {
        this.editingAliasRow = null;
        if (!this.checkAliasNameItem(row)) this.revealInvalidField(row);
      },
      revealInvalidField(row) {
        if (this.keyword && !this.changeTableList.includes(row)) this.keyword = '';
      },
      checkAliasNameItem(row) {
        const { field_name: fieldName, alias_name: aliasName, is_delete: isDelete } = row;
        if (isDelete) {
          return true;
        }
        if (aliasName) {
          // 设置了重命名
          if (!/^[A-Za-z0-9_]+$/g.test(aliasName)) {
            row.fieldErr = this.$t('重命名只能包含a-z、A-Z、0-9和_');
            return false;
          }
          if (aliasName === fieldName) {
            row.fieldErr = this.$t('重命名与字段名重复');
            return false;
          }
          if (
            this.globalsData.field_built_in.find(item => item.id === aliasName.toLocaleLowerCase()) &&
            this.tableType !== 'originLog'
          ) {
            row.fieldErr = this.$t('重命名不能与内置字段名相同');
            return false;
          }
        }

        row.fieldErr = '';
        return true;
      },
      validateFieldTable() {
        return [this.checkFieldName(), this.checkType()];
      },
      // visibleHandle() {
      //   if (this.isSettingDisable) return;
      // },
      handleKeepLog(value) {
        this.$emit('handle-keep-log', value);
      },
      handleKeepField(value) {
        this.$emit('handle-keep-field', value);
      },
      renderHeaderFieldName(h) {
        return h(
          'div',
          {
            class: 'render-header',
          },
          [h('span', { directives: [{ name: 'log-overflow-tips' }], class: 'title-overflow' }, [this.$t('字段名')])],
        );
      },
      renderHeaderDataType(h) {
        return h(
          'div',
          {
            class: 'render-header',
          },
          [h('span', { directives: [{ name: 'log-overflow-tips' }], class: 'title-overflow' }, [this.$t('数据类型')])],
        );
      },
      renderHeaderParticipleName(h) {
        return h(
          'span',
          {
            class: 'render-header decoration-header-cell',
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
      filedNameIsConflict(fieldIndex, fieldName) {
        const otherFieldNameList = this.formData.tableList.filter(item => item.field_index !== fieldIndex);
        return otherFieldNameList.some(item => item.field_name === fieldName);
      },
      /** 当前字段是否禁用 */
      getFieldEditDisabled(row) {
        if (row?.is_delete) return true;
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
        if (type === 'analyzed') {
          // 原始日志表格分词禁用
          if (this.tableType === 'originLog') {
            atLastAnalyzed = false;
          } else {
            atLastAnalyzed = true;
          }
        }
        return (
          (this.isPreviewMode && !row.is_edit) ||
          isDelete ||
          fieldType !== 'string' ||
          !atLastAnalyzed ||
          this.isSetDisabled
        );
      },
      // isShowFieldDateIcon(row) {
      //   return ['string', 'int', 'long'].includes(row.field_type);
      // },
      expandObject(row, show) {
        row.expand = show;
      },
      addObject() {
        const fieldsObjectData = cloneReactiveData(
          useApplicationStore().rawFieldList.filter(item => item.field_name.includes('.')),
        );
        fieldsObjectData.forEach(item => {
          const name = item.field_name?.split('.')[0].replace(/^_+|_+$/g, '');
          item.is_objectKey = true;
          this.tableAllList.forEach(builtField => {
            if (builtField.field_type === 'object' && name === builtField.field_name?.split('.')[0]) {
              if (!Array.isArray(builtField.children)) {
                builtField.children = [];
                builtField.expand = false;
              }
              builtField.children.push(item);
            }
          });
        });
      },
      aliasShow(row) {
        if (row.is_built_in) {
          return true;
        }
        return !row.alias_name && row !== this.editingAliasRow;
      },
      validateInput(row) {
        if (!row.field_name) {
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
    margin-top: 10px;

    .field-header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 10px;

      .field-add-btn {
        font-size: 12px;
        color: #3a84ff;
        cursor: pointer;
      }

      .visible-built-btn {
        margin-right: 20px;
      }
    }

    .field-table.add-field-table {
      :deep(td) {
        height: 46px;
        padding-top: 0;
        padding-bottom: 0;
      }

      .field-name-overflow-tips {
        display: flex;
        align-items: center;

        .field-name-box {
          display: grid;
          grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
          align-items: center;
          width: 100%;

          .alias-name {
            min-width: 0;
            overflow: hidden;
            text-overflow: ellipsis;
            white-space: nowrap;
          }
        }

        .ext-btn {
          font-size: 18px;
          cursor: pointer;

          &.rotate {
            transform: rotate(-90deg);
          }
        }
      }

      .field-name-box,
      :deep(.t-form__controls-content) {
        position: relative;

        &:has(.tooltips-icon) {
          padding-right: var(--bklog-space-24);
        }
      }

      .tooltips-icon {
        position: absolute;
        top: 50%;
        font-size: var(--bklog-font-large);
        color: var(--bklog-status-error);
        cursor: pointer;
        transform: translateY(-50%);
      }

      :deep(.bk-table-body) {
        .cell {
          display: contents;
          height: 100%;
          padding: 0;

          .tooltips-icon {
            top: 24px;
          }

          .overflow-tips {
            padding: 10px 15px;
          }

          .field-name-overflow-tips {
            .ext-btn {
              position: absolute;
              left: 0;
              font-size: 18px;
              cursor: pointer;
            }

            .bklog-subnode {
              font-size: 16px;
            }

            .rotate {
              transform: rotate(-90deg);
            }

            .field-name {
              margin: 15px 10px 15px 15px;
            }

            .field-name-box {
              display: flex;
              align-items: center;
              height: 100%;

              .alias-name {
                width: 50%;
                padding-left: 15px;
              }

              .participle-icon {
                position: absolute;
                left: 40%;
                z-index: var(--bklog-z-dropdown);
                width: 10%;
                font-size: 18px;
              }

              .participle-icon-color {
                background-color: rgb(250, 251, 253);
              }

              .tooltips-icon {
                position: absolute;
                z-index: var(--bklog-z-page);
                font-size: 16px;
                color: #ea3636;
                cursor: pointer;
              }
            }
          }
        }
      }

      :deep(.t-input__inner) {
        height: 60px;
        border: 1px solid transparent;
      }

      :deep(.participle-disabled-input) {
        .t-input__inner[disabled] {
          border-color: transparent;
        }
      }

      :deep(.bk-select) {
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
          left: 30px;
        }
      }

      :deep(.is-center) {
        .bk-select {
          .bk-select-name {
            height: 50px;
            padding: 7px 24px 0 24px;
          }
        }
      }

      .participle-select-icon {
        font-size: 20px;
        font-weight: 500;
        color: #979ba5;
      }
    }

    .field-table {
      .bk-table-body {
        .cell {
          padding-right: 15px;
          padding-left: 15px;
        }
      }

      .render-header {
        display: flex;
        align-items: center;
        height: 100%;

        span:nth-child(2) {
          color: #979ba5;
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

        &.decoration-header-cell {
          color: inherit;
          text-decoration: underline;
          text-decoration-style: dashed;
          text-underline-position: under;
        }
      }

      .bk-table-empty-text {
        padding: 12px 0;
      }

      .bk-table-empty-block {
        min-height: 32px;
      }

      .empty-text {
        color: #979ba5;
      }

      .participle-cell-wrap {
        display: flex;
        align-items: center;
      }

      .participle-popconfirm {
        width: 100%;

        .bk-tooltip-ref {
          width: 100%;
        }

        .participle-cell-wrap {
          display: flex;
          align-items: center;
          margin-left: 10px;
        }
      }

      .participle-template-bound-popover {
        width: 100%;

        .participle-cell-wrap {
          display: flex;
          align-items: center;
          margin-left: 10px;

          &.is-template-bound {
            color: #979ba5;
            cursor: not-allowed;

            .participle-select-icon {
              color: #c4c6cc;
            }
          }
        }
      }

      &.bk-table-border th:first-child {
        .cell {
          padding: 0 15px;
        }
      }
    }

    .bk-table .table-link {
      cursor: pointer;
    }

    .icon-date-picker {
      color: #979ba5;

      &.active {
        color: #3a84ff;
      }
    }
  }

  .field-dropdown-list {
    padding: 7px 0;
    margin: -7px -14px;

    .dropdown-item {
      padding: 0 10px;
      font-size: 12px;
      line-height: 32px;
      color: #63656e;
      cursor: pointer;

      &:hover {
        color: #3a84ff;
        background: #e1ecff;
      }
    }
  }

  .header {
    white-space: normal;
  }

  :global(:root .t-popup.t-popconfirm:has(.t-popup__content.index-participle-popconfirm)) {
    inline-size: max-content;
    min-inline-size: min(380px, calc(100vw - 2 * var(--bklog-space-16)));
    max-inline-size: min(450px, calc(100vw - 2 * var(--bklog-space-16)));
  }

  .participle-form.t-form {
    margin-right: 10px;

    :deep(.participle-mode-form-item .t-form__controls-content) {
      display: block;
    }

    .t-input__wrap {
      width: min(200px, 100%);
    }

    :deep(.t-form__item) {
      margin: 5px 0 0;

      .t-form__label {
        padding: 0 13px 0 0;
      }
    }

    .participle-btn {
      padding: 0 8px;
      font-size: var(--bklog-font-body, 12px);
    }
  }

  .template-bound-tip-content {
    width: 260px;
    padding: 2px 0;
    font-size: 12px;
    line-height: 1.6;

    .template-unbind-link {
      margin-left: 4px;
      color: #a2c3fa;
      cursor: pointer;
    }
  }
</style>
