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
  <div :class="['handle-content', { 'fix-content': showAllHandle, 'origin-content': logType === 'origin' }]">
    <template v-if="!isUnionSearch">
      <button
        v-log-tooltip="{ allowHtml: true, content: '#realTimeLog-html', delay: 500, disabled: isActiveLog }"
        :class="['handle-item', { 'is-disable': !isActiveLog }]"
        type="button"
        @click.stop="handleCheckClick('realTimeLog', isActiveLog)"
        @mousedown.prevent
        @mouseup.stop
      >
        <span class="icon bklog-icon bklog-shishirizhi" />
        <span class="handle-label">{{ $t('实时') }}</span>
      </button>
      <span class="handle-divider" />
      <button
        v-log-tooltip="{ allowHtml: true, content: '#contextLog-html', delay: 500, disabled: isActiveLog }"
        :class="['handle-item', { 'is-disable': !isActiveLog }]"
        type="button"
        @click.stop="handleCheckClick('contextLog', isActiveLog)"
        @mousedown.prevent
        @mouseup.stop
      >
        <span class="icon bklog-icon bklog-shangxiawen" />
        <span class="handle-label">{{ $t('上下文') }}</span>
      </button>
      <template v-if="isActiveWebConsole && !isMonitorApm">
        <span class="handle-divider" />
        <button
          v-log-tooltip="{ allowHtml: true, content: '#webConsole-html', delay: 500, disabled: isCanClickWebConsole }"
          :class="['handle-item', { 'is-disable': !isCanClickWebConsole }]"
          type="button"
          @click.stop="handleCheckClick('webConsole', isCanClickWebConsole)"
          @mouseup.stop
        >
          <span class="icon bklog-icon bklog-consola" />
          <span class="handle-label">WebConsole</span>
        </button>
      </template>
      <template v-if="showTraceInput">
        <span class="handle-divider" />
        <button
          class="handle-item"
          type="button"
          @click.stop="handleCheckClick('trace_id', true)"
          @mouseup.stop
        >
          <span class="icon bklog-icon bklog-tracing" />
          <span class="handle-label">Trace</span>
        </button>
      </template>
      <template v-if="showFullRow">
        <span class="handle-divider" />
        <button
          class="handle-item"
          type="button"
          @click.stop="handleCheckClick('fullRow', true)"
          @mouseup.stop
        >
          <span class="icon bklog-icon bklog-match-all"></span>
          <span class="handle-label">{{ $t('全量') }}</span>
        </button>
      </template>
      <template v-if="isAiAssistanceActive">
        <span class="handle-divider" />
        <button
          class="handle-item ai-assistant bklog-row-ai"
          type="button"
          @mouseenter="handlePreloadAi"
          @click.stop="e => handleCheckClick('ai', true, e)"
          @mouseup.stop
        >
          <span class="bklog-icon bklog-ai-mofabang" />
          <img :src="aiImageUrl" />
          <span class="handle-label ai-label">AI</span>
        </button>
      </template>
    </template>
    <template v-else>
      <button
        v-log-tooltip="{ allowHtml: true, content: '#contextLog-html', delay: 500, disabled: isActiveLog }"
        :class="['handle-item', { 'is-disable': !isActiveLog }]"
        type="button"
        @click.stop="handleCheckClick('contextLog', isActiveLog)"
        @mousedown.prevent
        @mouseup.stop
      >
        <span class="icon bklog-icon bklog-shangxiawen" />
        <span class="handle-label">{{ $t('上下文') }}</span>
      </button>
      <template v-if="showTraceInput">
        <span class="handle-divider" />
        <button
          class="handle-item"
          type="button"
          @click.stop="handleCheckClick('trace_id', true)"
          @mouseup.stop
        >
          <span class="icon bklog-icon bklog-tracing" />
          <span class="handle-label">Trace</span>
        </button>
      </template>
      <template v-if="showFullRow">
        <span class="handle-divider" />
        <button
          class="handle-item"
          type="button"
          @click.stop="handleCheckClick('fullRow', true)"
          @mouseup.stop
        >
          <span class="icon bklog-icon bklog-lc-star-shape" />
          <span class="handle-label">{{ $t('全量') }}</span>
        </button>
      </template>
    </template>
    <div v-show="false">
      <div id="realTimeLog-html">
        <span>
          <span
            v-if="!isActiveLog"
            class="bk-icon icon-exclamation-circle-shape"
          ></span>
          <span>{{ toolMessage.realTimeLog }}</span>
        </span>
      </div>
    </div>
    <div v-show="false">
      <div id="contextLog-html">
        <span>
          <span
            v-if="!isActiveLog"
            class="bk-icon icon-exclamation-circle-shape"
          ></span>
          <span>{{ toolMessage.contextLog }}</span>
        </span>
      </div>
    </div>
    <div v-show="false">
      <div id="webConsole-html">
        <span>
          <span
            v-if="!isCanClickWebConsole"
            class="bk-icon icon-exclamation-circle-shape"
          ></span>
          <span>{{ toolMessage.webConsole }}</span>
        </span>
      </div>
    </div>
  </div>
</template>

<script>
import { mapState as mapPiniaState } from 'pinia';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import RetrieveHelper from '@/features/retrieval/retrieve-helper';

  import nativeAsset0 from '@/shared/assets/images/rowAiNew.svg';

  export default {
    props: {
      index: {
        type: Number,
        default: 0,
      },
      rowData: {
        type: Object,
        required: true,
      },
      operatorConfig: {
        type: Object,
        required: true,
      },
      logType: {
        type: String,
        default: 'table',
      },
      showFullRow: {
        type: Boolean,
        default: false,
      },
      canHandleClick: Function,
      handleClick: Function,
    },
    emits: ['handleAi'],
    inject: {
      handleRelatedTraceClick: {
        default: null,
      },
    },
    data() {
      return {
        showAllHandle: false,
        isMonitorApm: window.__IS_MONITOR_APM__,
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        unionIndexList: 'unionIndexList',
        isUnionSearch: 'isUnionSearch',
      }),
      aiImageUrl() {
        return nativeAsset0;
      },
      isActiveLog() {
        return this.operatorConfig?.contextAndRealtime?.is_active ?? false;
      },
      isActiveWebConsole() {
        return this.operatorConfig?.bcsWebConsole?.is_active ?? false;
      },
      /** 判断 webConsole 是否能点击：行数据需具备集群与容器 ID */
      isCanClickWebConsole() {
        if (!this.isActiveWebConsole) return false;
        const { cluster, container_id: containerID, __ext } = this.rowData;
        let queryData = {};
        if (cluster && containerID) {
          queryData = {
            cluster,
            container_id: containerID,
          };
        } else {
          if (!__ext) return false;
          if (!__ext.container_id) return false;
          queryData = { container_id: __ext.container_id };
          if (__ext.io_tencent_bcs_cluster) {
            Object.assign(queryData, {
              cluster: __ext.io_tencent_bcs_cluster,
            });
          } else if (__ext.bk_bcs_cluster_id) {
            Object.assign(queryData, {
              cluster: __ext.bk_bcs_cluster_id,
            });
          }
        }
        if (!queryData.cluster || !queryData.container_id) return false;
        return true;
      },
      isAiAssistanceActive() {
        return useApplicationStore().isAiAssistantActive;
      },
      toolMessage() {
        return (
          this.operatorConfig?.toolMessage ?? {
            realTimeLog: '',
            webConsole: '',
            contextLog: '',
          }
        );
      },
      /** 当前行存在可解析的 Trace ID 时才展示入口 */
      showTraceInput() {
        const isApmActive = useApplicationStore().indexSetFieldConfig?.apm_relation?.is_active ?? false;
        if (!isApmActive) {
          return false;
        }
        return !!this.getTraceIdFromRowData();
      },
    },
    methods: {
      handlePreloadAi() {
        RetrieveHelper.aiAssitantHelper.preloadAiAssitant();
      },
      normalizeTraceSearchText(value) {
        return String(value).replace(/<[^>]*>/g, '');
      },
      isTraceIdKey(key) {
        return /(^|[._\-\s])(?:trace[_-]?id|x[_-]trace[_-]id)($|[._\-\s])/.test(String(key).toLowerCase());
      },
      getTraceIdCandidatesFromText(value, sourceKey = '') {
        const text = this.normalizeTraceSearchText(value);
        const candidates = [];
        const matchedIndexes = new Set();
        const addCandidate = (traceId, key, index) => {
          const matchedKey = `${index}:${traceId}`;
          if (!matchedIndexes.has(matchedKey)) {
            matchedIndexes.add(matchedKey);
            candidates.push({ traceId, key, index });
          }
        };

        const keyValueTraceIdPattern =
          /(?:^|[^a-z0-9_-])["']?([a-z0-9][\w.-]*?)["']?\s*[=:]\s*["']?([a-f0-9]{32})(?![a-z0-9])/gi;
        for (const match of text.matchAll(keyValueTraceIdPattern)) {
          const traceId = match[2];
          addCandidate(traceId, match[1] || sourceKey, match.index + match[0].lastIndexOf(traceId));
        }

        const strictTraceIdPattern = /(^|[^a-z0-9])([a-f0-9]{32})(?![a-z0-9])/gi;
        for (const match of text.matchAll(strictTraceIdPattern)) {
          const traceId = match[2];
          addCandidate(traceId, sourceKey, match.index + match[0].lastIndexOf(traceId));
        }

        return candidates.sort((prev, next) => prev.index - next.index);
      },
      getTraceIdFromText(value, sourceKey = '') {
        const candidates = this.getTraceIdCandidatesFromText(value, sourceKey);
        return this.pickTraceIdCandidate(candidates)?.traceId ?? null;
      },
      pickTraceIdCandidate(candidates) {
        return candidates.find(candidate => this.isTraceIdKey(candidate.key)) ?? candidates[0] ?? null;
      },
      getTraceIdFromRowData() {
        const directTraceKey = Object.keys(this.rowData).find(key => this.isTraceIdKey(key));
        const traceId = directTraceKey ? this.rowData[directTraceKey] : null;
        if (traceId) {
          const matchedTraceId = this.getTraceIdFromText(traceId, directTraceKey);
          if (matchedTraceId) {
            return matchedTraceId;
          }
          // 专用字段存在时，优先信任字段值（兼容高亮标签等包装）
          const cleanedTraceId = this.normalizeTraceSearchText(traceId).trim();
          if (cleanedTraceId) {
            return cleanedTraceId;
          }
        }

        const candidates = [];
        for (const [key, value] of Object.entries(this.rowData)) {
          if (typeof value !== 'string') {
            continue;
          }

          candidates.push(...this.getTraceIdCandidatesFromText(value, key));
        }

        for (const [key, value] of Object.entries(this.rowData)) {
          if (!value || typeof value !== 'object') {
            continue;
          }

          candidates.push(...this.getTraceIdCandidatesFromText(JSON.stringify(value), key));
        }

        return this.pickTraceIdCandidate(candidates)?.traceId ?? null;
      },
      handleCheckClick(clickType, isActive = false, event) {
        if (!isActive || this.canHandleClick?.() === false) return;

        if (clickType === 'trace_id') {
          const apmRelation = useApplicationStore().indexSetFieldConfig?.apm_relation;
          const traceId = this.getTraceIdFromRowData();
          if (apmRelation?.is_active && traceId) {
            const { app_name: appName, bk_biz_id: bkBizId } = apmRelation.extra;
            if (this.isMonitorApm) {
              this.handleRelatedTraceClick({
                appName,
                bkBizId,
                traceId,
              });
              return;
            }

            const path = `/?bizId=${bkBizId}#/trace/home?app_name=${appName}&search_type=accurate&trace_id=${traceId}`;
            if (path) {
              const url = `${window.MONITOR_URL ?? ''}${path}`;
              window.open(url, '_blank', 'noopener,noreferrer');
            }
          } else {
            TDesignMessage("warning", { content: this.$t('当前选中日志暂无trace字段，请检查日志内容') });
          }

          return;
        }
        return this.handleClick(clickType, event);
      },
    },
  };
</script>

<style lang="scss" scoped>
  .handle-content {
    position: relative;
    display: inline-flex;
    gap: 0;
    align-items: center;
    justify-content: flex-start;
    width: max-content;
    overflow: visible;
    background: var(--td-bg-color-container);
    border: var(--bklog-border-width) solid var(--bk-border-form);
    border-radius: var(--bklog-standard-control-radius);
    box-shadow: var(--bklog-shadow-popup);

    .handle-item {
      display: inline-flex;
      gap: 4px;
      align-items: center;
      height: 28px;
      padding: 0 10px;
      font-size: 12px;
      line-height: 20px;
      color: var(--td-text-color-secondary);
      cursor: pointer;
      background: transparent;
      border: 0;
      border-radius: var(--bklog-standard-control-radius);

      .bklog-icon,
      .icon {
        font-size: 14px;
        line-height: 14px;
      }

      .handle-label {
        white-space: nowrap;
      }

      &:hover,
      &:focus-visible {
        color: var(--td-text-color-link);
        background: var(--td-brand-color-light);
        border-radius: 1px;
      }

      &:focus-visible {
        outline: var(--bklog-border-width) solid currentColor;
        outline-offset: calc(-1 * var(--bklog-border-width));
      }

      &.ai-assistant {
        position: relative;

        img {
          position: absolute;
          top: 50%;
          left: 10px;
          width: 14px;
          height: 14px;
          cursor: pointer;
          background-color: var(--td-bg-color-container);
          opacity: 0;
          transform: translateY(-50%);
        }

        .bklog-ai-mofabang,
        .ai-label {
          color: transparent;
          background: linear-gradient(118deg, #235dfa 0%, #e28bed 100%);
          background-clip: text;
          -webkit-background-clip: text;
          -webkit-text-fill-color: transparent;
        }

        .ai-label {
          font-weight: 500;
        }

        &:hover,
        &:focus-visible {
          .bklog-ai-mofabang,
          .ai-label {
            color: transparent;
            -webkit-text-fill-color: transparent;
          }
        }
      }
    }

    .handle-divider {
      flex: 0 0 1px;
      width: 1px;
      height: 16px;
      background: var(--td-component-stroke);
    }
  }

  .fix-content {
    width: max-content;
    background-color: var(--td-bg-color-secondarycontainer);
  }

  .icon-exclamation-circle-shape {
    color: var(--td-error-color);
  }

  .is-disable {
    /* stylelint-disable-next-line declaration-no-important */
    color: var(--td-text-color-disabled) !important;

    /* stylelint-disable-next-line declaration-no-important */
    cursor: no-drop !important;

    &:hover,
    &:focus-visible {
      /* stylelint-disable-next-line declaration-no-important */
      color: var(--td-text-color-disabled) !important;

      /* stylelint-disable-next-line declaration-no-important */
      background: transparent !important;
    }
  }
</style>
