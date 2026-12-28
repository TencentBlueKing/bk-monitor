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
  <div>
    <!-- <div
        :class="{ 'operation-icon': true, 'disabled-icon': !queueStatus }"
        @click="exportLog"
        data-test-id="fieldForm_div_exportData"
        v-log-tooltip="queueStatus ? $t('导出') : undefined">
        <span class="icon bklog-icon bklog-xiazai"></span>
      </div> -->
    <BklogPopover
      ref="downloadProgressPopover"
      :key="displayTasks.length >= 1 ? 'popover-active' : 'popover-inactive'"
      :trigger="displayTasks.length >= 1 ? 'hover' : 'manual'"
      :options="{ placement: 'bottom', arrow: true }"
      content-class="download-progress-popover"
    >
      <t-badge
        :max-count="Infinity"
        :show-zero="failedTaskCount > 0"
        :count="failedTaskCount > 0 ? failedTaskCount : 0"
        color="var(--td-error-color)"
      >
        <button
          type="button"
          :aria-label="$t('导出')"
          :disabled="!queueStatus"
          :class="{ 'operation-icon': true, 'disabled-icon': !queueStatus }"
          data-test-id="fieldForm_div_exportData"
          @click="exportLog"
        >
          <span class="icon bklog-icon bklog-download" aria-hidden="true"></span>
          <span
            v-if="totalProgressPercent > 0"
            class="progress-mask"
            aria-hidden="true"
            :style="{ '--progress': totalProgressPercent + '%' }"
          ></span>
        </button>
      </t-badge>
      <template #content>
        <div class="download-progress-content" @click="handleShowHistoryExport">
          <TaskItem
            v-for="task in displayTasks"
            :key="getExportTaskKey(task)"
            :item="task"
            @retry-export="handleRetryExport"
          />
        </div>
      </template>
    </BklogPopover>

    <!-- 原downloadTips选项弹窗已移除，点击下载按钮直接打开下载日志弹窗
    <div v-show="false">
      <div
        ref="downloadTips"
        class="download-box"
      >
        <span @click="exportLog">{{ $t('下载日志') }}</span>
        <span @click="downloadTable">{{ $t('下载历史') }}</span>
      </div>
    </div>
    -->

    <export-history
      :index-set-list="indexSetList"
      :show-history-export="showHistoryExport"
      :tracked-tasks="trackedTasks"
      @handle-close-dialog="handleCloseDialog"
      @refresh-current-tasks="fetchCurrentTasks(true)"
      @sync-tracked-tasks="syncTrackedTasks"
    />

    <!-- 导出弹窗提示 -->
    <TDialog
      v-model:visible="isShowExportDialog"
      dialog-class-name="async-export-dialog"
      attach="body"
      :close-on-overlay-click="false"
      :confirm-btn="$t('下载')"
      width="min(640px, calc(100vw - 32px))"
      @closed="closeExportDialog"
      @close="isShowExportDialog = false"
      @confirm="handleClickSubmit"
    >
      <template #header>
        <div class="dialog-header-custom">
          <span>{{ $t('下载日志') }}</span>
          <button type="button" class="view-history-btn" @click="handleViewDownloadHistory">{{ $t('查看下载历史') }}</button>
          <div
            v-if="totalProgressPercent > 0"
            class="circular-progress"
            role="progressbar"
            :aria-label="$t('下载日志')"
            :aria-valuenow="totalProgressPercent"
            :style="{ '--progress': totalProgressPercent + '%' }"
          ></div>
          <div v-if="failedTaskCount > 0" class="failed-task-tip">
            <span class="failed-task-count">{{ failedTaskCount }}</span>
            <span class="failed-task-text">{{ $t('存在下载失败') }}</span>
          </div>
        </div>
      </template>
      <div :inert="exportLoading" class="export-container">
        <div class="log-num-container">
          <div class="num-box">
            <span class="log-num">{{ $t('{n}条', { n: totalCount }) }}</span>
            <span class="log-unit">{{ $t('当前数据量级') }}</span>
          </div>
          <div class="num-box">
            <span class="log-num">{{ sizDownload }}min</span>
            <span class="log-unit">{{ $t('预计下载时长') }}</span>
          </div>
        </div>
        <div class="filed-select-box">
          <span class="middle-title">{{ $t('下载模式') }}</span>
          <t-radio-group v-model:value="downloadType" class="filed-radio-box">
            <t-radio v-for="[key, val] in Object.entries(downloadTypeRadioMap)" :key="key" :value="key">
              {{ val }}
            </t-radio>
          </t-radio-group>
          <span v-if="!!typeTipsMap[downloadType]" class="mode-hint">
            <t-alert data-v2-display="alert" theme="info" :message="typeTipsMap[downloadType]">
              <template #icon>
                <span class="bk-icon icon-info" aria-hidden="true"></span>
              </template>
            </t-alert>
          </span>
        </div>
        <div v-if="downloadType !== 'quick'" class="filed-select-box">
          <span class="middle-title">{{ $t('下载范围') }}</span>
          <t-radio-group v-model:value="selectFiledType" class="filed-radio-box">
            <t-radio v-for="[key, val] in Object.entries(radioMap)" :key="key" :value="key">
              {{ val }}
            </t-radio>
          </t-radio-group>
          <TSelect
            v-if="selectFiledType === 'specify'"
            v-model:value="selectFiledList"
            :placeholder="$t('未选择则默认为全部字段')"
            :popup-props="{
              attach: '.async-export-dialog',
              overlayInnerStyle: trigger => ({ width: `${trigger.offsetWidth}px` }),
            }"
            multiple
            clearable
            filterable
          >
            <TOption
              v-for="option in totalFields"
              :value="option.field_name"
              :key="option.field_name"
              :label="getFieldName(option)"
            >
            </TOption>
          </TSelect>
        </div>
        <!-- <div class="filed-select-box">
          <span class="middle-title">{{ $t('文件类型') }}</span>
          <TSelect
            style="margin-top: 10px"
            v-model="documentType"
            :clearable="false"
            :placeholder="$t('请选择文件类型')"
          >
            <TOption
              v-for="option in documentTypeList"
              :id="option.id"
              :key="option.id"
              :name="option.name"
            >
            </TOption>
          </TSelect>
        </div> -->
        <!-- v-if="isShowMaskingTemplate" -->
        <div v-if="false" class="desensitize-select-box">
          <span class="middle-title">{{ $t('日志类型') }}</span>
          <t-radio-group v-model="desensitizeRadioType" class="desensitize-radio-box">
            <t-radio v-for="[key, val] in Object.entries(logTypeMap)" :key="key" :value="key">
              {{ val }}
            </t-radio>
          </t-radio-group>
        </div>
      </div>
      <template #footer>
        <t-button theme="primary" :loading="exportLoading" @click="handleClickSubmit">{{ $t('下载') }}</t-button>
        <t-button theme="default" @click="isShowExportDialog = false">{{ $t('取消') }}</t-button>
      </template>
    </TDialog>
  </div>
</template>

<script>
import { mapState as mapPiniaState } from 'pinia';


import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import { h } from 'vue';
import {
  MessagePlugin as TDesignMessage,
  Dialog as TDialog,
  DialogPlugin as TDesignDialog,
  Select as TSelect,
  Option as TOption,
} from 'tdesign-vue-next';
import { allocateOverlayZIndex } from '@/shared/global/overlay/use-overlay-z-index';
import { ServicesInstance } from '@/platform/services';

import axios from 'axios';
import { blobDownload } from '@/shared/lib/util';

import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
import useFieldNameHook from '@/shared/composables/use-field-name';
import exportHistory from './export-history';
import { axiosInstance } from '@/platform/http/index';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import { getEffectiveSearchTotal } from '@/platform/persistence/utils/normalize-search-total';
import BklogPopover from '@/shared/ui/bklog-popover/index';
import TaskItem from './TaskItem';
import {
  buildExportRetryRequest,
  EXPORT_SUBMITTED_MESSAGE,
  getExportDownloadFileName,
  getExportTaskKey,
  submitExportWithSortConfirmation,
} from './download/exportTask';
import { calculateProgressPercent } from '@/features/retrieval/workbench/result-comp/download/downloadProgress';
import {
  DOWNLOAD_DATA_DELAY,
  DOWNLOAD_POLLING_INTERVAL,
  DOWNLOAD_RECENT_DAYS,
  MILLISECONDS_PER_DAY,
} from '@/features/retrieval/workbench/result-comp/download/constants';

// Preserve the original two-line status message presentation.
const exportMessageContent = (text) => () =>
  h(
    'span',
    {
      style: { display: '-webkit-box', WebkitLineClamp: 2, WebkitBoxOrient: 'vertical', overflow: 'hidden' },
    },
    text,
  );

// 需要轮询的状态列表
const POLLING_STATUS = ['download_log', 'export_package', 'export_upload', null];
const CURRENT_TASK_PAGE_SIZE = 10;

export default {
  components: {
    TDialog,
    TSelect,
    TOption,
    exportHistory,
    BklogPopover,
    TaskItem,
  },
  inheritAttrs: false,
  props: {
    retrieveParams: {
      type: Object,
      required: true,
    },
    // totalCount: {
    //   type: Number,
    //   default: 0,
    // },
    // visibleFields: {
    //   type: Array,
    //   require: true,
    // },
    // queueStatus: {
    //   type: Boolean,
    //   default: true,
    // },
    // totalFields: {
    //   type: Array,
    //   require: true,
    // },
    datePickerValue: {
      type: Array,
      require: true,
    },
    indexSetList: {
      type: Array,
      required: true,
    },
  },
  data() {
    return {
      isShowExportDialog: false,
      exportLoading: false,
      showHistoryExport: false,
      selectFiledList: [], // 手动选择字段列表
      selectFiledType: 'all', // 字段下载类型
      desensitizeRadioType: 'desensitize', // 原文还是脱敏下载日志类型
      popoverInstance: null,
      exportFirstComparedSize: 10000, // 显示异步下载的临界值
      exportSecondComparedSize: 2000000, // 可异步下载最大值
      radioMap: {
        all: this.$t('全部字段'),
        show: this.$t('当前显示字段'),
        specify: this.$t('指定字段'),
      },
      downloadType: 'all',
      timeCalculateMap: {
        all: 200000,
        quick: 400000,
        sampling: 0,
      },
      logTypeMap: {
        desensitize: this.$t('脱敏'),
        // origin: this.$t('原始'),
      },
      documentType: 'log',
      documentTypeList: [
        // {
        //   id: 'csv',
        //   name: 'csv',
        // },
        {
          id: 'log',
          name: 'log',
        },
      ],
      modeHintMap: {},
      // queueStatus: true
      exportListData: [], // 当前索引集/采集项的下载任务
      trackedTasks: {}, // 曾符合悬浮窗展示规则的任务，保留终态供历史分页同步
      exportPollingTimer: null, // 当前任务轮询定时器
      currentTaskCancelExecutor: null,
      isComponentUnmounted: false, // 组件是否已卸载
      popoverHoverTimer: null, // Popover 悬浮延迟隐藏定时器
      pendingTaskStatus: {}, // 进行中任务状态记录 { [engine:id]: status }
      failedTaskIds: [],
      failedTaskTimer: null, // 失败任务定时器
    };
  },
  computed: {
    ...mapPiniaState(useApplicationStore, {
      totalCount: (state) => {
        const effectiveTotal = getEffectiveSearchTotal(state);
        if (effectiveTotal > 0) {
          return effectiveTotal;
        }

        return useRetrieveStore().trendDataCount;
      },
      queueStatus: () => useRetrieveStore().isTotalCountLoaded,
      totalFields: (_state) => _state.filteredFieldList,
      visibleFields: (state) => state.visibleFields ?? [],
      showFieldAlias: (state) => state.storage[BK_LOG_STORAGE.SHOW_FIELD_ALIAS],
      retrieveType: (state) => state.indexItem?.retrieve_type,
      isLoading: (state) => state.indexSetQueryResult?.is_loading,
    }),
    ...mapPiniaState(useApplicationStore, {
      bkBizId: 'bkBizId',
      spaceUid: 'spaceUid',
      isShowMaskingTemplate: 'isShowMaskingTemplate',
      unionIndexList: 'unionIndexList',
      isUnionSearch: 'isUnionSearch',
    }),
    isShardedAsyncExportEnabled() {
      return isFeatureToggleOn('feature_async_export_sharded', this.bkBizId);
    },
    typeTipsMap() {
      return {
        quick: this.$t(
          '该模式下，仅下载您上报的无序日志原文，您可以通过日志时间进行本地排序；日志无法包含平台补充字段：如集群名、模块名等信息。该模式的日志导出上限为500万条',
        ),
        all: this.isShardedAsyncExportEnabled
          ? this.$t('该模式下，下载的日志有序，可包含平台补充字段，但下载时间较长。')
          : this.$t('该模式下，下载的日志有序，可包含平台补充字段，但下载时间较长。该模式的日志导出上限为200万条'),
        sampling: '',
      };
    },
    downloadTypeRadioMap() {
      if (this.isShardedAsyncExportEnabled) {
        return {
          all: this.$t('全文下载'),
          sampling: this.$t('取样下载(前1万条)'),
        };
      }
      return {
        all: this.$t('全文下载'),
        quick: this.$t('快速下载(提速100%+)'),
        sampling: this.$t('取样下载(前1万条)'),
      };
    },
    sizDownload() {
      if (this.downloadType === 'sampling') return '< 1';
      return Math.ceil(this.totalCount / this.timeCalculateMap[this.downloadType]);
    },
    submitSelectFiledList() {
      // 下载时提交的字段
      if (this.selectFiledType === 'specify') return this.selectFiledList;
      if (this.selectFiledType === 'show') return this.visibleFields.map((item) => item.field_name);
      return [];
    },
    routerIndexSet() {
      return window.__IS_MONITOR_COMPONENT__ ? this.$route.query.indexId : useApplicationStore().indexId;
    },
    isScene() {
      return useApplicationStore().isSceneMode;
    },
    /** 当前显示的单个下载中任务（最先下载的任务），优先取 download_log 类型 */
    activeDownloadingTask() {
      const tasks = this.displayTasks;
      // 优先查找 download_log 类型的任务
      const downloadLogTask = tasks.find((row) => row.export_type === 'download_log');
      if (downloadLogTask) return downloadLogTask;
      // 否则返回第一个任务
      return tasks[0] || null;
    },
    /** 当前下载中任务的进度百分比 */
    totalProgressPercent() {
      const task = this.activeDownloadingTask;
      if (!task) return 0;
      const total = task.export_total_count || 0;
      if (total <= 0) return 0;
      return calculateProgressPercent(task.exported_count || 0, total);
    },
    /** 需要显示的任务列表（下载中/未启动任务 + 失败任务） */
    displayTasks() {
      return this.exportListData.filter((row) => this.shouldDisplayTask(row)).reverse();
    },
    /** 失败任务数量 */
    failedTaskCount() {
      return this.failedTaskIds.length;
    },
  },
  watch: {
    totalCount() {
      if (!this.isShardedAsyncExportEnabled) {
        this.resetDownloadType();
      }
    },
    bkBizId() {
      this.resetDownloadType();
    },
    routerIndexSet: {
      immediate: true,
      handler(newVal) {
        if (newVal) {
          this.resetComponentState();
        }
      },
    },
    // 联合查询索引集组变化时重置状态
    unionIndexList: {
      handler(newVal) {
        if (this.isUnionSearch && newVal?.length) {
          this.resetComponentState();
        }
      },
      immediate: true,
    },
    retrieveType(newVal, oldVal) {
      if (oldVal === 'scene' && newVal !== 'scene') {
        this.resetComponentState();
      }
    },
    isLoading(newVal, oldVal) {
      if (this.isScene && oldVal === true && newVal === false) {
        this.resetComponentState();
      }
    },
    displayTasks() {
      // 当 displayTasks 为空时，手动关闭 popover
      if (this.displayTasks.length === 0 && this.$refs.downloadProgressPopover) {
        this.$refs.downloadProgressPopover.hide();
      }
    },
  },

  beforeDestroy() {
    // 设置组件卸载标志位
    this.isComponentUnmounted = true;
    // 清除轮询定时器和未完成的当前任务请求
    this.stopStatusPolling();
    this.cancelCurrentTaskRequest();
    // 清除 Popover 悬浮定时器
    clearTimeout(this.popoverHoverTimer);
    // 清除失败任务定时器
    this.clearFailedTaskTimer();
  },
  methods: {
    getExportTaskKey,
    shouldDisplayTask(task) {
      const currentUser = useApplicationStore().userMeta?.username || '';
      if (task.export_created_by !== currentUser) return false;
      if (task.export_status === 'failed') {
        return this.failedTaskIds.includes(getExportTaskKey(task));
      }
      return POLLING_STATUS.includes(task.export_status);
    },
    resetDownloadType() {
      if (this.isShardedAsyncExportEnabled) {
        this.downloadType = 'all';
      } else if (this.totalCount < 10000) {
        this.downloadType = 'sampling';
      } else if (this.totalCount < 2000000) {
        this.downloadType = 'all';
      } else {
        this.downloadType = 'quick';
      }
    },
    // 原handleShowAlarmPopover方法已移除，点击下载按钮直接打开下载日志弹窗
    // handleShowAlarmPopover(e) {
    //   if (this.popoverInstance || !this.queueStatus) return;
    //   this.popoverInstance?.hide();
    //   this.popoverInstance?.destroyed();
    //   this.popoverInstance = null;
    //   this.popoverInstance = this.$bkPopover(e.target, {
    //     content: this.$refs.downloadTips,
    //     trigger: 'mouseenter',
    //     placement: 'top',
    //     theme: 'light',
    //     offset: '0, -1',
    //     interactive: true,
    //     hideOnClick: false,
    //     extCls: 'download-box',
    //     arrow: true,
    //   });
    //   this.popoverInstance?.show();
    // },
    /**
     * 重置组件状态：清空进行中任务记录、失败任务定时器和记录，重新初始化数据
     */
    resetComponentState() {
      this.stopStatusPolling();
      // 清空进行中任务状态记录
      this.pendingTaskStatus = {};
      this.trackedTasks = {};
      this.exportListData = [];
      // 清空失败任务定时器和记录
      this.clearFailedTaskTimer();
      this.failedTaskIds = [];
      // 重新初始化当前范围任务
      this.fetchCurrentTasks();
    },
    exportLog() {
      if (!this.queueStatus) return;
      // 导出数据为空
      if (!this.totalCount) {
        const infoDialog = TDesignDialog.alert({
          attach: 'body',
          zIndex: allocateOverlayZIndex('DIALOG'),
          theme: 'danger',
          header: this.$t('导出失败'),
          body: this.$t('检索结果条数为0'),
          footer: false,
        });
        setTimeout(() => infoDialog.destroy(), 3000);
        return;
      }
      this.isShowExportDialog = true;
    },
    handleViewDownloadHistory() {
      // 关闭当前下载日志弹窗
      this.isShowExportDialog = false;
      // 打开下载历史弹窗
      this.showHistoryExport = true;
    },
    handleClickSubmit() {
      if (this.exportLoading) return;
      if (this.downloadType === 'quick') {
        this.quickDownload();
      } else if (this.downloadType === 'all') {
        this.downloadAsync();
        return;
      } else {
        this.openDownloadUrl();
      }
      this.isShowExportDialog = false;
    },
    quickDownload() {
      const { timezone, ...rest } = this.retrieveParams;
      const params = Object.assign(rest, { begin: 0, bk_biz_id: this.bkBizId });
      let downRequestUrl;
      if (this.isScene) {
        downRequestUrl = '/search/scene/export/quick/';
      } else if (this.isUnionSearch) {
        downRequestUrl = `/search/index_set/union_async_export/`;
      } else {
        downRequestUrl = `/search/index_set/${this.routerIndexSet}/quick_export/`;
      }
      const data = {
        ...params,
        size: this.totalCount,
        time_range: 'customized',
        export_fields: this.submitSelectFiledList,
        is_desensitize: this.desensitizeRadioType === 'desensitize',
        file_type: this.documentType,
      };
      if (this.isUnionSearch) {
        Object.assign(data, {
          is_quick_export: true,
          union_configs: this.unionIndexList.map((item) => {
            return {
              begin: 0,
              index_set_id: item,
            };
          }),
        });
      }
      axiosInstance
        .post(downRequestUrl, data, {
          originalResponse: true,
        })
        .then((res) => {
          if (res.result) {
            TDesignMessage('success', { content: exportMessageContent(this.$t(EXPORT_SUBMITTED_MESSAGE)) });
            this.fetchCurrentTasks(true);
          } else {
            TDesignMessage('error', { content: exportMessageContent(res.message) });
          }
        })
        .catch((err) => {
          console.log(err);
        });
    },
    async openDownloadUrl() {
      const { timezone, ...rest } = this.retrieveParams;
      const params = Object.assign(rest, { begin: 0, bk_biz_id: this.bkBizId });
      let downRequestUrl;
      if (this.isScene) {
        downRequestUrl = '/search/scene/export/sample/';
      } else if (this.isUnionSearch) {
        // 判断是否是联合查询 如果是 则加参数
        downRequestUrl = '/search/index_set/union_search/export/';
        Object.assign(params, { index_set_ids: this.unionIndexList });
      } else {
        downRequestUrl = `/search/index_set/${this.routerIndexSet}/export/`;
      }
      const data = {
        ...params,
        size: this.totalCount,
        time_range: 'customized',
        export_fields: this.submitSelectFiledList,
        is_desensitize: this.desensitizeRadioType === 'desensitize',
        file_type: this.documentType,
      };
      axiosInstance
        .post(downRequestUrl, data, {
          responseType: 'blob',
          permissionMode: 'global',
        })
        .then((res) => {
          const lightName = this.indexSetList.find((item) => item.index_set_id === this.routerIndexSet)?.lightenName;
          const downloadName = lightName
            ? `bk_log_search_${lightName.substring(2, lightName.length - 1)}.${this.documentType}`
            : `bk_log_search.${this.documentType}`;
          blobDownload(res.data, downloadName);
        });
    },
    async downloadAsync() {
      const { timezone, ...rest } = this.retrieveParams;
      const params = Object.assign(rest, { begin: 0, bk_biz_id: this.bkBizId });
      const data = { ...params };
      let downRequestUrl;
      if (this.isScene) {
        downRequestUrl = ServicesInstance.retrieve.getSceneAsyncExport;
      } else if (this.isUnionSearch) {
        downRequestUrl = ServicesInstance.retrieve.unionExportAsync;
      } else {
        downRequestUrl = ServicesInstance.retrieve.exportAsync;
      }
      data.size = this.totalCount;
      data.export_fields = this.submitSelectFiledList;
      data.is_desensitize = this.desensitizeRadioType === 'desensitize';
      if (this.isUnionSearch) {
        Object.assign(data, {
          is_quick_export: false,
          union_configs: this.unionIndexList.map((item) => {
            return {
              begin: 0,
              index_set_id: item,
            };
          }),
        });
      }
      this.exportLoading = true;
      const requestConfig =
        this.isScene || this.isUnionSearch
          ? { data }
          : {
              params: { index_set_id: this.routerIndexSet },
              data,
            };
      return submitExportWithSortConfirmation(this, downRequestUrl, requestConfig)
        .then((res) => {
          if (res?.result) {
            TDesignMessage('success', { content: exportMessageContent(this.$t(EXPORT_SUBMITTED_MESSAGE)) });
            this.fetchCurrentTasks(true);
          }
        })
        .catch((err) => {
          console.log(err);
        })
        .finally(() => {
          this.exportLoading = false;
        });
    },
    closeExportDialog() {
      this.selectFiledType = 'all';
      this.selectFiledList = [];
      // 清空失败任务定时器和记录
      this.clearFailedTaskTimer();
      this.failedTaskIds = [];
    },
    // 原downloadTable方法已修改，不再需要隐藏popover
    downloadTable() {
      this.showHistoryExport = true;
      // this.popoverInstance.hide(0);
    },
    handleCloseDialog() {
      this.showHistoryExport = false;
    },
    getFieldName(field) {
      const { getQueryAlias } = useFieldNameHook({ store: useApplicationStore() });
      return getQueryAlias(field);
    },

    /**
     * @desc: 显示下载历史弹窗
     */
    handleShowHistoryExport() {
      // 打开下载历史弹窗
      this.showHistoryExport = true;
      // 清空失败任务定时器和记录
      this.clearFailedTaskTimer();
      this.failedTaskIds = [];
    },
    /**
     * @desc: 处理重试导出
     * @param { Object } task 任务对象
     */
    async handleRetryExport(task) {
      try {
        const request = buildExportRetryRequest(task);
        if (request.isSync) {
          const res = await axiosInstance.post(request.url, request.config.data, { responseType: 'blob', permissionMode: 'global' });
          blobDownload(res.data, getExportDownloadFileName(task, this.indexSetList));
        } else {
          const res = await submitExportWithSortConfirmation(this, request.service, request.config);
          if (!res?.result) return;
          TDesignMessage('success', { content: res.data?.prompt || this.$t(EXPORT_SUBMITTED_MESSAGE) });
        }
        const taskKey = getExportTaskKey(task);
        this.failedTaskIds = this.failedTaskIds.filter((key) => key !== taskKey);
        await this.fetchCurrentTasks(true);
      } catch (error) {
        console.error(error);
      }
    },
    /**
     * @desc: 取消未完成的当前任务请求
     */
    cancelCurrentTaskRequest() {
      if (this.currentTaskCancelExecutor) {
        this.currentTaskCancelExecutor();
        this.currentTaskCancelExecutor = null;
      }
    },
    /**
     * @desc: 轮询
     */
    startStatusPolling() {
      this.stopStatusPolling();
      this.exportPollingTimer = setInterval(() => {
        this.fetchCurrentTasks(false, true);
      }, DOWNLOAD_POLLING_INTERVAL);
    },
    stopStatusPolling() {
      if (this.exportPollingTimer) {
        clearInterval(this.exportPollingTimer);
        this.exportPollingTimer = null;
      }
    },
    /**
     * @desc: 检查是否需要继续轮询
     * @returns { Boolean } 是否需要继续轮询
     */
    shouldContinuePolling() {
      return this.exportListData.some((item) => POLLING_STATUS.includes(item.export_status));
    },
    /**
     * @desc: 清除失败任务定时器
     */
    clearFailedTaskTimer() {
      if (this.failedTaskTimer) {
        clearTimeout(this.failedTaskTimer);
        this.failedTaskTimer = null;
      }
    },
    /**
     * @desc: 处理任务状态记录与变化检测
     * @param { Array } data 任务列表数据
     */
    handleTaskStatus(data) {
      const currentUser = useApplicationStore().userMeta?.username || '';
      data.forEach((item) => {
        // 只处理当前用户的任务
        if (item.export_created_by !== currentUser) return;

        const taskKey = getExportTaskKey(item);
        const oldStatus = this.pendingTaskStatus[taskKey];
        const currentStatus = item.export_status;

        // 成功或失败状态：检查是否有记录，有记录则提示
        if (currentStatus === 'success' || currentStatus === 'failed') {
          if (oldStatus !== undefined) {
            // 下载成功时显示文件名，失败时显示错误信息
            const message =
              currentStatus === 'success'
                ? `${item.export_pkg_name || ''}${this.$t('下载成功')}`
                : item.error_msg || this.$t('下载任务异常，请查看下载历史');
            TDesignMessage(currentStatus === 'success' ? 'success' : 'error', { content: message, closeBtn: true });
            // 从记录中移除
            delete this.pendingTaskStatus[taskKey];

            // 处理失败任务记录
            if (currentStatus === 'failed') {
              // 进行中任务失败时，记录到 failedTaskIds
              if (!this.failedTaskIds.includes(taskKey)) {
                this.failedTaskIds.push(taskKey);
              }
              // 清除之前的定时器，重新设置20分钟定时器
              this.clearFailedTaskTimer();
              this.failedTaskTimer = setTimeout(
                () => {
                  this.failedTaskIds = [];
                },
                20 * 60 * 1000,
              );
            }
          }
          if (currentStatus === 'success') {
            this.failedTaskIds = this.failedTaskIds.filter((key) => key !== taskKey);
          }
        } else if (POLLING_STATUS.includes(currentStatus)) {
          // 进行中状态：检查是否已有记录，没有则进行记录
          if (oldStatus === undefined) {
            this.pendingTaskStatus[taskKey] = currentStatus;
          }
        } else {
          delete this.pendingTaskStatus[taskKey];
          this.failedTaskIds = this.failedTaskIds.filter((key) => key !== taskKey);
        }
      });
    },
    /** 外层仅登记符合悬浮窗规则的任务；已登记任务持续同步所有状态。 */
    mergeTrackedTasks(data, registerTasks = false) {
      const currentRowMap = new Map(this.exportListData.map((row) => [getExportTaskKey(row), row]));
      const tasks = data
        .filter((item) => registerTasks || this.trackedTasks[getExportTaskKey(item)])
        .map((item) => {
          const taskKey = getExportTaskKey(item);
          const row = this.trackedTasks[taskKey] || currentRowMap.get(taskKey) || {};
          Object.assign(row, item, {
            progressPercent: calculateProgressPercent(item.exported_count || 0, item.export_total_count || 0),
          });
          if (this.trackedTasks[taskKey] || (registerTasks && this.shouldDisplayTask(row))) {
            this.trackedTasks[taskKey] = row;
          }
          return row;
        });
      // 先同步两处展示所用的任务对象，再统一检测状态变化和提示。
      this.handleTaskStatus(tasks);
      return tasks;
    },
    syncTrackedTasks(data) {
      this.mergeTrackedTasks(data);
      if (!this.shouldContinuePolling()) {
        this.stopStatusPolling();
      }
    },
    /**
     * @desc: 设置导出列表数据
     * @param { Array } data 数据
     * @param { Boolean } isPolling 该次请求是否是轮询
     */
    setExportListData(data, isPolling) {
      const tasks = this.mergeTrackedTasks(data, true);
      if (!isPolling || !this.exportListData.length) {
        this.exportListData = tasks;
        if (this.shouldContinuePolling()) {
          this.startStatusPolling();
        }
      }
    },
    /**
     * @desc: 获取table列表数据
     * @param { Boolean } isReset 是否从1页开始查询
     * @param { Boolean } isPolling 该次请求是否是轮询
     */
    async fetchCurrentTasks(_isReset = false, isPolling = false) {
      this.cancelCurrentTaskRequest();
      const now = Date.now();
      const startTime = now - MILLISECONDS_PER_DAY * DOWNLOAD_RECENT_DAYS;
      const endTime = now + DOWNLOAD_DATA_DELAY;
      const params = {
        bk_biz_id: this.bkBizId,
        page: 1,
        pagesize: CURRENT_TASK_PAGE_SIZE,
        show_all: false,
        start_time: startTime,
        end_time: endTime,
      };
      let queryUrl;
      let requestConfig;

      if (this.isUnionSearch && !this.unionIndexList.length) {
        this.exportListData = [];
        this.stopStatusPolling();
        return;
      }

      let cancelExecutor;
      const cancelToken = new axios.CancelToken((executor) => {
        cancelExecutor = executor;
      });
      this.currentTaskCancelExecutor = cancelExecutor;

      if (this.isScene) {
        queryUrl = ServicesInstance.retrieve.getSceneExportHistory;
        params.space_uid = this.retrieveParams?.space_uid;
        params.table_id_conditions = this.retrieveParams?.table_id_conditions;
        params.scene_filter_values = this.retrieveParams?.scene_filter_values;
        requestConfig = { data: params };
      } else if (this.isUnionSearch) {
        queryUrl = ServicesInstance.unionSearch.unionExportHistory;
        params.index_set_id = window.__IS_MONITOR_COMPONENT__ ? this.$route.query.indexId : useApplicationStore().indexId;
        params.index_set_ids = this.unionIndexList;
        requestConfig = { params };
      } else {
        queryUrl = ServicesInstance.retrieve.getExportHistoryList;
        params.index_set_id = window.__IS_MONITOR_COMPONENT__ ? this.$route.query.indexId : useApplicationStore().indexId;
        requestConfig = { params };
      }

      try {
        const res = await queryUrl(requestConfig, {
          cancelToken,
          ...(isPolling && { permissionMode: 'silent' }),
        });
        if (this.currentTaskCancelExecutor !== cancelExecutor || this.isComponentUnmounted) {
          return;
        }
        if (res.result) {
          this.setExportListData(res.data.list, isPolling);
          if (!this.shouldContinuePolling()) {
            this.stopStatusPolling();
          }
        }
      } catch (error) {
        if (axios.isCancel(error) || this.currentTaskCancelExecutor !== cancelExecutor || this.isComponentUnmounted) {
          return;
        }
      } finally {
        if (this.currentTaskCancelExecutor === cancelExecutor) {
          this.currentTaskCancelExecutor = null;
        }
      }
    },
  },
};
</script>

<style lang="scss" scoped>
@use '@/shared/styles/mixins/flex.scss' as *;

.operation-icon {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: var(--bklog-control-size-medium);
  height: var(--bklog-control-size-medium);
  margin-inline-start: 0;
  padding: 0;
  border: 0;
  cursor: pointer;
  background-color: var(--bk-bg-strong);
  border-radius: var(--bklog-standard-control-radius);

  &:enabled:hover {
    background-color: var(--td-bg-color-component-hover);
  }

  &:enabled:active {
    background-color: var(--td-bg-color-component-active);
  }

  &:focus-visible {
    outline: var(--bklog-border-width) solid var(--td-brand-color);
    outline-offset: var(--bklog-space-2);
  }

  &:disabled {
    cursor: not-allowed;

    .bklog-icon {
      color: var(--td-text-color-disabled);
    }
  }

  .bklog-icon {
    width: 16px;
    font-size: 16px;
    color: var(--td-text-color-secondary);
  }

  .progress-mask {
    position: absolute;
    top: 0;
    right: 0;
    bottom: 0;
    left: 0;
    pointer-events: none;
    background: conic-gradient(transparent var(--progress, 0%), color-mix(in srgb, var(--td-brand-color) 24%, transparent) 0);
  }
}

.cannot-async-btn {
  display: flex;
  align-items: center;
  justify-content: center;
  margin-top: 10px;
}

.disabled-icon {
  cursor: not-allowed;
  background-color: var(--td-bg-color-container);
  border-color: var(--td-component-stroke);

  &:hover,
  .bklog-icon {
    color: var(--td-text-color-disabled);
    border-color: var(--td-component-stroke);
  }
}

.filed-select-box {
  margin-bottom: 10px;
  font-size: 12px;
  text-align: left;

  .t-select__wrap {
    width: 284px;
  }

  .filed-radio-box {
    display: flex;
    width: 100%;
    margin: 8px 0 10px 0;

    :deep(.t-radio) {
      display: inline-flex;
      align-items: center;
      margin-right: 20px;
    }
  }
}

.desensitize-select-box {
  margin: 18px 0 10px 0;
  font-size: 12px;
  text-align: left;

  .desensitize-radio-box {
    margin-top: 8px;

    .t-radio {
      margin-right: 24px;
    }
  }
}

.middle-title {
  display: block;
  font-size: 14px;
  font-weight: 500;
  line-height: 20px;

  &::after {
    display: inline-block;
    color: var(--td-error-color);
    content: '*';
    transform: translateX(2px) translateY(2px);
  }
}

%num-box-extend {
  width: 48%;
  background: var(--td-bg-color-container-hover);
  border-radius: var(--bklog-standard-control-radius);

  @include flex-center();
}

.log-num-container {
  margin: 8px 0;
  font-size: 12px;

  @include flex-justify(space-between);

  .num-box {
    flex-direction: column;
    height: 80px;

    @extend %num-box-extend;

    .log-num {
      margin-right: 2px;
      font-size: 24px;
      font-weight: 500;
      line-height: 32px;
      color: var(--td-text-color-primary);
    }
  }

  .log-str {
    margin-top: 4px;
  }
}

.mode-hint {
  :deep(.t-alert.t-alert--info) {
    padding: 8px 10px;
    color: var(--td-text-color-secondary);
    background: var(--td-bg-color-component);
    border: none;
    border-radius: 0;
  }

  :deep(.t-alert__icon) {
    margin-right: 8px;
    font-size: var(--bklog-font-action, 14px);
    line-height: var(--bklog-line-height-small, 16px);
    color: var(--td-text-color-secondary);
  }
}

:deep(.t-radio__label) {
  margin-left: 2px;
  color: var(--td-text-color-secondary);
  /* stylelint-disable-next-line declaration-no-important */
  font-size: var(--bklog-font-body, 12px) !important;
}

.async-export-dialog {
  .header {
    /* stylelint-disable-next-line declaration-no-important */
    padding: 18px 0px 16px !important;
    text-align: center;
  }

  .export-container {
    text-align: center;
  }

  .bk-dialog-warning {
    display: block;
    width: 58px;
    height: 58px;
    margin: 0 auto;
    font-size: 30px;
    line-height: 58px;
    color: var(--td-warning-color);
    background-color: var(--td-warning-color-light);
    border-radius: 50%;
  }

  /* stylelint-disable-next-line no-duplicate-selectors */
  .header {
    display: inline-block;
    width: 100%;
    padding: 18px 24px 32px;
    margin: 0;
    overflow: hidden;
    font-size: 24px;
    line-height: 1.5;
    color: var(--td-text-color-primary);
    text-overflow: ellipsis;
    white-space: nowrap;
  }

  .export-type {
    display: flex;
    align-items: flex-start;
    padding: 0 22px;
    margin-bottom: 24px;

    .export-text {
      max-width: 184px;
      margin-left: 8px;
      font-size: 12px;
      line-height: 18px;
      color: var(--td-text-color-secondary);
      text-align: left;
    }

    .t-button {
      min-width: auto;
      margin-left: auto;
    }

    .bk-icon {
      margin-top: 2px;
    }
  }

  .dialog-header-custom {
    display: flex;
    align-items: center;
    width: 100%;
    font-size: 20px;
    font-weight: 400;
    line-height: 28px;
    color: var(--td-text-color-primary);

    .view-history-btn {
      z-index: var(--bklog-z-page);
      padding: 0 0 0 var(--bklog-space-12);
      margin-inline-start: var(--bklog-space-16);
      font: inherit;
      font-size: var(--bklog-font-action);
      color: var(--td-text-color-link);
      cursor: pointer;
      background: transparent;
      border: 0;
      border-inline-start: var(--bklog-border-width) solid var(--td-component-stroke);

      &:hover {
        text-decoration: underline;
      }

      &:focus-visible {
        outline: var(--bklog-border-width) solid var(--td-brand-color);
        outline-offset: var(--bklog-space-2);
      }
    }

    .failed-task-tip {
      display: flex;
      align-items: center;
      margin-left: 8px;
      font-size: 14px;

      .failed-task-count {
        width: 20px;
        height: 20px;
        margin-right: 4px;
        font-size: 12px;
        line-height: 20px;
        color: var(--td-text-color-anti);
        text-align: center;
        background-color: var(--td-error-color);
        border-radius: 50%;
      }

      .failed-task-text {
        font-weight: 400;
        color: var(--td-error-color);
      }
    }

    .circular-progress {
      width: 16px;
      height: 16px;
      margin-left: 8px;
      background: conic-gradient(var(--td-brand-color) var(--progress, 0%), var(--td-bg-color-component) 0);
      border-radius: 50%;
    }
  }
}

// 原download-box样式已移除，不再需要
// .download-box {
//   display: flex;
//   flex-direction: column;
//   justify-content: space-evenly;
//   min-height: 60px;
//   padding: 4px 0;
//   font-size: 12px;

//   span {
//     padding: 2px 6px;
//     cursor: pointer;

//     &:hover {
//       color: var(--td-text-color-link);
//     }
//   }
// }

// 下载进度弹窗样式
.download-progress-popover {
  max-width: 320px;
  padding: 0;
  border-radius: var(--bklog-standard-control-radius);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.15);
}

.download-progress-content {
  display: flex;
  flex-direction: column;
  gap: 24px;
  padding: 16px 0;
  cursor: pointer;
}
</style>

<style lang="scss">
// The dialog is teleported to body; keep its TDesign layout overrides local to this dialog.
.async-export-dialog.t-dialog {
  --bklog-export-dialog-gutter: clamp(var(--bklog-space-12), 4vw, var(--bklog-space-24));

  box-sizing: border-box;
  display: flex;
  flex-direction: column;
  max-height: calc(100dvh - 2 * var(--bklog-space-16));
  padding: var(--bklog-space-16) var(--bklog-export-dialog-gutter) 0;

  .t-dialog__header {
    flex-shrink: 0;
    padding-inline-end: var(--bklog-space-24);
  }

  .dialog-header-custom {
    flex-wrap: wrap;
    row-gap: var(--bklog-space-4);
  }

  .t-dialog__body {
    min-height: 0;
    padding: var(--bklog-space-8) 0 36px;
    overflow-y: auto;
  }

  .t-dialog__footer:not(.t-dialog__footer--fullscreen) {
    box-sizing: border-box;
    flex-shrink: 0;
    width: calc(100% + 2 * var(--bklog-export-dialog-gutter));
    padding: 7px var(--bklog-export-dialog-gutter);
    margin-inline: calc(-1 * var(--bklog-export-dialog-gutter));
  }
}
</style>
