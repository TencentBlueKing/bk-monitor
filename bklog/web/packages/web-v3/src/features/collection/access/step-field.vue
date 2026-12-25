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
  <section
    class="step-field-container"
    data-test-id="addNewCollectionItem_section_fieldExtractionBox"
  >
    <auth-container-page
      v-if="isCleanField && authPageInfo"
      :info="authPageInfo"
    ></auth-container-page>
    <div
      v-else
      v-loading="{ loading: basicLoading, indicator: renderDrawerInlineFormSkeleton }"
      class="step-field"
    >
      <t-alert data-v2-display="alert"
        v-if="!isCleanField && !isTempField && !isSetEdit"
        class="king-alert"
        :theme="'info'"
      >
        <template #message>
          <div class="slot-title-container">
            {{ $t('通过字段清洗，可以格式化日志内容方便检索、告警和分析。') }}
          </div>
        </template>
      </t-alert>
      <t-alert data-v2-display="alert"
        v-if="isSetEdit"
        class="king-alert"
        :theme="'info'"
      >
        <template #message>
          <div class="slot-title-container">
            {{ $t('将过滤后的日志采集上来后，日志检索模块可进行日志内容格式化，方便检索和分析。') }}
          </div>
        </template>
      </t-alert>
      <t-form
        required-mark-position="right"
        ref="validateForm"
        :label-width="labelWidth"
        :data="formData"
        data-test-id="cleaningSetting_form"
      >
        <!-- 清洗设置 -->
        <div data-test-id="cleaningSetting_div_baseMessageBox">
          <div class="step-field-title">{{ $t('清洗设置') }}</div>
          <t-form-item :required-mark="false"
            v-if="isCleanField && !isSetEdit"
            class="en-bk-form"
            :label="$t('采集项')"
          >
            <t-select
              :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
              v-model:value="cleanCollector"
              style="width: 520px"
              :clearable="false"
              :disabled="isEditCleanItem"
              filterable
              @change="handleCollectorChange"
            >
              <t-option
                v-for="option in cleanCollectorList"
                :value="option.collector_config_id"
                :key="option.collector_config_id"
                :label="String(option.collector_config_name ?? option.collector_config_id ?? '')"
              >
                <div
                  v-if="!(option.permission && option.permission[authorityMap.MANAGE_COLLECTION_AUTH])"
                  class="option-slot-container no-authority"
                  @click.stop
                >
                  <span class="text">
                    <span>{{ option.collector_config_name }}</span>
                    <span style="color: var(--bk-text-caption)">（{{ `#${option.collector_config_id}` }}）</span>
                  </span>
                  <span
                    class="apply-text"
                    @click="applyProjectAccess(option)"
                    >{{ $t('申请权限') }}</span
                  >
                </div>
                <div
                  v-else
                  v-log-overflow-tips
                  class="option-slot-container"
                >
                  <span>{{ option.collector_config_name }}</span>
                  <span style="color: var(--bk-text-caption)">（{{ `#${option.collector_config_id}` }}）</span>
                </div>
              </t-option>
            </t-select>
          </t-form-item>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :label="$t('原始日志')"
          >
            <div class="origin-log-config">
              <t-radio-group v-model="formData.etl_params.retain_original_text">
                <t-radio :value="true">
                  <span v-log-tooltip="$t('确认保留原始日志,会存储在log字段. 其他字段提取内容会进行追加')">{{
                    $t('保留')
                  }}</span>
                </t-radio>
                <t-radio :value="false">
                  <span
                    v-log-tooltip="
                      $t('不保留将丢弃原始日志，仅展示清洗后日志。请通过字段清洗，调试并输出您关心的日志。')
                    "
                  >
                    {{ $t('丢弃') }}
                  </span>
                </t-radio>
              </t-radio-group>
              <div
                v-show="formData.etl_params.retain_original_text"
                class="flex-box select-container"
              >
                <div class="flex-box">
                  <div class="select-title">{{ $t('分词符') }}</div>
                  <t-select
                    v-model:value="originParticipleState"
                    class="origin-select-custom"
                    :clearable="false"
                    :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '160px' } }"
                    @change="handleChangeParticipleState"
                  >
                    <t-option
                      v-for="option in participleList"
                      :value="option.id"
                      :key="option.id"
                      :label="String(option.name ?? option.id ?? '')"
                    >
                    </t-option>
                  </t-select>
                </div>
                <t-input
                  v-if="originParticipleState === 'custom'"
                  v-model="formData.etl_params.original_text_tokenize_on_chars"
                  style="width: 170px; margin-left: 8px"
                >
                </t-input>
                <t-checkbox
                  v-model="formData.etl_params.original_text_is_case_sensitive"
                  style="margin-left: 24px"
                >
                  <span>{{ $t('大小写敏感') }}</span>
                </t-checkbox>
              </div>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :label="$t('模式选择')"
          >
            <!-- 模式选择 -->
            <div class="field-step field-method-step">
              <div style="display: flex">
                <span
                  v-if="!isTempField"
                  :class="{
                    'template-text': true,
                    'template-disabled': (isCleanField && !cleanCollector) || isSetDisabled,
                  }"
                  data-test-id="fieldExtractionBox_span_applyTemp"
                  @click="openTemplateDialog(false)"
                >
                  <i
                    v-log-tooltip.top="$t('隐藏')"
                    class="bk-icon bklog-icon bklog-app-store"
                  ></i>
                  {{ $t('应用模版') }}
                </span>
                <span
                  v-if="docUrl"
                  class="template-text documentation button-text"
                  @click="handleGotoLink('logExtract')"
                >
                  <i
                    v-log-tooltip.top="$t('隐藏')"
                    class="bk-icon bklog-icon bklog-help"
                  ></i>
                  {{ $t('说明文档') }}
                </span>
              </div>

              <!-- 选择字段过滤方法 -->
              <div class="field-button-group">
                <div class="bk-button-group" data-bklog-button-group="connected">
                  <t-button
                    v-for="option in globalsData.etl_config"
                    :key="option.id"
                    :aria-pressed="params.etl_config === option.id"
                    :data-test-id="`fieldExtractionBox_button_filterMethod${option.id}`"
                    :disabled="(isCleanField && !cleanCollector) || isSetDisabled"
                    class="bklog-button"
                    @click="handleSelectConfig(option.id)"
                  >
                    {{ option.name }}
                  </t-button>
                </div>
                <template v-if="params.etl_config === 'bk_log_regexp'">
                  <span
                    v-log-tooltip="{ allowHtml: true, placement: 'right', content: '#reg-tip' }"
                    style="margin-left: 10px; color: var(--bk-text-caption); cursor: pointer"
                    class="bklog-icon bklog-info-fill fl"
                  ></span>
                  <div id="reg-tip">
                    <p>{{ $t('正则表达式(golang语法)需要匹配日志全文，如以下DEMO将从日志内容提取请求时间与内容') }}</p>
                    <p>{{ $t(' - 日志内容：[2006-01-02 15:04:05] content') }}</p>
                    <p>{{ $t(' - 表达式：') }}\[(?P&lt;request_time>[^]]+)\] (?P&lt;content>.+)</p>
                  </div>
                </template>
                <!-- 分隔符选择 -->
                <t-select
                  :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
                  v-if="params.etl_config === 'bk_log_delimiter'"
                  v-model:value="params.etl_params.separator"
                  style="width: 120px; margin-left: 10px"
                  :clearable="false"
                  :disabled="isExtracting"
                  data-test-id="fieldExtractionBox_div_selectSeparator"
                >
                  <t-option
                    v-for="option in globalsData.data_delimiter"
                    :value="option.id"
                    :key="option.id"
                    :label="String(option.name ?? option.id ?? '')"
                  >
                  </t-option>
                </t-select>

                <t-button
                  class="fl debug-btn"
                  :disabled="!logOriginal || isExtracting || !showDebugBtn || isSetDisabled"
                  data-test-id="fieldExtractionBox_button_debugging"
                  theme="primary"
                  @click="debugHandler"
                >
                  {{ $t('调试') }}
                </t-button>
                <p
                  v-if="isJsonOrOperator && !formatResult"
                  class="format-error ml10 fl"
                >
                  {{ $t('格式解析失败，可以尝试其他提取方法') }}
                </p>
              </div>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            v-loading="{ loading: logOriginalLoding, indicator: renderCodeSampleSkeleton }"
            class="en-bk-form"
            :label="$t('日志样例')"
            :name="'log_original'"
            :rules="rules.log_original"
          >
            <div
              class="view-log-btn"
              data-test-id="fieldExtractionBox_span_viewReportingLog"
              @click="clickFile"
            >
              {{ $t('查看上报日志') }}
            </div>
            <div class="log-textarea">
              <t-textarea v-model="logOriginal" :autosize="{ minRows: 3, maxRows: 3 }" />
              <t-button
                v-if="refresh"
                :aria-label="$t('刷新')"
                class="log-textarea-refresh"
                shape="square"
                variant="text"
                @click="refreshClick"
              >
                <i class="bk-icon icon-refresh" aria-hidden="true" />
              </t-button>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            v-if="params.etl_config === 'bk_log_regexp'"
            class="en-bk-form"
            :label="$t('正则表达式')"
            :rules="rules.separator_regexp"
            name="etl_params.separator_regexp"
          >
            <!-- 正则表达式输入框 -->
            <div class="field-method-regex">
              <div class="textarea-wrapper">
                <pre class="mimic-textarea">
                {{ params.etl_params.separator_regexp }}
                </pre>
                <t-textarea
                  v-model="params.etl_params.separator_regexp"
                  class="regex-textarea"
                  :placeholder="defaultRegex"
                  data-test-id="fieldExtractionBox_input_regular"
                >
                </t-textarea>
              </div>
              <p
                v-if="!isJsonOrOperator && !formatResult"
                class="format-error"
              >
                {{ $t('格式解析失败，可以尝试其他提取方法') }}
              </p>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :label="$t('字段列表')"
          >
            <!-- <div
              v-if="!isTempField"
              :class="{ 'view-log-btn': true, disabled: !hasFields }"
              @click.stop="viewStandard"
            >
              {{ $t('查看内置字段') }}
            </div> -->
            <div
              :style="isClearTemplate ? { 'margin-top': '10px' } : ''"
              class="field-method-result"
            >
              <field-table
                ref="fieldTable"
                :key="renderKey"
                :deleted-visible="deletedVisible"
                :extract-method="formData.etl_config"
                :fields="formData.fields"
                :is-edit-json="isUnmodifiable"
                :is-extracting="isExtracting"
                :is-set-disabled="isSetDisabled"
                :is-temp-field="isTempField"
                :original-text-tokenize-on-chars="defaultParticipleStr"
                :built-field-show="builtFieldShow"
                :select-etl-config="params.etl_config"
                @delete-visible="visibleHandle"
                @delete-field="deleteField"
                @handle-table-data="handleTableData"
                @handle-built-field="handleBuiltField"
                @reset="getDetail"
                @standard="dialogVisible = true"
              >
              </field-table>
              <div
                v-if="isShowAddFields"
                class="add-field-container"
              >
                <div
                  class="text-btn"
                  @click="addNewField"
                >
                  <i class="icon bk-icon icon-plus push"></i>
                  <span class="text">{{ $t('新增字段') }}</span>
                </div>
              </div>
            </div>
          </t-form-item>
        </div>
        <div data-test-id="acquisitionConfig_div_advanceMessageBox">
          <div class="step-field-title">{{ $t('高级设置') }}</div>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :label="$t('指定日志时间')"
            :rules="rules.log_reporting_time"
            name="log_reporting_time"
          >
            <div class="origin-log-config">
              <t-radio-group v-model="formData.log_reporting_time">
                <t-radio :value="true">
                  <span v-log-tooltip="$t('平台上报日志的时间，默认选择该设置')">{{ $t('日志上报时间') }}</span>
                </t-radio>
                <t-radio :value="false">
                  <span v-log-tooltip="$t('你可以自行指定日志展示时间，勾选前请提前清洗日志时间')">{{
                    $t('指定字段为日志时间')
                  }}</span>
                  <span style="font-size: 12px; color: #000"> (切换时间为纳秒，历史数据将无法查询，请谨慎切换) </span>
                </t-radio>
              </t-radio-group>
            </div>
          </t-form-item>
          <div
            v-if="formData.log_reporting_time === false"
            style="display: flex; margin: 10px 0"
            class="origin-log-config flex-box select-container"
          >
            <t-form-item :required-mark="false"
              class="en-bk-form"
              :label="''"
              :rules="rules.field_name"
              name="field_name"
            >
              <div class="flex-box">
                <div class="select-title">{{ $t('字段') }}</div>
                <t-select
                  v-model:value="formData.field_name"
                  class="log-time-select"
                  :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '160px' } }"
                  clearable
                  filterable
                  @change="changeFieldName"
                >
                  <t-option
                    v-for="option in renderFieldNameList"
                    :value="option.field_name"
                    :key="`${option.field_index}${option.field_name}`"
                    :label="String(option.field_name ?? option.field_name ?? '')"
                  >
                  </t-option>
                </t-select>
              </div>
            </t-form-item>
            <t-form-item
              class="log-time-field"
              :label="''"
              :required-mark="true"
              :rules="rules.time_format"
              name="time_format"
            >
              <div class="flex-box">
                <div class="select-title">{{ $t('时间格式') }}</div>
                <t-select
                  v-model:value="formData.time_format"
                  class="log-time-select"
                  :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '360px' } }"
                  clearable
                  filterable
                >
                  <t-option
                    v-for="item in formatDateTimeList"
                    :value="item.id"
                    :key="item.id"
                    :label="`${item.name} (${item.description})`"
                    :disabled="item.disabled"
                  >
                  </t-option>
                </t-select>
              </div>
            </t-form-item>
            <t-form-item
              class="log-time-field"
              :label="''"
              :required-mark="true"
              :rules="rules.time_zone"
              name="time_zone"
            >
              <div class="flex-box">
                <div class="select-title">{{ $t('时区选择') }}</div>
                <t-select
                  v-model:value="formData.time_zone"
                  class="log-time-select"
                  :popup-props="{ overlayClassName: 'bklog-native-select-popup', overlayInnerStyle: { minWidth: '160px' } }"
                  clearable
                  filterable
                >
                  <t-option
                    v-for="item in timeZone"
                    :value="item.id"
                    :key="item.id"
                    :label="String(item.name ?? item.id ?? '')"
                  >
                  </t-option>
                </t-select>
              </div>
            </t-form-item>
          </div>
          <p
            v-if="timeCheckContent"
            style="margin: 0 0 5px 125px"
            class="format-error"
          >
            {{ timeCheckContent }}
          </p>
          <t-form-item :required-mark="false"
            v-if="formData.etl_params.retain_original_text"
            class="en-bk-form"
            :label="$t('保留失败日志')"
          >
            <div class="origin-log-config">
              <t-radio-group v-model="formData.etl_params.enable_retain_content">
                <t-radio :value="true">
                  <span
                    v-log-tooltip="
                      $t(
                        '日志存在多种格式时，可以保留不符合解析规则的日志，避免遗漏；未解析的日志可以通过 _prase.failure 进行过滤，为 true 时表示解析失败',
                      )
                    "
                    >{{ $t('保留') }}</span
                  >
                </t-radio>
                <t-radio :value="false">
                  {{ $t('丢弃') }}
                </t-radio>
              </t-radio-group>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            v-if="params.etl_config === 'bk_log_json'"
            class="en-bk-form"
            :label="$t('JSON 字段动态新增')"
          >
            <div class="origin-log-config">
              <t-switch
                v-model="formData.etl_params.retain_extra_json"

                @change="handleRetainExtraJsonChange"
              ></t-switch>
              <div class="switcher-tips">
                <i class="bk-icon icon-info-circle" />
                <span>
                  {{
                    $t(
                      '在日志采集中，若您的日志中产生新的JSON字段，我们会自动采集并合入 __ext_json 字段中，您可以通过 __ext_json.xxx 检索该数据',
                    )
                  }}
                </span>
              </div>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            v-if="showExpandDepthConfig"
            class="en-bk-form expand-depth-form-item"
            :label="$t('动态字段解析层级（实验）')"
          >
            <div class="origin-log-config expand-depth-config">
              <t-select
                :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
                v-model:value="expandDepthSelect"
                class="expand-depth-select"
                :clearable="false"
                @change="handleExpandDepthSelected"
              >
                <t-option
                  v-for="option in expandDepthOptions"
                  :value="option.id"
                  :key="option.id"
                  :label="String(option.name ?? option.id ?? '')"
                >
                  <div class="expand-depth-option">
                    <span class="expand-depth-option-name">{{ option.name }}</span>
                    <span class="expand-depth-option-desc">{{ option.desc }}</span>
                  </div>
                </t-option>
              </t-select>
              <p class="expand-depth-tips">
                {{ $t('解析层级越大，可直接检索的字段越多，但也更容易达到 ES 字段数量上限。') }}
              </p>
              <t-alert data-v2-display="alert"
                v-if="expandDepthSelect === 'unlimited'"
                class="expand-depth-alert"
                :theme="'warning'"
                :message="
                  $t(
                    '无限解析可能产生大量动态字段，达到 ES 字段上限后，相关日志可能写入失败。建议仅在字段结构稳定时使用。',
                  )
                "
              ></t-alert>
              <t-button :variant="(true) ? 'text' : ('base')"
                class="expand-depth-example-btn"

                theme="primary"
                @click="expandDepthExampleVisible = true"
              >
                {{ $t('查看解析示例') }}
              </t-button>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :help="$t('定义元数据并补充至日志中，可通过元数据进行过滤筛选')"
            :label="$t('路径元数据')"
          >
            <div class="origin-log-config">
              <t-switch
                v-model="enableMetaData"

              ></t-switch>
            </div>
          </t-form-item>
          <t-form-item :required-mark="false"
            v-if="enableMetaData"
            v-loading="{ loading: pathExampleLoading, indicator: renderListRefreshSkeleton }"
            class="en-bk-form"
            :label="$t('路径样例')"
          >
            <div class="origin-log-config">
              <t-input
                v-model="pathExample"
                style="width: 520px"
              >
              </t-input>
              <i
                class="path-refresh-icon bk-icon bk-icon icon-refresh"
                @click="pathRefreshClick"
              ></i>
            </div>
          </t-form-item>
          <t-form-item
            v-if="enableMetaData"
            class="en-bk-form"
            :label="$t('采集路径分割正则')"
            :rules="rules.path_regexp"
            name="etl_params.path_regexp"
            required-mark
          >
            <div class="origin-log-config">
              <t-input
                v-model="formData.etl_params.path_regexp"
                style="width: 520px"
                :placeholder="defaultRegex"
              >
              </t-input>
              <t-button
                class="debug-btn"
                :disabled="!showDebugPathRegexBtn || isDebugLoading"
                :loading="isDebugLoading"
                data-test-id="fieldExtractionBox_button_debugging"
                theme="primary"
                @click="debuggerPathRegex"
              >
                {{ $t('调试') }}
              </t-button>
            </div>
            <div
              v-if="metaDataList && metaDataList.length"
              style="margin-top: 10px"
              class="origin-log-config"
            >
              <div
                v-for="item in metaDataList"
                :key="`${item.field_index}${item.field_name}`"
                style="margin-bottom: 10px"
              >
                <t-input
                  v-model="item.field_name"
                  style="width: 110px"
                  :placeholder="' '"
                  :title="item.field_name"
                  disabled
                ></t-input>
                <span>: </span>
                <t-input
                  v-model="item.value"
                  style="width: 400px"
                  :placeholder="' '"
                  :title="item.value"
                  disabled
                ></t-input>
              </div>
            </div>
          </t-form-item>
        </div>

        <div
          v-if="isClearTemplate"
          data-test-id="acquisitionConfig_div_visiableMessageBox"
        >
          <div class="step-field-title">{{ $t('可见范围设置') }}</div>
          <t-form-item :required-mark="false"
            class="en-bk-form"
            :label="$t('可见范围')"
          >
            <div class="origin-log-config">
              <t-radio-group v-model="formData.visible_type">
                <t-radio
                  v-for="item of visibleScopeSelectList"
                  :key="item.id"
                  class="scope-radio"
                  :value="item.id"
                >
                  {{ item.name }}
                </t-radio>
              </t-radio-group>
              <t-select
                v-show="scopeValueType"
                v-model:value="visibleBkBiz"
                style="width: 500px; margin-top: 10px"
                :options="nativeSpaceOptions(mySpaceList)"
                :scroll="{ type: 'virtual' }"
                :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
                clearable
                filterable
                multiple
              />
            </div>
          </t-form-item>
        </div>
      </t-form>

      <!-- 高级清洗 -->
      <div v-show="activePanel === 'advance'">
        <div class="advance-clean-step-container">
          <div class="step-item">
            <div class="image-content">
              <img
                alt=""
                src="../../../shared/assets/images/clean-image1.png"
              />
            </div>
            <div class="step-description">
              <span class="step-num">1</span>
              <span class="description-text">{{
                $t('高级清洗只能应用于日志平台采集的日志，会在链路上分发给计算平台进行更复杂的数据处理。')
              }}</span>
            </div>
          </div>
          <span class="bk-icon icon-angle-double-right-line"></span>
          <div class="step-item">
            <div class="image-content">
              <img
                alt=""
                src="../../../shared/assets/images/clean-image2.png"
              />
            </div>
            <div class="step-description">
              <span class="step-num">2</span>
              <span class="description-text">
                <i18n
                  path="选择了高级字段提取能力后，会跳转到计算平台进行更多的字段处理，计算平台提供13种清洗算法。具体的使用方法可查看{0}"
                >
                  <a
                    class="link"
                    @click="handleGotoLink('bkBase')"
                  >
                    {{ $t('计算平台文档') }}
                    <span class="bklog-icon bklog-lianjie"></span>
                  </a>
                </i18n>
              </span>
              <p class="remark">{{ $t('注： 同一个日志可以进行多次清洗。') }}</p>
            </div>
          </div>
          <span class="bk-icon icon-angle-double-right-line"></span>
          <div class="step-item">
            <div class="image-content">
              <img
                alt=""
                src="../../../shared/assets/images/clean-image3.png"
              />
            </div>
            <div class="step-description">
              <span class="step-num">3</span>
              <span class="description-text">{{
                $t(
                  '清洗完并且存储到ES后，日志平台会识别到对应的索引创建日志平台的索引集，后续可以直接在检索和监控中使用。',
                )
              }}</span>
              <p class="remark">{{ $t('注：如果清洗后存储成其他类型，将无法关联上。') }}</p>
            </div>
          </div>
        </div>
      </div>

      <div class="form-button">
        <template v-if="!isFinishCreateStep && !isCleanField">
          <!-- 上一步 -->
          <t-button
            v-if="!isTempField && !isSetEdit"
            class="mr10"
            :disabled="isLoading"
            :title="$t('上一步')"
            data-test-id="fieldExtractionBox_button_previousPage"
            theme="default"
            @click="prevHandler"
          >
            {{ $t('上一步') }}
          </t-button>
          <!-- 前往高级清洗 -->
          <!-- <log-button
            v-if="activePanel === 'advance'"
            :button-text="$t('前往高级清洗')"
            :disabled="advanceDisable"
            :tips-conf="advanceDisableTips"
            data-test-id="fieldExtractionBox_button_goToAdvancedCleaning"
            theme="primary"
            @on-click="advanceHandler"
          >
          </log-button> -->
          <!-- 下一步/完成 -->
          <t-button
            v-if="activePanel === 'base' && !isTempField"
            :disabled="!collectProject || isSetDisabled"
            :loading="isLoading"
            data-test-id="fieldExtractionBox_button_nextPage"
            theme="primary"
            @click.stop.prevent="finish(true)"
          >
            <!-- || !showDebugBtn || !hasFields -->
            {{ isSetEdit ? $t('保存') : $t('下一步') }}
          </t-button>
          <!-- 保存模板 -->
          <t-button
            v-if="activePanel === 'base'"
            class="ml10"
            :disabled="!hasFields || isSetDisabled"
            data-test-id="fieldExtractionBox_button_saveTemplate"
            theme="default"
            @click="openTemplateDialog(true)"
          >
            {{ $t('保存模板') }}
          </t-button>
          <!-- 日志清洗 保存模板 取消 -->
          <t-button
            v-if="isTempField"
            class="ml10"
            data-test-id="fieldExtractionBox_button_cancelSaveTemplate"
            theme="default"
            @click="handleCancel()"
          >
            {{ isSetEdit ? $t('重置') : $t('取消') }}
          </t-button>
          <!-- 检索字段提取设置 重置 -->
          <t-button
            v-if="isSetEdit"
            class="ml10"
            :disabled="!collectProject || !showDebugBtn || !hasFields || isSetDisabled"
            data-test-id="fieldExtractionBox_button_cancelSaveTemplate"
            theme="default"
            @click="setDetail(setId)"
          >
            {{ $t('重置') }}
          </t-button>
        </template>
        <template v-else>
          <t-button
            :disabled="!collectProject"
            :loading="isLoading"
            theme="primary"
            @click.stop.prevent="finish(true)"
          >
            {{ $t('保存') }}
          </t-button>
          <t-button
            class="ml10"
            theme="default"
            @click="handleCancel()"
          >
            {{ $t('取消') }}
          </t-button>
          <!-- 保存模板 -->
          <t-button
            v-if="activePanel === 'base'"
            class="ml10"
            :disabled="!hasFields || isSetDisabled"
            data-test-id="fieldExtractionBox_button_saveTemplate"
            theme="default"
            @click="openTemplateDialog(true)"
          >
            {{ $t('保存模板') }}
          </t-button>
        </template>
      </div>

      <!-- 查看上报日志 -->
      <t-drawer
        :size="typeof (596) === 'number' ? (596) + 'px' : (596)"
        :drawer-class-name="['bklog-compat-drawer', 'locker-style'].filter(Boolean).join(' ')"
        :close-on-overlay-click="true"
        :show-overlay="false"
        :close-on-esc-keydown="true"
        :footer="false"
        :attach="'body'"
        :visible="defaultSettings.isShow"
        @close="() => { defaultSettings.isShow = false; }"
      >
        <template #header>
          <div>
            {{ $t('上报日志详情') }}
            <span @click="copyText(JSON.stringify(jsonText))">{{ $t('复制') }}</span>
          </div>
        </template>
        <template #body v-if="defaultSettings.isShow">
          <div class="p20 json-text-style">
            <JsonFormatWrapper
              :data="jsonText"
              :deep="5"
            />
          </div>
        </template>
      </t-drawer>

      <t-dialog
        attach="body"
        close-on-esc-keydown
        v-model:visible="dialogVisible"
        :z-index="builtinDialogZIndex"
        width="1200"
        :draggable="false"
        :close-on-overlay-click="false"
        :footer="false"
        :header="$t('查看内置字段')"
      >
        <div class="standard-field-table">
          <field-table
            v-if="dialogVisible"
            :extract-method="formData.etl_config"
            :fields="copyBuiltField"
            :json-text="copysText"
            :table-type="'preview'"
          >
          </field-table>
        </div>
      </t-dialog>

      <!-- 选择模版 -->
      <t-dialog
        :draggable="false"
        :close-on-overlay-click="false"
        :close-on-esc-keydown="true"
        :width="'480'"
        :footer="true"
        :attach="'body'"
        :visible="templateDialogVisible"
        :header="isSaveTempDialog ? $t('保存模板') : $t('选择模版')"
        @close="() => { templateDialogVisible = false; }"
        :confirm-loading="isDialogConfirming(handleTemplConfirm)"
        @confirm="() => runDialogConfirmation(handleTemplConfirm)"
      >
        <div class="template-content">
          <div v-if="isSaveTempDialog">
            <label style="color: var(--bk-text-body)">{{ $t('模板名称') }}</label>
            <t-input
              v-model="saveTempName"
              style="margin-top: 8px"
            ></t-input>
          </div>
          <div v-else>
            <t-input
              v-model="templateKeyWord"
              style="margin-top: 8px"
              data-test-id="fieldExtractionBox_select_selectTemplate"
              clearable
              placeholder=""
            >
              <template #suffix>
                <i class="bk-icon icon-search" @click="handlerSearchTemplate()"></i>
              </template>
            </t-input>
            <div class="template-list-wrap">
              <div
                v-for="option in currentTemplateList"
                :key="option.clean_template_id"
                :class="{ 'template-item': true, active: option.clean_template_id === selectTemplate }"
                :title="option.name"
                @click="handleSelectTemplate(option.clean_template_id, option.name)"
              >
                {{ option.name }}
              </div>
            </div>
          </div>
        </div>
      </t-dialog>
      <t-dialog
        attach="body"
        close-on-esc-keydown
        v-model:visible="expandDepthExampleVisible"
        :z-index="exampleDialogZIndex"
        dialog-class-name="expand-depth-example-dialog"
        close-on-overlay-click
        :footer="false"
        :header="$t('解析示例')"
        width="640"
      >
        <div class="expand-depth-example-content">
          <div class="example-block">
            <div class="example-label">{{ $t('输入') }}</div>
            <pre class="example-code">{{ expandDepthExampleInput }}</pre>
          </div>
          <div class="example-block">
            <div class="example-label">{{ expandDepthExampleTitle }}</div>
            <pre class="example-code">{{ expandDepthExampleResult }}</pre>
            <p class="example-note">{{ expandDepthExampleNote }}</p>
          </div>
        </div>
      </t-dialog>
    </div>
  </section>
</template>
<script>
import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';

  import { allocateOverlayZIndex } from '@/shared/global/overlay';
  import { assertValidForm } from '@/shared/ui/form/validate';
  import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
  import { renderCodeSampleSkeleton, renderListRefreshSkeleton } from '@/shared/ui/loading/list-skeleton';
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { cloneDeep } from 'lodash-es';
import { mapState as mapPiniaState } from 'pinia';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';

import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

  import { projectManages, judgeNumber } from '@/shared/lib/util';
  import { checkPermission, requestPermission } from '@/shared/lib/permission-actions';
  import AuthContainerPage from '@/shared/ui/common/auth-container-page';
  import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
  import { computed, getCurrentInstance } from 'vue';
  import { useSpaceSelector } from '@/shared/composables/use-space-selector';
  import useFullscreenLoading from '@/shared/composables/use-fullscreen-loading';

  import * as authorityMap from '../../../shared/lib/authority-map';
  import { createChangeDetector } from '@/shared/lib/change-detector';
  import { cloneReactiveData } from '@/shared/lib/clone-reactive-data';
  import {
    DEFAULT_EXPAND_DEPTH,
    EXT_JSON_EXPAND_DEPTH_TOGGLE,
    getExpandDepthLabel,
    isExpandDepthChanged,
    pickPublicExtJsonConfig,
    shouldSubmitExtJsonConfig,
    toExpandDepthSelect,
    toSubmitExpandDepth,
    UNLIMITED_EXPAND_DEPTH,
  } from './ext-json-expand-depth';
  import fieldTable from './field-table';
  import { shouldValidateSpecifiedLogTime } from '../shared/specified-log-time';

  export default {
    setup() {
      const instance = getCurrentInstance();
      const selectedSpaces = computed({
        get: () => instance.proxy.visibleBkBiz,
        set: value => { instance.proxy.visibleBkBiz = value; },
      });
      const spaces = useSpaceSelector(selectedSpaces, { isUseMark: false });
      const { showFullscreenLoading } = useFullscreenLoading();
      return {
        spaceMultiple: spaces.spaceMultiple,
        isUseMark: spaces.isUseMark,
        nativeSpaceOptions: spaces.nativeSpaceOptions,
        handleSelectSpaceChange: spaces.handleSelectSpaceChange,
        showFullscreenLoading,
      };
    },
  emits: ["update-log-fields","updateLogFields","step-change","stepChange","change-submit","changeSubmit","reset-page","resetPage","change-clean","changeClean"],

    components: {
      fieldTable,
      AuthContainerPage,
    },
    props: {
      operateType: String,
      curStep: {
        type: Number,
        default: 1,
      },
      collectorId: String,
      isCleanField: Boolean,
      isTempField: Boolean,
      /** 是否是字段提取 */
      isSetEdit: Boolean,
      setId: Number,
      /** 字段提取是否禁用 */
      setDisabled: Boolean,
      isFinishCreateStep: Boolean,
    },
    data() {
      return {
        refresh: false,
        defaultRegex: '(?P<request_ip>[\\d.]+)[^[]+\\[(?P<request_time>[^]]+)\\]',
        isLoading: false,
        disposed: false,
        basicLoading: false,
        logOriginalLoding: false,
        pathExampleLoading: false,
        isUnmodifiable: false,
        fieldType: '',
        deletedVisible: true,
        copysText: {},
        jsonText: {},
        defaultSettings: {
          isShow: false,
        },
        logOriginal: '',
        params: {
          // 此处为可以变动的数据，如果调试成功，则将此条件保存至formData，保存时还需要对比此处与formData是否有差异
          etl_config: 'bk_log_text',
          etl_params: {
            separator_regexp: '',
            separator: '',
          },
        },
        formData: {
          // 最后一次正确的结果，保存以此数据为准
          table_id: '',
          etl_config: 'bk_log_text',
          etl_params: {
            retain_original_text: true,
            original_text_is_case_sensitive: false,
            original_text_tokenize_on_chars: '',
            separator_regexp: '',
            separator: '',
            retain_extra_json: false,
            enable_retain_content: true, // 保留失败日志
            path_regexp: '', // 采集路径分割的正则
            metadata_fields: [],
          },
          fields: [],
          visible_type: 'current_biz', // 可见范围单选项
          visible_bk_biz: [], // 多个业务
          log_original: '',
          log_reporting_time: true, // 日志上报时间
          field_name: '',
          time_format: '',
          time_zone: '',
        },
        copyBuiltField: [],
        formatResult: true, // 验证结果是否通过
        rules: {
          table_id: [
            {
              required: true,
              trigger: 'blur',
            },
            {
              max: 50,
              trigger: 'blur',
            },
            {
              min: 5,
              trigger: 'blur',
            },
            {
              regex: /^[A-Za-z0-9_]+$/,
              trigger: 'blur',
            },
          ],
          field_name: [
            {
              required: true,
              trigger: 'blur',
            },
          ],
          time_format: [
            {
              required: true,
              trigger: 'blur',
            },
          ],
          time_zone: [
            {
              required: true,
              trigger: 'blur',
            },
          ],
          path_regexp: [
            {
              required: true,
              trigger: 'blur',
            },
          ],
        },
        isExtracting: false,
        builtinDialogZIndex: undefined,
        dialogVisible: false,
        rowTemplate: {
          alias_name: '',
          description: '',
          field_type: '',
          is_case_sensitive: false,
          is_analyzed: false,
          is_built_in: false,
          is_delete: false,
          is_dimension: false,
          is_time: false,
          value: '',
          option: {
            time_format: '',
            time_zone: '',
          },
          // 是否是自定义分词
          tokenize_on_chars: '',
          participleState: 'default',
        },
        activePanel: 'base',
        panels: [
          { name: 'base', label: this.$t('基础') },
          { name: 'advance', label: this.$t('高级') },
        ],
        selectTemplate: '', // 应用模板
        saveTempName: '',
        templateList: [], // 模板列表
        currentTemplateList: [],
        templateDialogVisible: false,
        isSaveTempDialog: false,
        cleanCollector: '', // 日志清洗选择的采集项
        cleanCollectorList: [],
        renderKey: 0, // key-changing
        authPageInfo: null,
        docCenterUrl: window.BK_DOC_DATA_URL,
        visibleScopeSelectList: [
          // 可见范围单选列表
          { id: 'current_biz', name: this.$t('当前空间可见') },
          { id: 'multi_biz', name: this.$t('多空间选择') },
          { id: 'all_biz', name: this.$t('全平台') },
        ],
        participleList: [
          {
            id: 'default',
            name: this.$t('自然语言分词'),
          },
          {
            id: 'custom',
            name: this.$t('自定义'),
          },
        ],
        visibleBkBiz: [], // 多业务选择id列表
        cacheVisibleList: [], // 缓存多业务选择下拉框
        visibleIsToggle: false,
        docUrl: window.BK_ETL_DOC_URL,
        /** 添加字段的基础数据 */
        baseFieldObj: {
          value: '',
          option: {
            time_zone: '',
            time_format: '',
          },
          is_time: false,
          verdict: false,
          is_delete: false,
          alias_name: '',
          field_name: '',
          field_type: '',
          description: '',
          is_case_sensitive: false,
          is_analyzed: false,
          is_built_in: false,
          is_add_in: true,
          is_dimension: false,
          previous_type: '',
          tokenize_on_chars: '',
          participleState: 'default',
        },
        originParticipleState: 'default',
        enableMetaData: false,
        pathExample: '',
        defaultParticipleStr: '@&()=\'",;:<>[]{}/ \\n\\t\\r\\\\',
        catchEtlConfig: '',
        catchFields: [],
        isFinishCatchFrom: false,
        changeDetector: createChangeDetector(() => this.getFieldChangeState()),
        sampleBaseline: { log: '', path: '' },
        collectorRequestId: 0,
        sampleRequestId: 0,
        previewRequestId: 0,
        enLabelWidth: 180,
        fieldNameList: [],
        templateKeyWord: '',
        timeCheckContent: '',
        metaDataList: [],
        isDebugLoading: false,
        builtFieldShow: false,
        fieldsObjectData: [],
        /** 动态字段解析层级下拉值：1|2|3|unlimited */
        expandDepthSelect: DEFAULT_EXPAND_DEPTH,
        /** 本次编辑中关闭动态新增前的最后一次层级选择 */
        sessionLastExpandDepth: null,
        /** 进入页面时是否已有 ext_json_config */
        originHadExtJsonConfig: false,
        /** 进入页面时的 retain_extra_json */
        originRetainExtraJson: false,
        /** 进入页面时的层级下拉值（有配置时） */
        originExpandDepthSelect: null,
        /** 是否已完成层级回填初始化，避免误触默认值逻辑 */
        expandDepthInited: false,
        /** 本次保存是否在调整解析层级（用于成功/失败文案） */
        isChangingExpandDepth: false,
        exampleDialogZIndex: undefined,
        expandDepthExampleVisible: false,
        expandDepthExampleInput: `{
  "__ext_json": {
    "trace_id": "abc123",
    "service": {
      "name": "order",
      "labels": {
        "region": "shanghai",
        "zone": "ap-1"
      }
    }
  }
}`,
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        mySpaceList: state => state.mySpaceList,
      }),
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
        spaceUid: 'spaceUid',
        curCollect: state => state.collect.curCollect,
        globalsData: state => state.globals.globalsData,
        exportCollectObj: state => state.collect.exportCollectObj,
      }),
      authorityMap() {
        return authorityMap;
      },
      timeZone() {
        return (this.globalsData?.time_zone ?? []).toReversed();
      },
      isJsonOrOperator() {
        return this.params.etl_config === 'bk_log_json' || this.params.etl_config === 'bk_log_delimiter';
      },
      showDebugBtn() {
        const methods = this.params.etl_config;
        if (!methods || methods === 'bk_log_text') return false;
        if (methods === 'bk_log_delimiter') {
          return this.params.etl_params.separator;
        }
        if (methods === 'bk_log_regexp') {
          return this.params.etl_params.separator_regexp !== '';
        }
        return true;
      },
      showDebugPathRegexBtn() {
        return this.formData.etl_params.path_regexp && this.pathExample;
      },
      hasFields() {
        return this.formData.fields.length;
      },
      collectProject() {
        return projectManages(useApplicationStore().topMenu, 'collection-item');
      },
      isEditTemp() {
        return this.$route.name === 'clean-template-edit';
      },
      isEditCleanItem() {
        return this.$route.name === 'clean-edit' || this.isSetEdit;
      },
      advanceDisable() {
        return (
          !isFeatureToggleOn('scenario_bkdata', [
            String(useApplicationStore().bkBizId),
            String(useApplicationStore().spaceUid),
          ]) ||
          this.curCollect.bkdata_data_id === null ||
          (this.isCleanField && !this.cleanCollector)
        );
      },
      advanceDisableTips() {
        if (
          !isFeatureToggleOn('scenario_bkdata', [String(useApplicationStore().bkBizId), String(useApplicationStore().spaceUid)])
        ) {
          return '';
        }
        if (this.curCollect.bkdata_data_id === null) {
          return '';
        }
        return '';
      },
      unAuthBkdata() {
        return !isFeatureToggleOn('scenario_bkdata', [
          String(useApplicationStore().bkBizId),
          String(useApplicationStore().spaceUid),
        ]);
      },
      isExtJsonExpandDepthEnabled() {
        return isFeatureToggleOn(EXT_JSON_EXPAND_DEPTH_TOGGLE, [
          String(useApplicationStore().bkBizId),
          String(useApplicationStore().spaceUid),
        ]);
      },
      /** 仅控制「动态字段解析层级」，不影响「JSON 字段动态新增」 */
      showExpandDepthConfig() {
        return (
          this.isExtJsonExpandDepthEnabled &&
          this.params.etl_config === 'bk_log_json' &&
          !!this.formData.etl_params?.retain_extra_json
        );
      },
      expandDepthOptions() {
        return [
          {
            id: 1,
            name: this.$t('1 层'),
            desc: this.$t('只展开 __ext_json 下第一层字段'),
          },
          {
            id: 2,
            name: this.$t('2 层'),
            desc: this.$t('展开到第二层，推荐'),
          },
          {
            id: 3,
            name: this.$t('3 层'),
            desc: this.$t('展开到第三层'),
          },
          {
            id: UNLIMITED_EXPAND_DEPTH,
            name: this.$t('无限'),
            desc: this.$t('保持完整动态展开，存在字段膨胀风险'),
          },
        ];
      },
      expandDepthExampleTitle() {
        if (this.expandDepthSelect === UNLIMITED_EXPAND_DEPTH) {
          return this.$t('无限展示');
        }
        return this.$t('{n} 层展示', { n: this.expandDepthSelect });
      },
      expandDepthExampleResult() {
        if (this.expandDepthSelect === 1) {
          return `__ext_json.trace_id          keyword
__ext_json.service           ${this.$t('动态对象字段')}`;
        }
        if (this.expandDepthSelect === 3 || this.expandDepthSelect === UNLIMITED_EXPAND_DEPTH) {
          return `__ext_json.trace_id                 keyword
__ext_json.service.name           keyword
__ext_json.service.labels.region  keyword
__ext_json.service.labels.zone    keyword`;
        }
        return `__ext_json.trace_id          keyword
__ext_json.service.name     keyword
__ext_json.service.labels   ${this.$t('动态对象字段')}`;
      },
      expandDepthExampleNote() {
        if (this.expandDepthSelect === 1) {
          return this.$t('service 内部不再继续生成字段。');
        }
        if (this.expandDepthSelect === 2) {
          return this.$t('labels 内部不再继续生成字段。');
        }
        if (this.expandDepthSelect === UNLIMITED_EXPAND_DEPTH) {
          return this.$t('无限模式下将完整展开动态字段。');
        }
        return this.$t('更深层级的对象将按动态对象字段处理，不再继续展开。');
      },
      isSetDisabled() {
        return this.isSetEdit && this.setDisabled;
      },
      isShowAddFields() {
        return this.params.etl_config === 'bk_log_json';
      },
      // 可见范围单选判断，禁用下拉框
      scopeValueType() {
        return this.formData.visible_type === 'multi_biz';
      },
      // 入口是否是清洗模板
      isClearTemplate() {
        return ['clean-template-create', 'clean-template-edit'].includes(this.$route.name);
      },
      labelWidth() {
        return useApplicationStore().isEnLanguage ? this.enLabelWidth : 130;
      },
      renderFieldNameList() {
        return this.fieldNameList.filter(item => {
          return item.field_name && !item.is_built_in;
        });
      },
      formatDateTimeList() {
        // const isNanoTimeFormat = (item) => {
        //   // 禁用 date_nanos 类型的格式，它们使用微秒精度，需要特殊处理
        //   if (item.es_type === 'date_nanos' || item.es_format === 'strict_date_optional_time_nanos') {
        //     return true;
        //   }

        //   // 检查 item.id 或 item.name 是否包含 .SSS 或 ,SSS 格式（毫秒/微秒相关格式）
        //   // 匹配模式：.SSS 或 ,SSS，后面可能跟 Z、ZZ 或其他字符
        //   const hasMillisecondFormat = /[.,]SSS/.test(item.id) || /[.,]SSS/.test(item.name);
        //   if (hasMillisecondFormat) {
        //     return true;
        //   }

        //   return false;
        // };

        return this.globalsData.field_date_format.map(item => {
          return Object.assign(item, {
            disabled: false, // isNanoTimeFormat(item),
          });
        });
      },
    },
    watch: {
      expandDepthExampleVisible: {
        immediate: true,
        handler(visible) {
          if (visible) this.exampleDialogZIndex = allocateOverlayZIndex('DIALOG');
        },
      },
      dialogVisible: {
        immediate: true,
        handler(visible) {
          if (visible) this.builtinDialogZIndex = allocateOverlayZIndex('DIALOG');
        },
      },
      'formData.fields'() {
        this.renderKey = this.renderKey + 1;
      },
      'params.etl_config'() {
        this.formatResult = true;
      },
      // 切换可见范围时 恢复缓存或清空业务选择
      'formData.visible_type': {
        handler(val) {
          this.visibleBkBiz = val !== 'multi_biz' ? [] : cloneReactiveData(this.cacheVisibleList);
        },
      },
      'formData.etl_params.retain_original_text': {
        // 当不保留原始日志时，保留失败日志置为false
        handler(val) {
          if (!val) {
            this.formData.etl_params.enable_retain_content = false;
          }
        },
      },
      templateKeyWord: {
        handler(val) {
          // 当搜索关键字为空时，显示所有模板
          if (!val) {
            this.currentTemplateList = this.templateList;
          }
        },
      },
      'formData.etl_params.metadata_fields': {
        handler(val) {
          this.metaDataList = val ?? [];
        },
      },
    },
    created() {
      if (this.unAuthBkdata) {
        // 未授权计算平台则禁用高级清洗
        this.panels[1].disabled = true;
        this.panels[1].renderLabel = h => {
          return h(
            'div',
            {
              class: 'render-header',
            },
            [
              h(
                'span',
                {
                  directives: [
                    {
                      name: 'log-tooltip',
                      value: this.$t('未部署基础计算平台，无法进行高级清洗'),
                    },
                  ],
                },
                this.$t('高级'),
              ),
            ],
          );
        };
      }
    },
    beforeUnmount() {
      this.disposed = true;
      this.collectorRequestId++;
      this.sampleRequestId++;
      this.previewRequestId++;
    },
    async mounted() {
      // 清洗列表进入
      if (this.isCleanField) {
        this.changeDetector.captureBaseline();
        this.initCleanItem();
        return;
      }

      // 清洗模板进入
      if (this.isTempField) {
        this.changeDetector.captureBaseline();
        this.initCleanTemp();
        return;
      }

      // 检索字段提取进入
      if (this.isSetEdit) {
        if (this.setId) {
          // 可设置字段提取
          this.setDetail(this.setId);
        } else {
          setTimeout(() => {
            this.basicLoading = false;
          }, 10);
        }
        return;
      }

      // 采集项编辑进入
      this.basicLoading = true;
      this.getDetail();
      await this.$nextTick();
      this.changeDetector.captureBaseline();
      let collectorID;
      if (this.exportCollectObj.syncType.includes('field_clear_config')) {
        collectorID = this.exportCollectObj.collectID;
      } else {
        const { type, collectorId } = this.$route.query;
        const { collector_config_id: curConfigID } = this.curCollect;
        const cloneCollectorID = collectorId || curConfigID;
        collectorID = type === 'clone' ? cloneCollectorID : curConfigID;
      }
      await this.loadCollectorConfig(collectorID, this.collectorRequestId);
    },
    methods: {
    runDialogConfirmation,
    isDialogConfirming,
      renderDrawerInlineFormSkeleton,
      renderCodeSampleSkeleton,
      renderListRefreshSkeleton,
      handlerSearchTemplate() {
        const query = this.templateKeyWord.toLowerCase();
        this.currentTemplateList = this.templateList.filter(item => item.name.toLowerCase().includes(query));
      },
      handleSelectTemplate(templateId, name) {
        this.selectTemplate = templateId;
        this.templateKeyWord = name;
      },
      handleTableData(data) {
        this.fieldNameList = data;
      },
      // 切换显示内置字段
      handleBuiltField(value) {
        this.builtFieldShow = value;
        if (value) {
          const allFields = this.$refs.fieldTable.getData();
          this.formData.fields = [...allFields, ...this.copyBuiltField];
          this.savaFormData();
        } else {
          const allFields = this.$refs.fieldTable.getData();
          const builtFields = allFields.filter(item => item.is_built_in);
          this.formData.fields = allFields.filter(item => !item.is_built_in && !item.is_objectKey);
          if (builtFields.length) {
            this.copyBuiltField = builtFields;
          }
        }
      },
      // 初始化清洗项
      initCleanItem() {
        this.basicLoading = true;
        const query = {
          bk_biz_id: this.bkBizId,
          have_data_id: 1,
        };
        if (!this.isEditCleanItem) {
          query.bkdata = true;
        }
        // 获取采集项列表
        ServicesInstance.collect.getAllCollectors({ query })
          .then(res => {
            const { data } = res;
            if (data.length) {
              this.cleanCollectorList = data;
              if (this.isEditCleanItem) {
                const untouched = !this.changeDetector.hasChanges();
                if (this.isSetEdit) {
                  this.cleanCollector = this.setId;
                } else {
                  this.cleanCollector = this.$route.params.collectorId;
                }
                if (untouched) this.$nextTick(() => this.changeDetector.captureBaseline());
              } else this.basicLoading = false;
            } else this.basicLoading = false;
          })
          .catch(() => {
            this.basicLoading = false;
          });
      },
      // 初始化清洗模板详情
      initCleanTemp() {
        if (this.isEditTemp) {
          // 克隆与编辑获取模板详情
          const { templateId } = this.$route.params;
          this.basicLoading = true;
          ServicesInstance.clean.templateDetail({
              params: {
                clean_template_id: templateId,
              },
              query: {
                bk_biz_id: this.bkBizId,
              },
            })
            .then(res => {
              if (res.data && !this.changeDetector.hasChanges()) {
                this.setTempDetail(res.data);
                this.$nextTick(() => this.changeDetector.captureBaseline());
              }
            })
            .finally(() => {
              this.basicLoading = false;
            });
        } else {
          setTimeout(() => {
            this.basicLoading = false;
          }, 100);
        }
      },
      // 设置模板已有fields
      setTempDetail(data) {
        const {
          name,
          clean_type: cleanType,
          etl_params: etlParams,
          etl_fields: etlFields,
          visible_type,
          visible_bk_biz_id: visibleBkBizList,
        } = data;
        this.saveTempName = name;

        this.params.etl_config = cleanType;
        this.catchEtlConfig = cleanType;
        Object.assign(this.params.etl_params, {
          separator_regexp: etlParams.separator_regexp || '',
          separator: etlParams.separator || '',
        });

        const logTimeOption = {};
        etlFields.forEach(row => {
          if (row.is_time) {
            Object.assign(logTimeOption, {
              log_reporting_time: false,
              field_name: row.field_name,
              time_format: row.option.time_format,
              time_zone: row.option.time_zone,
            });
          }
        });

        this.visibleBkBiz = visibleBkBizList;
        this.cacheVisibleList = visibleBkBizList;
        this.fieldType = cleanType;
        this.enableMetaData = !!etlParams.path_regexp;
        Object.assign(this.formData, {
          etl_config: this.fieldType,
          etl_params: Object.assign(
            {
              retain_original_text: true,
              original_text_is_case_sensitive: false,
              original_text_tokenize_on_chars: '',
              separator_regexp: '',
              separator: '',
              retain_extra_json: false,
              enable_retain_content: true,
              metadata_fields: [],
            },
            etlParams ? cloneReactiveData(etlParams) : {},
          ),
          fields: etlFields,
          visible_type,
          ...logTimeOption,
        });
        this.initExpandDepthFromEtlParams(this.formData.etl_params);
      },
      // 高级清洗配置
      setAdvanceCleanTab(isAdvance) {
        if (isAdvance) {
          this.activePanel = 'advance';
          this.panels[0].disabled = true;
          this.panels[0].renderLabel = h => {
            return h(
              'div',
              {
                class: 'render-header',
              },
              [
                h(
                  'span',
                  {
                    directives: [
                      {
                        name: 'log-tooltip',
                        value: this.$t('当前采集项已配置基础清洗，无需重复配置'),
                      },
                    ],
                  },
                  this.$t('基础'),
                ),
              ],
            );
          };
        } else {
          if (this.unAuthBkdata) return;
          this.activePanel = 'base';
          this.panels = [
            { name: 'base', label: this.$t('基础') },
            { name: 'advance', label: this.$t('高级') },
          ];
        }
      },
      debuggerPathRegex() {
        const data = {
          etl_config: 'bk_log_regexp',
          etl_params: {
            separator_regexp: this.formData.etl_params?.path_regexp,
          },
          data: this.pathExample,
          bk_biz_id: useApplicationStore().bkBizId,
        };
        const urlParams = {};
        this.isDebugLoading = true;
        urlParams.collector_config_id = this.curCollect.collector_config_id;
        const updateData = { params: urlParams, data };
        // 先置空防止接口失败显示旧数据
        this.formData.etl_params.metadata_fields?.splice(0, this.formData.etl_params.metadata_fields?.length);
        this.metaDataList.splice(0, this.metaDataList.length);
        ServicesInstance.collect.getEtlPreview(updateData)
          .then(res => {
            const fields = res.data?.fields || [];
            this.formData.etl_params?.metadata_fields.push(...fields);
          })
          .finally(() => {
            this.isDebugLoading = false;
          });
      },
      debugHandler() {
        this.formData.fields.splice(0, this.formData.fields.length);
        this.isFinishCatchFrom = false;
        this.requestEtlPreview();
      },
      // 字段提取
      fieldCollection(isCollect = false, callback) {
        this.isLoading = true;
        this.basicLoading = true;
        const { etl_config: etlConfig, etl_params: etlParams } = this.formData;
        // 获取当前表格字段
        const fieldTableData = this.getNotParticipleFieldTableData();
        const data = this.getSubmitParams();
        /* eslint-disable */
        if (etlConfig !== 'bk_log_text') {
          if (etlConfig === 'bk_log_delimiter') {
            data.etl_params.separator = etlParams.separator;
          }
          if (etlConfig === 'bk_log_regexp') {
            data.etl_params.separator_regexp = etlParams.separator_regexp;
          }
          // 判断是否有设置字段清洗，如果没有则把etl_params设置成 bk_log_text
          data.clean_type = !fieldTableData.length ? 'bk_log_text' : etlConfig;
          data.etl_fields = fieldTableData;
          // 添加内置字段
          if (!this.builtFieldShow) {
            const copyBuiltField = cloneDeep(this.copyBuiltField);
            copyBuiltField.forEach(field => {
              if (field.hasOwnProperty('expand')) {
                if (field.expand === false) {
                  copyBuiltField.push(...field.children);
                }
              }
            });
            data.etl_fields.push(...copyBuiltField);
          } else {
            delete data.etl_params['separator_regexp'];
            delete data.etl_params['separator'];
          }
        }
        data.etl_fields = data.etl_fields.filter(item => !item.is_built_in && !item.is_objectKey);
        let requestUrl;
        const urlParams = {};
        if (this.isSetEdit) {
          // 检索设置 直接入库
          this.fieldCollectionRequest(data);
          return;
        } else if (isCollect) {
          // 除 新建采集项 步骤字段清洗设置外 其余情况下保存直接入库 不需提交暂存
          if (this.isFinishCreateStep || this.isCleanField) {
            this.fieldCollectionRequest(data, callback);
            return;
          } else {
            // 缓存采集项清洗配置
            urlParams.collector_config_id = this.curCollect.collector_config_id;
            data.bk_biz_id = this.bkBizId;
            delete data.visible_type;
            requestUrl = ServicesInstance.clean.updateCleanStash;
          }
        } else {
          // 新建/编辑清洗模板
          data.name = this.saveTempName;
          data.bk_biz_id = this.bkBizId;
          // 可见范围非多业务选择时删除visible_bk_biz_id
          data.visible_bk_biz_id = this.visibleBkBiz;
          data.visible_type !== 'multi_biz' && delete data.visible_bk_biz_id;
          if (this.isEditTemp) urlParams.clean_template_id = this.$route.params.templateId;
          requestUrl = (this.isEditTemp ? ServicesInstance.clean.updateTemplate : ServicesInstance.clean.createTemplate);
        }
        const updateData = { params: urlParams, data };
        const markSaved = isCollect || this.isTempField ? this.prepareSave() : undefined;
        requestUrl(updateData)
          .then(res => {
            if (res.code !== 0) {
              callback?.(false);
              return;
            }
            markSaved?.();
            if (isCollect) {
              this.$emit('step-change');
            } else {
              this.messageSuccess(this.$t('保存成功'));
              if (this.isTempField) this.leaveAfterSave();
            }
          })
          .catch(() => callback?.(false))
          .finally(() => {
            this.isLoading = false;
            this.basicLoading = false;
          });
      },
      /** 获取集群列表 */
      async getStorage() {
        try {
          const queryData = { bk_biz_id: this.bkBizId };
          if (this.curCollect?.data_link_id) {
            queryData.data_link_id = this.curCollect.data_link_id;
          }
          const res = await ServicesInstance.collect.getStorage({
            query: queryData,
          });
          return res.data;
        } catch (e) {
          console.warn(e);
          return [];
        }
      },
      /** 入库请求 */
      async fieldCollectionRequest(atLastFormData, callback) {
        const markSaved = this.isSetEdit ? undefined : this.prepareSave();
        const { clean_type: etlConfig, etl_params: etlParams, etl_fields: etlFields } = atLastFormData;
        // 检索设置 直接入库
        const {
          table_id,
          storage_cluster_id,
          retention,
          storage_replies,
          allocation_min_days,
          view_roles,
          storage_shards_nums: storageShardsNums,
        } = this.curCollect;
        const storageList = await this.getStorage();
        const isOpenHotWarm = storageList.find(item => item.storage_cluster_id === storage_cluster_id)?.enable_hot_warm;
        const data = {
          table_id,
          storage_cluster_id,
          retention,
          storage_replies,
          es_shards: storageShardsNums,
          allocation_min_days: isOpenHotWarm ? Number(allocation_min_days) : 0,
          view_roles,
          etl_config: etlConfig,
          fields: etlFields,
          etl_params: etlParams,
          bk_biz_id: useApplicationStore().bkBizId,
        };

        const updateData = {
          params: {
            collector_config_id: this.curCollect.collector_config_id,
          },
          data,
        };
        ServicesInstance.collect.fieldCollection(updateData)
          .then(res => {
            if (this.disposed) return;
            if (res.code === 0) {
              markSaved?.();
              const showedDepthSuccess = this.isChangingExpandDepth;
              // 仅后台确认索引轮转成功后，才提示层级已生效
              if (showedDepthSuccess) {
                const depthLabel = getExpandDepthLabel(this.expandDepthSelect, key => this.$t(key));
                this.messageSuccess(this.$t('动态字段解析层级已生效，新写入数据将按 {n} 解析。', { n: depthLabel }));
                this.originHadExtJsonConfig = true;
                this.originRetainExtraJson = true;
                this.originExpandDepthSelect = this.expandDepthSelect;
                this.isChangingExpandDepth = false;
              }
              // 检索页弹窗的字段清洗
              if (this.isSetEdit) {
                if (!showedDepthSuccess) {
                  this.messageSuccess(this.$t('保存成功'));
                }
                this.$emit('update-log-fields');
              } else if (this.isFinishCreateStep || this.isCleanField) {
                if (callback) {
                  callback(!this.getIsUpdateSubmitValue(true));
                  return;
                }
                // 编辑保存的情况下, 回退到列表
                this.leaveAfterSave();
              }
            } else {
              callback?.(false);
            }
          })
          .catch(() => {
            if (this.isChangingExpandDepth) {
              // 失败时保持页面编辑态，不把编辑值误认为已生效
              this.messageError(this.$t('配置未生效，创建新索引失败，请重试或联系管理员。'));
              this.isChangingExpandDepth = false;
            }
            callback?.(false);
          })
          .finally(() => {
            this.isLoading = false;
            this.basicLoading = false;
          });
      },
      // 检查提取方法或条件是否已变更
      checkEtlConfChnage(isCollect = false, callback) {
        let isConfigChange = false; // 提取方法或条件是否已变更
        const etlConfigParam = this.params.etl_config;
        // 如果未选模式 则默认传bk_log_text
        if (etlConfigParam !== 'bk_log_text' && !!etlConfigParam) {
          const etlConfigForm = this.formData.etl_config;
          if (etlConfigParam !== etlConfigForm) {
            isConfigChange = true;
          } else {
            const etlParams = this.params.etl_params;
            const etlParamsForm = this.formData.etl_params;
            if (etlConfigParam === 'bk_log_regexp') {
              isConfigChange = etlParams.separator_regexp !== etlParamsForm.separator_regexp;
            }
            if (etlConfigParam === 'bk_log_delimiter') {
              isConfigChange = etlParams.separator !== etlParamsForm.separator;
            }
          }
        }
        if (isConfigChange) {
          const h = this.$createElement;
          showConfirmation({
            type: 'warning',
            title: this.$t('是否按原配置提交?'),
            subHeader: h(
              'p',
              {
                style: {
                  whiteSpace: 'normal',
                },
              },
              this.$t('字段提取方法或条件已发生变更，需【调试&设置】按钮点击操作成功才会生效'),
            ),
            confirmFn: () => {
              isCollect ? this.fieldCollection(true, callback) : this.handleSaveTemp();
            },
          });
          return;
        }
        isCollect ? this.fieldCollection(true, callback) : this.handleSaveTemp();
      },
      /** 导航切换提交函数 */
      stepSubmitFun(callback) {
        this.finish(true, callback);
      },
      // 对时间格式做校验逻辑
      async requestCheckTime() {
        const { time_format, time_zone, field_name } = this.formData;
        let fieldsData = this.$refs.fieldTable.getData() || [];
        const timeValueItem = fieldsData.find(item => field_name === item.field_name);
        let result = '';
        await ServicesInstance.collect.getCheckTime({
            params: {
              collector_config_id: this.curCollect.collector_config_id,
            },
            data: {
              time_format,
              time_zone,
              data: timeValueItem?.value || '',
            },
          })
          .then(res => {
            this.timeCheckContent = '';
            result = true;
          })
          .catch(err => {
            this.timeCheckContent = err;
            result = false;
          });
        return result;
      },
      // 完成按钮
      finish(isCollect = false, callback) {
        assertValidForm(this.$refs.validateForm).then(async res => {
          if (res) {
            // 指定日志时间只在首次填写采集配置时校验；编辑已有采集项点下一步时跳过
            const editingExistingCollection =
              !this.isTempField &&
              !this.isSetEdit &&
              (this.isCleanField || ['edit', 'field', 'storage', 'masking'].includes(this.operateType));
            if (
              shouldValidateSpecifiedLogTime({
                specifiesLogTime: !this.formData.log_reporting_time,
                editingExistingCollection,
              })
            ) {
              const isValid = await this.requestCheckTime();
              if (!isValid) return;
            }
            const hideDeletedTable = this.$refs.fieldTable.hideDeletedTable.length;
            if (!this.formData.etl_params.retain_original_text && !hideDeletedTable) {
              this.messageError(this.$t('请完成字段清洗或者勾选“保留原始日志”, 否则接入日志内容将无法展示。'));
              callback?.(false);
              return;
            }
            // 清洗模板选择多业务时不能为空
            if (this.formData.visible_type === 'multi_biz' && !this.visibleBkBiz.length && this.isClearTemplate) {
              this.messageError(this.$t('可见类型为业务属性时，业务标签不能为空'));
              callback?.(false);
              return;
            }
            this.isChangingExpandDepth =
              this.isExtJsonExpandDepthEnabled &&
              !!this.formData.etl_params.retain_extra_json &&
              isExpandDepthChanged(
                this.expandDepthSelect,
                this.originExpandDepthSelect,
                this.originHadExtJsonConfig,
                this.originRetainExtraJson,
              );
            const confirmed = await this.confirmExpandDepthChange();
            if (!confirmed) {
              this.isChangingExpandDepth = false;
              callback?.(false);
              return;
            }
            // const promises = [this.checkStore()];
            const promises = [];
            // if (this.formData.etl_config !== 'bk_log_text') {
            promises.splice(1, 0, ...this.checkFieldsTable());
            // }
            Promise.all(promises).then(
              () => {
                this.checkEtlConfChnage(isCollect, callback);
              },
              validator => {
                callback?.(false);
                console.warn('保存失败', validator);
              },
            );
          }
        });
      },
      // 字段表格校验
      checkFieldsTable() {
        return this.$refs.fieldTable.validateFieldTable();
        // return this.formData.etl_config !== 'bk_log_text' ? this.$refs.fieldTable.validateFieldTable() : [];
      },
      leaveAfterSave() {
        if (this.disposed) return;
        this.$emit('change-submit', true);
        this.handleCancel();
      },
      handleCancel() {
        if (this.isSetEdit) {
          this.$emit('reset-page');
          return;
        }
        let routeName;
        const { backRoute, ...reset } = this.$route.query;
        if (backRoute) {
          routeName = backRoute;
        } else if (['edit', 'storage', 'masking'].includes(this.operateType)) {
          routeName = 'collection-item';
        } else {
          routeName = this.isCleanField ? 'log-clean-list' : 'log-clean-templates';
        }
        this.$router.push({
          name: routeName,
          query: {
            ...reset,
            spaceUid: useApplicationStore().spaceUid,
          },
        });
      },
      prevHandler() {
        this.$emit('step-change', this.curStep - 1);
      },
      // 即将前往高级清洗
      advanceHandler() {
        const h = this.$createElement;
        // const h = this.$createElement;
        showConfirmation({
          type: 'warning',
          title: this.$t('跳转到计算平台'),
          subHeader: h(
            'p',
            {
              style: {
                whiteSpace: 'normal',
                padding: '0 28px',
                color: 'var(--bk-text-body)',
              },
            },
            this.$t('高级清洗需要跳转到计算平台并终止当前流程，请确认是否继续跳转'),
          ),
          // okText: this.$t('直接下载'),
          confirmFn: () => {
            const id = this.curCollect.bkdata_data_id;
            const jumpUrl = `${window.BKDATA_URL}/#/data-hub-detail/clean/list/${id}/index`;
            window.open(jumpUrl, '_blank', 'noopener,noreferrer');
            this.$emit('change-submit', true);
            // 前往高级清洗刷新页
            this.$emit('change-clean');
          },
        });
      },
      // 获取详情
      getDetail() {
        // const tsStorageId = this.formData.storage_cluster_id;
        const {
          table_id,
          storage_cluster_id,
          table_id_prefix,
          etl_config,
          etl_params: etlParams,
          fields,
          index_set_id,
        } = this.curCollect;
        const option = { time_zone: '', time_format: '' };
        const copyFields = fields ? cloneDeep(fields) : [];
        copyFields.forEach(row => {
          row.value = '';
          if (row.is_delete) {
            const copyRow = Object.assign(cloneDeep(this.rowTemplate), row);
            Object.assign(row, copyRow);
          }
          if (row.option) {
            row.option = Object.assign({}, option, row.option || {});
          } else {
            row.option = Object.assign({}, option);
          }
        });
        this.params.etl_config = etl_config;
        Object.assign(this.params.etl_params, {
          separator_regexp: etlParams?.separator_regexp || '',
          separator: etlParams?.separator || '',
        });
        this.isUnmodifiable = !!(table_id || storage_cluster_id);
        this.fieldType = etl_config || 'bk_log_text';
        // /* eslint-enable */
        Object.assign(this.formData, {
          table_id,
          // storage_cluster_id,
          table_id_prefix,
          etl_config: this.fieldType,
          etl_params: Object.assign(
            {
              retain_original_text: true,
              separator_regexp: '',
              separator: '',
              retain_extra_json: false,
              original_text_is_case_sensitive: false,
              original_text_tokenize_on_chars: '',
              enable_retain_content: true,
              path_regexp: '',
              metadata_fields: [],
            },
            etlParams
              ? {
                  ...cloneDeep(etlParams),
                  metadata_fields: etlParams.metadata_fields || [],
                }
              : {},
          ),
          fields: copyFields.filter(item => !item.is_built_in),
        });
        this.initExpandDepthFromEtlParams(this.formData.etl_params);

        if (!this.copyBuiltField.length) {
          this.copyBuiltField = copyFields.filter(item => item.is_built_in);
        }
        if (this.curCollect.etl_config && this.curCollect.etl_config !== 'bk_log_text') {
          this.formatResult = true;
        }
        this.requestFields(index_set_id);
      },
      clickFile() {
        this.defaultSettings.isShow = true;
      },
      //  原始日志刷新
      refreshClick() {
        if (this.refresh) {
          this.getDataLog('logOriginRefresh');
        }
      },
      //  路径样例刷新
      pathRefreshClick() {
        if (this.refresh) {
          this.getDataLog('pathRefresh');
        }
      },
      viewStandard() {
        if (!this.formData.fields.length) return;
        this.dialogVisible = true;
      },
      copyText(data) {
        const createInput = document.createElement('input');
        createInput.value = data;
        document.body.appendChild(createInput);
        createInput.select(); // 选择对象
        document.execCommand('Copy'); // 执行浏览器复制命令
        createInput.style.display = 'none';
        TDesignMessage.success({ content: this.$t('复制成功'), offset: [0, 80] });
      },
      requestEtlPreview(type) {
        const { etl_config, etl_params } = this.params;
        /* eslint-disable */
        if (!this.logOriginal || !etl_config || etl_config === 'bk_log_text') return;
        if (etl_config === 'bk_log_regexp' && !etl_params.separator_regexp) return;
        if (etl_config === 'bk_log_delimiter' && !etl_params.separator) return;
        const requestId = ++this.previewRequestId;
        // 显式调试会先清空字段，需保留调试前的配置；自动预览则在返回时读取最新编辑。
        const debugFields = type ? null : this.$refs.fieldTable?.getData();
        this.isExtracting = type === 'init' ? !type : true;
        const etlParams = {};
        if (etl_config === 'bk_log_delimiter') {
          etlParams.separator = etl_params.separator;
        }
        if (etl_config === 'bk_log_regexp') {
          etlParams.separator_regexp = etl_params.separator_regexp;
        }

        let requestUrl;
        const urlParams = {};
        const data = {
          etl_config,
          etl_params: etlParams,
          data: this.logOriginal,
          bk_biz_id: useApplicationStore().bkBizId,
        };

        if (this.isTempField) {
          requestUrl = ServicesInstance.clean.getEtlPreview;
        } else {
          ((urlParams.collector_config_id = this.curCollect.collector_config_id),
            (requestUrl = ServicesInstance.collect.getEtlPreview));
        }
        const updateData = { params: urlParams, data };
        requestUrl(updateData)
          .then(res => {
            if (requestId !== this.previewRequestId || this.logOriginal !== data.data || this.params.etl_config !== etl_config) return;
            const newFields = debugFields ?? this.$refs.fieldTable?.getData() ?? [];
            // 以下为整个页面关键逻辑
            /**
             * 只有点击调试按钮，并且成功了，才会改变原有的fields列表，否则只是结果失败，不做任何操作
             */
            // value 用于展示右边的预览值 - 编辑进入时需要触发预览
            if (res.data && res.data.fields) {
              const dataFields = res.data.fields;
              const validFieldPattern = /^[A-Za-z_][0-9A-Za-z_]*$/;
              dataFields.forEach((item, itemIndex) => {
                if (item.field_name && !validFieldPattern.test(item.field_name)) {
                  item.field_name = JSON.stringify(item.field_name);
                }
                item.field_index = itemIndex + 1;
                item.verdict = judgeNumber(item.value);
              });
              const fields = this.formData.fields;
              if (!type) {
                // 只有点击了调试按钮，才能修改fields列表  // 原始日志更新值改边预览值
                if (!this.formData.etl_config || this.formData.etl_config !== etl_config || !newFields.length) {
                  // 如果没有提取方式 || 提取方式发生变化 || 不存在任何字段
                  const list = dataFields.reduce((arr, item) => {
                    const field = Object.assign({}, cloneReactiveData(this.rowTemplate), item);
                    arr.push(field);
                    return arr;
                  }, []);
                  this.formData.fields.splice(0, fields.length, ...list);
                } else {
                  // 否则 - 将对table已修改值-> newFields进行操作
                  if (etl_config === 'bk_log_json' || etl_config === 'bk_log_regexp') {
                    const list = dataFields.reduce((arr, item) => {
                      const child = newFields.find(field => {
                        // return  !field.is_built_in && (field.field_name === item.field_name || field.alias_name === item.field_name)
                        return !field.is_built_in && field.field_name === item.field_name;
                      });
                      item = child
                        ? Object.assign({}, child, item)
                        : Object.assign(cloneReactiveData(this.rowTemplate), item);
                      arr.push(item);
                      return arr;
                    }, []);
                    if (etl_config === 'bk_log_json') {
                      // json方式下已删除操作的需要拿出来合并到新的field列表里
                      const deletedFileds = newFields.reduce((arr, field) => {
                        if (field.is_delete && !dataFields.find(item => item.field_name === field.field_name)) {
                          arr.push(field);
                        }
                        return arr;
                      }, []);
                      list.splice(list.length, 0, ...deletedFileds);
                    }
                    this.formData.fields.splice(0, fields.length, ...list);
                  }

                  if (etl_config === 'bk_log_delimiter') {
                    // 分隔符逻辑较特殊，需要单独拎出来
                    let index = [];
                    newFields.forEach((item, idx) => {
                      // 找到最后一个field_name不为空的下标
                      if (item.field_name && !item.is_delete) {
                        index.push(item);
                      }
                    });

                    const list = [];
                    // 将标记为删除的字段过滤出来，并添加到 list 中
                    const deletedFileds = newFields.filter(item => item.is_delete);
                    list.splice(list.length, 0, ...deletedFileds); // 将已删除的字段存进数组
                    // 因为已过滤掉 is_delete 字段，故 field_index 和 dataFields 的对应关系并不严格
                    if (index.length) {
                      index.forEach((item, idx) => {
                        const child = dataFields[idx];
                        item.value = child ? child.value : '';
                        list.push(item);
                      });
                      // 处理 dataFields 中超出 index 范围的部分
                      if (dataFields.length > index.length) {
                        dataFields.slice(index.length).forEach(item => {
                          const newItem = Object.assign(cloneReactiveData(this.rowTemplate), item);
                          list.push(newItem);
                        });
                      }
                    } else {
                      dataFields.reduce((arr, item) => {
                        const field = Object.assign(cloneReactiveData(this.rowTemplate), item);
                        arr.push(field);
                        return arr;
                      }, list);
                    }
                    // list.sort((a, b) => a.field_index - b.field_index); // 按 field_index 大小进行排序
                    this.formData.fields.splice(0, fields.length, ...list);
                  }
                }
                this.formatResult = true; // 此时才能将结果设置为成功
                this.savaFormData();
              } else {
                // 仅做预览赋值操作，不改变结果
                newFields.forEach(field => {
                  const child = dataFields.find(item => {
                    if (etl_config === 'bk_log_json') {
                      return field.field_name === item.field_name;
                      // return  field.field_name === item.field_name || field.alias_name === item.field_name // 同上
                    } else {
                      return etl_config === 'bk_log_delimiter'
                        ? field.field_index === item.field_index
                        : field.field_name === item.field_name;
                    }
                  });
                  if (!field.is_built_in) {
                    field.value = child ? child.value : '';
                  }
                });
                this.formData.fields.splice(0, fields.length, ...newFields);
              }
              /* eslint-enable */
            } else {
              this.formatResult = false;
            }
          })
          .catch(() => {
            if (requestId === this.previewRequestId && !type) {
              // 原始日志内容修改不引发结果变更
              this.formatResult = false;
            }
          })
          .finally(() => {
            if (requestId !== this.previewRequestId) return;
            this.isExtracting = false;
            this.catchEtlConfig = this.params.etl_config;
          });
      },
      savaFormData() {
        this.formData.etl_config = this.params.etl_config;
        Object.assign(this.formData.etl_params, this.params.etl_params);
      },
      //  获取采样状态
      getDataLog(type) {
        const requestId = ++this.sampleRequestId;
        const log = this.logOriginal;
        const path = this.pathExample;
        const reset = this.isSetEdit && type === 'init';
        const refreshLog = reset || type === 'logOriginRefresh' || log === this.sampleBaseline.log;
        const refreshPath = reset || type === 'pathRefresh' || path === this.sampleBaseline.path;
        this.refresh = false;
        this.basicLoading = type === 'init';
        this.logOriginalLoding = type === 'logOriginRefresh';
        this.pathExampleLoading = type === 'pathRefresh';
        return ServicesInstance.source.dataList({
            params: {
              collector_config_id: this.curCollect.collector_config_id,
            },
          })
          .then(res => {
            if (requestId === this.sampleRequestId && res.data?.length) {
              this.copysText = Object.assign(res.data[0].etl, res.data[0].etl.items[0]) || {};
              const data = res.data[0];
              this.jsonText = data.origin || {};
              if (refreshPath && this.pathExample === path) {
                this.pathExample = this.jsonText.filename;
                this.sampleBaseline.path = this.pathExample;
              }
              if (refreshLog && this.logOriginal === log) {
                this.logOriginal = data.etl.data || '';
                this.sampleBaseline.log = this.logOriginal;
                if (this.logOriginal) this.requestEtlPreview(type);
              }
              this.copyBuiltField.forEach(item => {
                const fieldName = item.field_name;
                if (fieldName) {
                  if (Object.prototype.hasOwnProperty.call(item, 'value')) {
                    item.value = this.copysText[fieldName];
                  } else {
                    this.$set(item, 'value', this.copysText[fieldName]);
                  }
                }
              });
            }
          })
          .catch(() => {})
          .finally(() => {
            if (requestId !== this.sampleRequestId) return;
            if (type === 'init') this.basicLoading = false;
            this.logOriginalLoding = false;
            this.pathExampleLoading = false;
            this.refresh = true;
          });
      },
      visibleHandle(val) {
        this.deletedVisible = val;
      },
      // 模板弹窗确认
      handleTemplConfirm() {
        if (this.isSaveTempDialog) {
          if (this.saveTempName.trim() === '') {
            TDesignMessage("error", { content: this.$t('请输入模板名称') });
            return;
          }
          this.templateDialogVisible = false;
          this.fieldCollection(false);
        } else {
          if (!this.selectTemplate) {
            TDesignMessage("error", { content: this.$t('请选择清洗模板') });
            return;
          }

          // 应用模板设置
          const curTemp = this.templateList.find(temp => temp.clean_template_id === this.selectTemplate);
          this.formData.fields.splice(0, this.formData.fields.length);
          this.setTempDetail(curTemp);
          this.templateDialogVisible = false;
        }
      },
      // 打开保存/选择模板弹窗
      openTemplateDialog(isSave = false) {
        if (isSave) {
          // 保存模板前往检验
          this.finish(false);
          return;
        }

        // 新增清洗未选择采集项
        if ((this.isCleanField && !this.cleanCollector) || this.isSetDisabled) return;
        // 选择应用模板
        this.isSaveTempDialog = isSave;
        this.templateDialogVisible = true;
        ServicesInstance.clean.cleanTemplate({
            query: {
              bk_biz_id: this.bkBizId,
            },
          })
          .then(res => {
            if (res.data) {
              this.templateList = res.data;
              this.currentTemplateList = res.data;
            }
          });
      },
      // 保存模板
      handleSaveTemp() {
        this.isSaveTempDialog = true;
        this.templateDialogVisible = true;
      },
      async loadCollectorConfig(id, requestId) {
        try {
          await this.getCleanStash(id, requestId);
        } finally {
          // 即使没有拿到暂存配置，仍允许查看和刷新日志样例。
          if (requestId === this.collectorRequestId) await this.getDataLog('init');
        }
      },
      // 获取采集项清洗基础配置缓存 用于存储入库提交
      getCleanStash(id, requestId) {
        const pending = this.captureConfig();
        return ServicesInstance.clean.getCleanStash({
            params: {
              collector_config_id: id,
            },
          })
          .then(res => {
            if (requestId !== this.collectorRequestId || pending.hasChanges()) return;
            const untouched = !this.changeDetector.hasChanges();
            if (res.data) {
              const { clean_type: cleanType, etl_params: etlParams, etl_fields: etlFields } = res.data;
              this.formData.fields.splice(0, this.formData.fields.length);

              this.params.etl_config = cleanType;
              const logTimeOption = {};
              const previousStateFields = etlFields.map(item => {
                if (item.is_time) {
                  Object.assign(logTimeOption, {
                    log_reporting_time: false,
                    field_name: item.field_name,
                    time_format: item.option.time_format,
                    time_zone: item.option.time_zone,
                  });
                }
                return {
                  ...item,
                  participleState: item.tokenize_on_chars ? 'custom' : 'default',
                };
              });
              Object.assign(this.params.etl_params, {
                separator_regexp: etlParams.separator_regexp || '',
                separator: etlParams.separator || '',
              });
              this.fieldType = cleanType;
              this.enableMetaData = !!etlParams.path_regexp;

              Object.assign(this.formData, {
                etl_config: this.fieldType,
                etl_params: Object.assign(
                  {
                    retain_original_text: true,
                    separator_regexp: '',
                    separator: '',
                    retain_extra_json: false,
                    enable_retain_content: true,
                  },
                  etlParams
                    ? {
                        ...cloneReactiveData(etlParams),
                        metadata_fields: etlParams.metadata_fields || [],
                      }
                    : {},
                ),
                fields: previousStateFields,
                ...logTimeOption,
              });
              this.initExpandDepthFromEtlParams(this.formData.etl_params);
              if (etlParams.original_text_tokenize_on_chars) {
                this.originParticipleState = 'custom';
                this.defaultParticipleStr = etlParams.original_text_tokenize_on_chars;
              }
            }
            if (untouched) return this.$nextTick(() => this.changeDetector.captureBaseline());
          });
      },
      beginCollectorRequest() {
        this.sampleRequestId++;
        this.previewRequestId++;
        this.logOriginalLoding = false;
        this.pathExampleLoading = false;
        this.isExtracting = false;
        return ++this.collectorRequestId;
      },
      // 新建、编辑采集项时获取更新详情
      async setDetail(id, requestId = this.beginCollectorRequest()) {
        if (!id) return;
        this.basicLoading = true;
        const pending = this.captureConfig();
        return ServicesInstance.collect.details({
            params: { collector_config_id: id },
          })
          .then(async res => {
            if (requestId === this.collectorRequestId && res.data) {
              useCollectionStore().setCurCollect(res.data);
              if (pending.hasChanges()) return;
              const untouched = !this.changeDetector.hasChanges();
              this.getDetail();
              await this.$nextTick();
              if (requestId !== this.collectorRequestId) return;
              if (untouched) this.changeDetector.captureBaseline();
              await this.loadCollectorConfig(id, requestId);
            }
          })
          .finally(() => {
            if (requestId === this.collectorRequestId) this.basicLoading = false;
          });
      },
      // 新增、编辑清洗选择采集项
      async handleCollectorChange(id) {
        const requestId = this.beginCollectorRequest();
        this.basicLoading = true;
        // 先校验有无采集项管理权限
        const paramData = {
          action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
          resources: [
            {
              type: 'collection',
              id,
            },
          ],
        };
        const res = await checkPermission(useApplicationStore(), paramData, true);
        if (requestId !== this.collectorRequestId) return;
        if (res.isAllowed === false) {
          this.authPageInfo = res.data;
          this.basicLoading = false;
          return;
        }
        const curCollect = this.cleanCollectorList.find(item => {
          return item.collector_config_id.toString() === id.toString();
        });
        if (curCollect.create_clean_able || this.isEditCleanItem) {
          this.setAdvanceCleanTab(false);

          // 获取采集项详情
          await this.setDetail(id, requestId);
        } else {
          // 新增清洗且当前采集项已有基础清洗 则默认只能新增高级清洗
          useCollectionStore().setCurCollect(curCollect);
          this.setAdvanceCleanTab(true);
          this.basicLoading = false;
        }
      },
      // 采集项列表点击申请采集项目管理权限
      async applyProjectAccess(item) {
        this.$el.click(); // 手动关闭下拉
        const loading = this.showFullscreenLoading();
        try {
          const paramData = {
            action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
            resources: [
              {
                type: 'collection',
                id: item.collector_config_id,
              },
            ],
          };
          await requestPermission(useApplicationStore(), paramData, 'link');
        } catch (err) {
          console.warn(err);
        } finally {
          loading.hide();
        }
      },
      handleOpenDocument() {
        window.open(this.docUrl, '_blank', 'noopener,noreferrer');
      },
      /** 切换匹配模式 */
      handleSelectConfig(id) {
        if (this.params.etl_config === id) {
          return;
        }
        if (!this.isFinishCatchFrom) {
          this.catchFields = this.$refs.fieldTable.getData();
          this.isFinishCatchFrom = true;
        }
        this.params.etl_config = id;
        if (id === this.catchEtlConfig) {
          this.formData.fields = this.catchFields;
          this.isFinishCatchFrom = false;
          return;
        }
        this.handleBuiltField(false);
        this.formData.fields = []; // 切换匹配模式时需要清空字段
      },
      /** json格式新增字段 */
      addNewField() {
        const fields = cloneReactiveData(this.formData.fields);
        const newBaseFieldObj = {
          ...this.baseFieldObj,
          field_index: this.formData.fields.length + 1,
        };
        // 获取table表格编辑的数据 新增新的字段对象
        this.formData.fields.splice(0, fields.length, ...[...this.$refs.fieldTable.getData(), newBaseFieldObj]);
        this.deletedVisible = true;
        this.savaFormData();
      },
      handleChangeParticipleState(val) {
        this.formData.etl_params.original_text_tokenize_on_chars = val === 'custom' ? this.defaultParticipleStr : '';
      },
      /** 从 etl_params 回填解析层级；存量无配置时展示无限，不主动改写 */
      initExpandDepthFromEtlParams(etlParams = {}, { resetOrigin = true } = {}) {
        const params = etlParams && typeof etlParams === 'object' ? etlParams : {};
        const retainExtraJson = !!params.retain_extra_json;
        const publicConfig = pickPublicExtJsonConfig(params.ext_json_config);
        const hadConfig = !!publicConfig;
        const select = retainExtraJson
          ? toExpandDepthSelect(hadConfig ? publicConfig.expand_depth : null)
          : DEFAULT_EXPAND_DEPTH;

        this.expandDepthSelect = select;
        this.sessionLastExpandDepth = select;
        if (resetOrigin) {
          this.originHadExtJsonConfig = hadConfig;
          this.originRetainExtraJson = retainExtraJson;
          this.originExpandDepthSelect = hadConfig ? select : UNLIMITED_EXPAND_DEPTH;
        }
        this.expandDepthInited = true;
      },
      handleRetainExtraJsonChange(val) {
        if (!this.expandDepthInited || !this.isExtJsonExpandDepthEnabled) {
          return;
        }
        if (val) {
          this.expandDepthSelect = this.sessionLastExpandDepth ?? DEFAULT_EXPAND_DEPTH;
        } else {
          this.sessionLastExpandDepth = this.expandDepthSelect;
        }
      },
      handleExpandDepthSelected(val) {
        this.expandDepthSelect = val;
        this.sessionLastExpandDepth = val;
      },
      needConfirmExpandDepthChange() {
        if (!this.isExtJsonExpandDepthEnabled || !this.formData.etl_params?.retain_extra_json) {
          return false;
        }
        // 仅已生效的采集项调整层级时需要确认
        if (!this.isFinishCreateStep && !this.isCleanField && !this.isSetEdit) {
          return false;
        }
        return isExpandDepthChanged(
          this.expandDepthSelect,
          this.originExpandDepthSelect,
          this.originHadExtJsonConfig,
          this.originRetainExtraJson,
        );
      },
      confirmExpandDepthChange() {
        if (!this.needConfirmExpandDepthChange()) {
          return Promise.resolve(true);
        }
        const h = this.$createElement;
        return new Promise(resolve => {
          showConfirmation({
            type: 'warning',
            title: this.$t('确认调整动态字段解析层级？'),
            okText: this.$t('确认调整'),
            cancelText: this.$t('取消'),
            subHeader: h(
              'p',
              {
                style: {
                  whiteSpace: 'normal',
                  textAlign: 'left',
                  lineHeight: '20px',
                },
              },
              this.$t(
                '调整后系统将创建新的 ES 索引，仅影响配置生效后写入的数据。历史索引不会改变，因此不同时间段可检索的字段可能不完全一致。',
              ),
            ),
            confirmFn: () => resolve(true),
            cancelFn: () => resolve(false),
          });
        });
      },
      /** 传参需要的data */
      getSubmitParams(fieldsData = null) {
        const { etl_config: etlConfig, etl_params: etlParams, visible_type } = this.formData;
        if (!fieldsData) {
          fieldsData = this.formData.fields.map(item => {
            const { participleState, ...otherValue } = item;
            return otherValue;
          });
        }
        etlParams.metadata_fields =
          etlParams?.metadata_fields?.map(item => {
            item.metadata_type = 'path';
            return item;
          }) ?? [];
        const payload = {
          retain_original_text: etlParams.retain_original_text,
          original_text_is_case_sensitive: etlParams.original_text_is_case_sensitive ?? false,
          original_text_tokenize_on_chars: etlParams.original_text_tokenize_on_chars ?? '',
          retain_extra_json: etlParams.retain_extra_json ?? false,
          path_regexp: this.enableMetaData ? etlParams.path_regexp : null,
          enable_retain_content: etlParams.enable_retain_content,
          record_parse_failure: etlParams.enable_retain_content,
          metadata_fields: etlParams.metadata_fields,
        };
        if (
          shouldSubmitExtJsonConfig({
            retainExtraJson: !!payload.retain_extra_json,
            featureEnabled: this.isExtJsonExpandDepthEnabled,
            currentSelect: this.expandDepthSelect,
            originHadConfig: this.originHadExtJsonConfig,
            originRetainExtraJson: this.originRetainExtraJson,
          })
        ) {
          // 仅提交 expand_depth，不覆盖后台隐藏的 overflow_strategy
          payload.ext_json_config = {
            expand_depth: toSubmitExpandDepth(this.expandDepthSelect),
          };
        }
        const data = {
          clean_type: etlConfig,
          etl_params: {
            separator_regexp: etlParams.separator === 'bk_log_regexp' ? etlParams.separator_regexp : '',
            separator: etlParams.separator,
            ...payload,
          },
          etl_fields: fieldsData,
          visible_type,
        };
        return data;
      },
      // 表格内部持有编辑中的字段；只读取配置，不把异步预览值、内置字段或校验状态算作修改。
      getFieldChangeState() {
        const fields = this.$refs.fieldTable.tableList
          .filter(field => !field.is_built_in && !field.is_objectKey)
          .map(field => ({
            field_name: field.field_name,
            alias_name: field.alias_name,
            field_type: field.field_type,
            is_analyzed: field.is_analyzed,
            tokenize_on_chars: field.tokenize_on_chars,
            is_case_sensitive: field.is_case_sensitive,
            is_delete: field.is_delete,
            option: field.option,
          }));
        return {
          formData: { ...this.formData, fields },
          params: this.params,
          cleanCollector: this.cleanCollector,
          activePanel: this.activePanel,
          enableMetaData: this.enableMetaData,
          metaDataList: this.metaDataList,
          expandDepthSelect: this.expandDepthSelect,
          originParticipleState: this.originParticipleState,
          visibleBkBiz: this.visibleBkBiz,
          saveTempName: this.saveTempName,
        };
      },
      captureConfig() {
        const detector = createChangeDetector(() => this.getFieldChangeState());
        detector.captureBaseline();
        return detector;
      },
      prepareSave() {
        const submitted = this.captureConfig();
        const log = this.logOriginal;
        const path = this.pathExample;
        const previous = { ...this.sampleBaseline };
        return () => {
          this.changeDetector = submitted;
          if (this.sampleBaseline.log === previous.log) this.sampleBaseline.log = log;
          if (this.sampleBaseline.path === previous.path) this.sampleBaseline.path = path;
          // 在通知父组件或跳转前解除加载保护，不能等到 finally。
          this.basicLoading = false;
        };
      },
      getIsUpdateSubmitValue(leavingPage = false) {
        if (this.basicLoading) return leavingPage;
        return this.changeDetector.hasChanges() ||
          (leavingPage && (this.logOriginal !== this.sampleBaseline.log || this.pathExample !== this.sampleBaseline.path));
      },
      getNotParticipleFieldTableData() {
        const fieldsData = this.$refs.fieldTable.getData() || [];

        const { field_name: fieldName, time_zone: timeZone, time_format: timeFormat } = this.formData;
        const isReportingTime = this.formData.log_reporting_time;
        const result = fieldsData.map(item => {
          // 通用的删除操作
          delete item.participleState;

          if (isReportingTime) {
            // 当指定日志时间为日志上报时间时
            item.is_time = false;
            if (item.option) {
              item.option.time_zone = '';
              item.option.time_format = '';
            }
          } else if (item.field_name === fieldName) {
            // 当不是日志上报时间时
            item.is_time = true;
            if (item.option) {
              item.option.time_zone = timeZone;
              item.option.time_format = timeFormat;
            }
          }

          return item;
        });
        Object.assign(fieldsData, result);
        return fieldsData;
      },
      /** 获取fields */
      async requestFields(indexSetId) {
        if (!indexSetId || this.curCollect.storage_cluster_id === -1 || this.curCollect.storage_cluster_id === null) {
          return;
        }
        const requestId = this.collectorRequestId;
        const typeConversion = {
          keyword: 'string',
          long: 'string',
        };
        try {
          const res = await ServicesInstance.retrieve.getLogTableHead({
            params: {
              index_set_id: indexSetId,
            },
          });
          if (requestId !== this.collectorRequestId) return;
          this.fieldsObjectData = res.data.fields.filter(item => item.field_name.includes('.'));
          this.fieldsObjectData.forEach(item => {
            const name = item.field_name.split('.')[0];
            // flattened 边界字段保持类型，页面展示为「动态对象字段」，不继续挂载子 mapping
            if (item.field_type !== 'flattened') {
              item.field_type = typeConversion[item.field_type] || item.field_type;
            }
            item.is_objectKey = true;
            item.is_delete = false;

            this.addChildrenToBuiltField(this.copyBuiltField, item, name);
            this.addChildrenToBuiltField(this.formData.fields, item, name);
          });
        } catch (err) {
          console.warn(err);
        }
      },
      deleteField(field) {
        this.formData.fields = this.formData.fields.filter(item => item.field_index !== field.field_index);
        this.formData.fields.forEach((item, index) => {
          item.field_index = index + 1;
        });
      },
      addChildrenToBuiltField(builtFieldList, item, name) {
        const fieldName = name.split('.')[0].replace(/^_+|_+$/g, '');
        builtFieldList.forEach(builtField => {
          // 动态对象边界字段（flattened）不再递归挂载内部 mapping 字段
          if (builtField.field_type === 'flattened') {
            return;
          }
          if (builtField.field_type === 'object' && fieldName === builtField.field_name?.split('.')[0]) {
            if (!Array.isArray(builtField.children)) {
              builtField.children = [];
              this.$set(builtField, 'expand', false);
            }
            builtField.children.push(item);
          }
        });
      },
      // 切换后time_unix字段后，取消上次time_unix标识
      changeFieldName(val, oldVal) {
        this.fieldNameList.forEach(item => {
          if (item.field_name === oldVal) {
            item.is_time = false;
          }
        });
      },
    },
  };
</script>

<style lang="scss">
@use '@/shared/styles/mixins/clearfix' as *;
  @use '@/shared/styles/space-tag-option' as *;
  /* stylelint-disable no-descending-specificity */
  .step-field-container {
    min-width: 950px;
    max-height: 100%;
    padding: 0 42px 42px;
    overflow: auto;
  }

  .step-field {
    .king-alert {
      margin: 30px auto -28px;
    }

    .collector-select {
      display: flex;
      align-items: center;
      margin: 50px 0 -26px;

      label {
        margin-right: 16px;
        font-size: 12px;
        color: var(--bk-text-body);
      }
    }

    .origin-log-config {
      font-size: 12px;
      color: var(--bk-text-body);

      .title {
        display: inline-block;
        margin: 24px 0 8px 0;
      }

      label {
        margin-right: 24px;
        font-size: 12px;
      }

      .select-container {
        margin-top: 15px;
      }

      .flex-box,
      %flex-box {
        display: flex;
        align-items: center;
        justify-content: start;
      }

      .select-title {
        justify-content: center;
        // width: 52px;
        height: 32px;
        padding: 0 8px;
        background: #fafbfd;
        border: 1px solid var(--bk-border-form);
        border-radius: 2px 0 0 2px;
        transform: translateX(1px);

        @extend %flex-box;
      }

      .origin-select-custom {
        width: 110px;
      }

      .log-time-select {
        width: 200px;
        margin-right: 10px;
      }

      .bk-select-name {
        padding: 0 22px 0 10px;
      }

      .t-input__wrap {
        display: inline-block;
      }
    }

    .path-refresh-icon {
      margin-left: 12px;
      font-size: 17px;
      cursor: pointer;
    }

    .step-field-title {
      width: 100%;
      padding-top: 36px;
      padding-bottom: 10px;
      margin-bottom: 20px;
      font-size: 14px;
      font-weight: 600;
      color: var(--bk-text-body);
      border-bottom: 1px solid var(--bk-border-strong);
    }

    .switcher-tips {
      position: absolute;
      top: 20px;
      font-size: 12px;
      color: var(--bk-text-caption);
    }

    .expand-depth-form-item {
      .expand-depth-config {
        display: flex;
        flex-direction: column;
        align-items: flex-start;
      }

      .expand-depth-select {
        width: 200px;
      }

      .expand-depth-tips {
        margin: 8px 0 0;
        font-size: 12px;
        line-height: 20px;
        color: var(--bk-text-caption);
      }

      .expand-depth-alert {
        width: 520px;
        margin-top: 12px;
      }

      .expand-depth-example-btn {
        margin-top: 8px;
        padding: 0;
        font-size: 12px;
      }
    }

    .expand-depth-option {
      display: flex;
      flex-direction: column;
      padding: 2px 0;
      line-height: 18px;

      .expand-depth-option-name {
        color: var(--bk-text-body);
      }

      .expand-depth-option-desc {
        font-size: 12px;
        color: var(--bk-text-caption);
      }
    }

    .text-nav {
      display: inline-block;
      font-size: 12px;
      font-weight: normal;
      color: var(--bklog-brand-primary);

      span {
        margin-left: 10px;
        cursor: pointer;
      }
    }

    .t-input__wrap .control-icon {
      top: 18px;
    }

    .t-size-s {
      width: 36px;
      height: 20px;

      &::after {
        width: 16px;
        height: 16px;
      }

      &.is-checked:after {
        margin-left: -18px;
      }
    }

    .tips {
      margin-left: 8px;
      font-size: 12px;
      line-height: 32px;
      color: #aeb0b7;
    }

    .form-div {
      display: flex;
      margin: 20px 0;

      .form-inline-div {
        white-space: nowrap;

        .bk-form-content {
          display: flex;
          flex-wrap: nowrap;
        }
      }

      .prefix {
        min-width: 80px;
        margin-right: 8px;
        font-size: 14px;
        line-height: 32px;
        color: #858790;
        text-align: right;
      }
    }

    .field-method-head {
      top: -34px;
      margin: 0 0 10px 0;

      @include clearfix;

      .field-method-link {
        margin-left: 16px;
      }

      .toggle-icon {
        margin-right: 4px;
        color: var(--bklog-brand-primary);
        cursor: pointer;
      }

      .table-setting {
        display: flex;
        align-items: center;
        line-height: 18px;
      }

      .disabled-setting {
        .bk-label,
        .toggle-icon,
        .visible-deleted-text,
        .field-method-link {
          color: var(--bk-text-disabled);
        }

        .toggle-icon,
        .field-method-link {
          cursor: not-allowed;
        }
      }
    }

    .field-template-head {
      padding-bottom: 20px;
      border-bottom: 1px solid var(--bk-border-strong);
    }

    .field-method-title {
      margin: 0;
      font-size: 14px;
      font-weight: normal;
      line-height: 20px;
      color: #7a7c85;
    }

    .field-text {
      position: relative;
      top: 10px;
      margin-right: 22px;
      font-size: 14px;
      font-weight: 600;
      color: var(--bk-text-body);
    }

    .bk-tab-label-wrapper .bk-tab-label-item .bk-tab-label {
      font-size: 12px;
    }

    .field-method-tab.bk-tab-unborder-card {
      .bk-tab-label-list .bk-tab-label-item {
        min-width: 80px;
      }

      .bk-tab-section {
        display: none;
      }
    }

    .field-step {
      .step-text {
        font-size: 14px;
        color: var(--bk-text-body);
      }

      .template-text {
        font-size: 12px;
        color: var(--bklog-brand-primary);
        cursor: pointer;
      }

      .template-disabled {
        color: var(--bk-text-disabled);
        cursor: not-allowed;
      }

      .field-button-group {
        display: flex;
        align-items: center;
        margin: 10px 0 0;

        .bklog-button {
          font-size: 12px;
        }
      }

      .bklog-icon {
        font-size: 16px;
      }

      .documentation {
        margin-left: 15px;
      }
    }

    .view-log-btn {
      position: relative;
      top: 20px;
      left: -94px;
      font-size: 12px;
      color: var(--bklog-brand-primary);
      cursor: pointer;

      &.disabled {
        color: var(--bk-text-disabled);
        cursor: not-allowed;
      }
    }

    .log-textarea {
      position: relative;
      margin-top: -20px;

      .t-textarea__inner {
        padding-right: 40px;
      }

      .log-textarea-refresh {
        position: absolute;
        top: 4px;
        right: 4px;
      }
    }

    .field-method-result {
      margin-top: 10px;
    }

    .add-field-container {
      display: flex;
      align-items: center;
      height: 40px;
      padding-left: 4px;
      border: 1px solid var(--bk-border-strong);
      border-top: none;
      border-bottom: 1.5px solid var(--bk-border-strong);
      border-radius: 0 0 2px 2px;
      transform: translateY(-1px);

      .text-btn {
        display: flex;
        align-items: center;
        cursor: pointer;

        .text,
        .icon {
          font-size: 22px;
          color: var(--bklog-brand-primary);
        }

        .text {
          font-size: 12px;
        }
      }
    }

    .field-method-cause {
      margin-bottom: 20px;

      @include clearfix;
    }

    .debug-btn {
      margin-left: 12px;
      color: var(--bklog-brand-primary);
      background: var(--bklog-surface);

      &:hover {
        color: var(--bk-text-reverse);
      }
    }

    .field-method-regex {
      margin-top: 10px;

      .regex-btn {
        position: absolute;
        top: 0;
        right: 0;
      }
    }

    .textarea-wrapper {
      position: relative;
      width: 100%;
    }

    .mimic-textarea {
      width: 100%;
      min-height: 72px;
      padding: 6px 10px;
      margin: 0;
      font-size: 12px;
      line-height: 1.5;
      color: transparent;
      white-space: pre-wrap;
      outline: none;
    }

    .regex-textarea {
      position: absolute;
      top: 0;
      left: 0;
      width: 100%;
      height: 100%;

      .bk-textarea-wrapper {
        height: 100%;
      }

      textarea {
        height: 100%;
        overflow: hidden;
      }
    }

    .hot-data-form-item {
      .bk-form-content {
        display: flex;
        align-items: center;

        .disable-tips {
          margin-left: 10px;
          font-size: 12px;
          color: var(--bk-text-body);

          a {
            color: var(--bklog-brand-primary);
          }
        }
      }
    }

    .form-item-flex {
      display: flex;

      .bk-label {
        width: auto;
        padding: 0;
        font-size: 12px;
        line-height: 20px;
        color: var(--bk-text-body);

        &.has-desc > span {
          margin-right: 20px;
          cursor: pointer;
          border-bottom: 1px dashed #d8d8d8;
        }
      }

      .bk-form-content {
        flex: 1;
        margin: 0 0 0 10px;
        font-size: 0;
      }
    }

    .visible-deleted-text {
      font-size: 12px;
      color: var(--bk-text-body);
    }

    .format-error {
      font-size: 12px;
      color: #ea3636;
    }

    .log-style {
      height: 82px;

      .bk-form-textarea:focus {
        /* stylelint-disable-next-line declaration-no-important */
        background-color: var(--bk-text-strong) !important;
        border-radius: 2px;
      }

      .bk-textarea-wrapper {
        border: none;
      }
    }

    .advance-clean-step-container {
      display: flex;
      margin-top: 40px;

      .image-content {
        display: flex;
        align-items: center;
        justify-content: center;
        height: 200px;
      }

      .icon-angle-double-right-line {
        margin: 110px 30px 0;
        color: rgba(105, 157, 244, 0.9);
        opacity: 0.9;
      }

      .step-num {
        margin-right: 8px;

        /* stylelint-disable-next-line font-family-no-missing-generic-family-keyword */
        font-family: Impact, Impact-Regular;
        font-size: 24px;
        line-height: 29px;
        color: #a3c5fd;
      }

      .step-description {
        width: 320px;
        margin-top: 26px;
        font-size: 14px;
        line-height: 20px;
        color: var(--bk-text-body);
      }

      .remark {
        margin-top: 20px;
        font-size: 12px;
        color: var(--bk-text-caption);
      }

      .link {
        color: var(--bklog-brand-primary);
        cursor: pointer;

        span {
          margin-left: 4px;
        }
      }
    }

    .form-button {
      margin-top: 28px;
    }
  }

  .log-time-field {
    /* stylelint-disable-next-line declaration-no-important */
    margin-top: 0px !important;

    .bk-form-content {
      /* stylelint-disable-next-line declaration-no-important */
      margin-left: 0 !important;
    }
  }

  .standard-field-table {
    max-height: 464px;
    padding-bottom: 14px;
    overflow-x: hidden;
    overflow-y: auto;

    .preview-panel-right {
      width: 350px;
    }
  }

  .json-text-style {
    color: var(--bk-text-disabled);
    background-color: var(--bk-text-strong);
  }

  .option-slot-container {
    min-height: 32px;
    padding: 8px 0;
    line-height: 14px;

    &.no-authority {
      display: flex;
      align-items: center;
      justify-content: space-between;
      color: var(--bk-text-disabled);
      cursor: not-allowed;

      .text {
        width: calc(100% - 56px);
      }

      .apply-text {
        display: none;
        flex-shrink: 0;
        color: var(--bklog-brand-primary);
        cursor: pointer;
      }

      &:hover .apply-text {
        display: flex;
      }
    }
  }

  .template-list-wrap {
    display: flex;
    flex-wrap: wrap;
    margin-top: 10px;

    .template-item {
      max-width: 430px;
      padding: 7px 15px;
      margin: 0 10px 10px 0;
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
      cursor: pointer;
      background-color: #f0f1f5;
      border: 1px solid transparent;

      &:hover,
      &:focus,
      &.active {
        color: var(--bklog-brand-primary);
        border: 1px solid var(--bklog-brand-primary);
      }
    }
  }

  .expand-depth-example-dialog {
    .expand-depth-example-content {
      .example-block {
        margin-bottom: 16px;
      }

      .example-label {
        margin-bottom: 8px;
        font-size: 12px;
        font-weight: 600;
        color: var(--bk-text-body);
      }

      .example-code {
        padding: 12px;
        margin: 0;
        overflow: auto;
        font-size: 12px;
        line-height: 20px;
        color: var(--bk-text-body);
        word-break: break-all;
        white-space: pre-wrap;
        background: #f5f7fa;
        border-radius: 2px;
      }

      .example-note {
        margin: 8px 0 0;
        font-size: 12px;
        color: var(--bk-text-caption);
      }
    }
  }
</style>
