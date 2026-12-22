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
  <div class="cluster-table">
    <rule-top-tools
      ref="ruleTopToolsRef"
      v-model:value="rulesList"
      @show-table-loading="showTableLoading()"
    />
    <div
      class="cluster-table"
      data-test-id="LogCluster_div_rulesTable"
    >
      <div class="table-row flbc">
        <div class="row-left">
          <div class="row-left-index">{{ $t('序号') }}</div>
          <div class="row-left-regular">{{ $t('正则表达式') }}</div>
        </div>
        <div class="row-right flbc">
          <div>{{ $t('占位符') }}</div>
          <div>{{ $t('操作') }}</div>
        </div>
      </div>

      <div
        v-if="tableLoading || rulesList.length > 0"
        v-loading="{ loading: tableLoading, indicator: renderFieldListSkeleton }"
        :class="{ 'is-initial-loading': tableLoading && !rulesList.length }"
      >
        <vue-draggable
          v-if="rulesList.length > 0"
          v-bind="dragOptions"
          v-model="rulesList"
          item-key="__Index__"
        >
          <template #item="{ element: item, index }">
            <li
              class="table-row table-row-li flbc"
            >
              <div class="row-left">
                <div class="row-left-index">
                  <span class="icon bklog-icon bklog-drag-dots"></span><span>{{ index }}</span>
                </div>
                <div class="regular-container">
                  <register-column
                    :context="Object.values(item)[0]"
                    :root-margin="'-180px 0px 0px 0px'"
                  >
                    <cluster-event-popover
                      :is-cluster="false"
                      :placement="'top'"
                      @event-click="() => handleMenuClick(item)"
                    >
                      <span class="row-left-regular"> {{ Object.values(item)[0] }}</span>
                    </cluster-event-popover>
                  </register-column>
                </div>
              </div>
              <div class="row-right flbc">
                <div>
                  <span
                    :ref="`placeholder-${index}`"
                    class="row-right-item"
                    >{{ Object.keys(item)[0] }}</span
                  >
                </div>
                <div class="rule-btn">
                  <t-button :variant="(true) ? 'text' : ('base')"
                    style="margin-right: 10px"
                    :disabled="!globalEditable"
                    theme="primary"
                    
                    @click="clusterAddRule(index)"
                  >
                    {{ $t('添加') }}
                  </t-button>
                  <t-button :variant="(true) ? 'text' : ('base')"
                    style="margin-right: 10px"
                    :disabled="!globalEditable"
                    theme="primary"
                    
                    @click="clusterEdit(index)"
                  >
                    {{ $t('编辑') }}
                  </t-button>
                  <TPopup
                    :visible="deleteRuleIndex === index"
                    :disabled="!globalEditable"
                    attach="body"
                    placement="bottom"
                    trigger="click"
                    show-arrow
                    overlay-class-name="config-item"
                    :popper-options="{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }"
                    @visible-change="visible => handleDeleteVisibleChange(index, visible)"
                  >
                    <t-button :variant="(true) ? 'text' : ('base')"
                      :disabled="!globalEditable"
                      theme="primary"
                      
                    >
                      {{ $t('删除') }}
                    </t-button>
                    <template #content>
                      <div>
                        <div class="popover-slot">
                          <span>{{ $t('确定要删除当前规则？') }}</span>
                          <div class="popover-btn">
                            <t-button :variant="(true) ? 'text' : ('base')"
                              
                              @click="clusterRemove(index)"
                            >
                              {{ $t('确定') }}
                            </t-button>
                            <t-button :variant="(true) ? 'text' : ('base')"
                              theme="danger"
                              
                              @click="handleDeleteVisibleChange(index, false)"
                            >
                              {{ $t('取消') }}
                            </t-button>
                          </div>
                        </div>
                      </div>
                    </template>
                  </TPopup>
                </div>
              </div>
            </li>
          </template>
        </vue-draggable>
      </div>
      <div
        v-else
        class="no-cluster-rule"
      >
        <empty-status
          :show-text="false"
          empty-type="empty"
        >
          <div>{{ $t('暂无聚类规则') }}</div>
        </empty-status>
      </div>
    </div>
    <!-- 原始日志 -->
    <div
      v-log-click-outside="handleClickOutSide"
      :class="{ 'debug-container': true, 'is-hidden': !isClickAlertIcon }"
    >
      <div
        class="debug-tool"
        @click="handleClickDebugButton"
      >
        <i :class="{ 'bk-icon icon-play-shape': true, 'is-active': isClickAlertIcon }"></i>
        <span>{{ $t('调试工具') }}</span>
      </div>

      <div class="debug-input-box">
        <t-alert data-v2-display="alert"
          v-if="isChangeRule"
          :theme="'warning'"
          :message="$t('当前聚类规则有更变，请调试后进行保存')"
        ></t-alert>
        <div class="fl-jfsb mt18">
          <p style="height: 32px">{{ $t('原始日志') }}</p>
          <t-button
            style="min-width: 48px"
            :class="logOriginal !== '' && !!rulesList.length ? 'btn-hover' : ''"
            :disabled="!globalEditable || !logOriginal || !rulesList.length"
            :loading="debugRequest"
            size="small"
            @click="debugging"
          >
            {{ $t('调试') }}
          </t-button>
        </div>

        <div class="log-style">
          <t-textarea
            v-model.trim="logOriginal"
            :style="{
              'background-color': 'var(--bk-text-strong)',
              height: '100px',
              'line-height': '24px',
              color: 'var(--bk-text-disabled)',
              borderRadius: '2px',
            }"
            :disabled="!globalEditable || logOriginalRequest"
            :autosize="{ minRows: 3, maxRows: 3 }"
            placeholder=" "
          />
        </div>
        <!-- 效果 -->
        <div class="mt18">
          <p style="height: 32px">{{ $t('效果预览') }}</p>
          <div
            v-loading="{ loading: debugRequest, size: 'small', indicator: renderCodeSampleSkeleton }"
            class="effect-container"
          >
            <text-highlight
              style="word-break: break-all"
              class="monospace-text"
              :queries="getHeightLightList(effectOriginal)"
            >
              {{ effectOriginal }}
            </text-highlight>
          </div>
        </div>
        <div
          class="fl-jfsb"
          style="margin-top: 10px"
        >
          <span></span>
          <div v-if="isChangeRule">
            <t-button
              :theme="'primary'"
              :class="logOriginal !== '' && !!rulesList.length ? 'btn-hover' : ''"
              :disabled="!globalEditable || !logOriginal || !rulesList.length || !effectOriginal"
              :loading="submitLading"
              @click="submitRuleChange"
            >
              {{ $t('保存') }}
            </t-button>
            <t-button theme="default" @click="() => (isClickAlertIcon = false)">
              {{ $t('取消') }}
            </t-button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>
<script>
  import { Popup as TPopup } from 'tdesign-vue-next';
  import { renderFieldListSkeleton, renderCodeSampleSkeleton } from '@/shared/ui/loading/list-skeleton';
  import { ServicesInstance } from '@/platform/services';

  import { copyMessage, base64Encode } from '@/shared/lib/util';
  import EmptyStatus from '@/shared/ui/empty-status/index';
  import RegisterColumn from '@/features/retrieval/classic/result-comp/register-column';
  import ClusterEventPopover from '@/features/retrieval/classic/result-table-panel/log-clustering/components/cluster-event-popover';
  import TextHighlight from '@/shared/ui/text-highlight';
  import VueDraggable from 'vuedraggable-vue3';
  import RuleTopTools from './component/rule-top-tools.vue';

  export default {
  emits: ["debug-request-change","debugRequestChange","submit-rule","submitRule"],

    components: {
      TPopup,
      VueDraggable,
      ClusterEventPopover,
      RegisterColumn,
      EmptyStatus,
      TextHighlight,
      RuleTopTools,
    },
    props: {
      globalEditable: {
        type: Boolean,
        default: true,
      },
      tableStr: {
        type: String,
        require: true,
      },
      cleanConfig: {
        type: Object,
        require: true,
      },
      submitLading: {
        type: Boolean,
        default: true,
      },
      maxLogLength: {
        type: Number,
      },
    },
    data() {
      return {
        rulesList: [],
        tableLoading: false,
        logOriginal: '', // 日志源
        effectOriginal: '',
        isShowAddRule: false, // 是否展开添加规则弹窗
        editRulesIndex: 0, // 当前编辑的index
        isDetection: false, // 是否在检测
        debugRequest: false, // 调试中
        isClickAlertIcon: false,
        isChangeRule: false,
        logOriginalRequest: false, // 原始日志是否正在请求
        isFirstInitLogOrigin: false, // 是否第一次点击调试工具按钮
        dragOptions: {
          animation: 150,
          tag: 'ul',
          handle: '.bklog-drag-dots',
          'ghost-class': 'sortable-ghost-class',
        },
        deleteRuleIndex: null,
      };
    },
    watch: {
      tableStr: {
        handler(val) {
          this.rulesList = this.$refs.ruleTopToolsRef.base64ToRuleArr(val);
        },
      },
      debugRequest(val) {
        this.$emit('debug-request-change', val);
      },
    },
    beforeDestroy() {
      this.$emit('debug-request-change', false);
    },
    methods: {
      renderFieldListSkeleton,
      renderCodeSampleSkeleton,
      clusterEdit(index) {
        this.$refs.ruleTopToolsRef.clusterEdit(index);
      },
      clusterAddRule(index) {
        this.$refs.ruleTopToolsRef.clusterAddRule(index);
      },
      handleDeleteVisibleChange(index, visible) {
        if (visible) this.deleteRuleIndex = index;
        else if (this.deleteRuleIndex === index) this.deleteRuleIndex = null;
      },
      clusterRemove(index) {
        this.handleDeleteVisibleChange(index, false);
        this.rulesList.splice(index, 1);
        this.showTableLoading();
      },
      ruleArrToBase64(arr = []) {
        arr.length === 0 && (arr = this.rulesList);
        try {
          const ruleNewList = arr.reduce((pre, cur) => {
            const key = Object.keys(cur)[0];
            const val = Object.values(cur)[0];
            const rulesStr = JSON.stringify(`${key}:${val}`);
            pre.push(rulesStr);
            return pre;
          }, []);
          const ruleArrStr = `[${ruleNewList.join(' ,')}]`;
          return base64Encode(ruleArrStr);
        } catch {
          return '';
        }
      },
      debugging() {
        this.debugRequest = true;
        this.effectOriginal = '';
        const predefinedVariables = this.ruleArrToBase64(this.rulesList);
        const query = {
          input_data: this.logOriginal,
          predefined_varibles: predefinedVariables,
          max_log_length: this.maxLogLength,
        };
        ServicesInstance.logClustering.debug({ data: { ...query } })
          .then(res => {
            this.effectOriginal = res.data;
          })
          .finally(() => {
            this.debugRequest = false;
          });
      },
      handleClickDebugButton() {
        this.isClickAlertIcon = !this.isClickAlertIcon;
        // 请求了一次原始日志后就不再请求
        if (!this.isFirstInitLogOrigin) {
          this.getLogOriginal();
        }
        this.isFirstInitLogOrigin = true;
      },
      /**
       * @desc: 获取原始日志内容
       */
      getLogOriginal() {
        const {
          extra: { collector_config_id: collectorConfigId },
        } = this.cleanConfig;
        if (!collectorConfigId) return;
        this.logOriginalRequest = true;
        ServicesInstance.source.dataList({
            params: {
              collector_config_id: collectorConfigId,
            },
          })
          .then(res => {
            if (res.data?.length) {
              const data = res.data[0];
              this.logOriginal = data.etl.data || '';
            }
          })
          .catch(() => {})
          .finally(() => {
            this.logOriginalRequest = false;
          });
      },
      handleMenuClick(item) {
        copyMessage(Object.values(item)[0]);
      },
      showTableLoading() {
        this.tableLoading = true;
        setTimeout(() => {
          this.tableLoading = false;
        }, 500);
      },
      getHeightLightList(str) {
        return str.match(/#.*?#/g) || [];
      },
      submitRuleChange() {
        this.$emit('submit-rule');
      },
      handleClickOutSide() {
        this.isClickAlertIcon = false;
      },
      getRuleType() {
        return this.$refs.ruleTopToolsRef.ruleType;
      },
      getTemplateID() {
        return this.$refs.ruleTopToolsRef.templateRule;
      },
      initSelect(v) {
        this.$refs.ruleTopToolsRef.initTemplateSelect(v);
      },
    },
  };
</script>
<style lang="scss" scoped>
  @use '@/shared/styles/mixins/flex.scss' as *;

  .cluster-table {
    .is-initial-loading {
      min-height: var(--bklog-table-skeleton-min-height);
    }

    .debug-container {
      position: fixed;
      bottom: 0;
      left: 0;
      z-index: var(--bklog-z-dropdown);
      width: 100%;
      min-width: 1460px;
      height: 460px;
      background: var(--bklog-surface);
      transition: bottom 0.3s;

      .debug-tool {
        display: flex;
        align-items: center;
        width: 100%;
        height: 40px;
        padding-left: 26px;
        font-size: 14px;
        color: var(--bk-text-strong);
        cursor: pointer;
        background: var(--bklog-surface-component);
        box-shadow: 0 -1px 0 0 var(--bk-border-strong);

        .icon-play-shape {
          margin-right: 4px;
          font-size: 12px;
          transition: transform 0.3s;
          transform: scale(0.8);
        }

        .is-active {
          transform: scale(0.8) rotateZ(90deg);
        }
      }

      .debug-input-box {
        max-width: 1020px;
        padding: 15px 40px;
        margin: 0 auto;

        .debug-alert {
          margin: 8px 0;
        }
      }

      .effect-container {
        height: 100px;
        padding: 5px 10px;
        overflow-y: auto;
        font-size: 12px;
        line-height: 24px;
        color: #000;
        background: var(--bklog-surface-disabled);
        border: 1px solidvar(--bk-border-strong);
        border-radius: var(--bklog-standard-control-radius);
      }

      &.is-hidden {
        bottom: -418px;
      }
    }

    .table-row {
      min-height: 44px;
      font-size: 12px;
      background-color: var(--bklog-surface-disabled);
      border-bottom: 1px solid var(--bk-border-strong);

      .icon {
        margin: 0 10px 0 4px;
      }

      .bklog-drag-dots {
        width: 16px;
        font-size: 14px;
        color: var(--bk-text-caption);
        text-align: left;
        cursor: move;
        opacity: 0;
        transition: opacity 0.2s linear;
      }

      &.sortable-ghost-class {
        background: var(--bk-color-brand-06);
        transition: background 0.2s linear;
      }

      &:hover {
        background: var(--bk-color-brand-06);
        transition: background 0.2s linear;

        .bklog-drag-dots {
          opacity: 1;
          transition: opacity 0.2s linear;
        }
      }

      &.table-row-li {
        background-color: var(--bklog-surface);
        transition: background 0.3s;

        &:hover {
          background-color: var(--bklog-surface-component);
        }
      }

      .row-left {
        display: flex;
        align-items: center;

        .row-left-index {
          width: 80px;
          margin-left: 14px;
        }

        .regular-container {
          width: 600px;
          padding: 2px 10px 2px 2px;
          word-break: break-all;

          .row-left-regular {
            cursor: pointer;
          }
        }
      }

      .row-right > div {
        width: 120px;

        .row-right-item {
          display: inline-block;
          word-break: break-all;
        }

        .t-button--variant-text {
          font-size: var(--bklog-font-body, 12px);
        }
      }
    }

    .no-cluster-rule {
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      height: 200px;
      border-bottom: 1px solid var(--bk-border-strong);

      .icon-empty {
        font-size: 80px;
        color: #c3cdd7;
      }
    }

    .log-style {
      height: 100px;

      :deep(.bk-form-textarea:focus) {
        /* stylelint-disable-next-line declaration-no-important */
        background-color: var(--bk-text-strong) !important;
        border-radius: var(--bklog-standard-control-radius);
      }

      :deep(.bk-form-textarea[disabled]) {
        /* stylelint-disable-next-line declaration-no-important */
        background-color: var(--bk-text-strong) !important;
        border-radius: var(--bklog-standard-control-radius);
      }

      :deep(.bk-textarea-wrapper) {
        border: none;
      }
    }

    .fl-jfsb {
      @include flex-justify(space-between);
    }

    .mt18 {
      margin-top: 18px;
    }
  }

  .config-item {
    .popover-slot {
      padding: 8px 8px 4px;

      .popover-btn {
        margin-top: 6px;
        text-align: right;
      }
    }
  }

  .flbc {
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
</style>
