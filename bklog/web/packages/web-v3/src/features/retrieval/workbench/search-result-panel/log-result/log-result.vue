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
  <div class="bklog-result-box">
    <LogRows
      :content-type="contentType"
      :handle-click-tools="handleClickTools"
    ></LogRows>
    <RealTimeLog
      :is-show="isShowRealTimeLog"
      :row-key="logDialog.rowKey"
      :retrieve-params="retrieveParams"
      :target-fields="targetFields"
      :row-index="currentIndex"
      @update:is-show="isShowRealTimeLog = $event"
      @close-dialog="handleDialogClosed('realTimeLog')"
    />
    <ContextLog
      :is-show="isShowContextLog"
      :row-key="logDialog.rowKey"
      :retrieve-params="retrieveParams"
      :target-fields="targetFields"
      :row-index="currentIndex"
      @update:is-show="isShowContextLog = $event"
      @close-dialog="handleDialogClosed('contextLog')"
    />
    <!-- <AiAssitant ref="refAiAssitant" @close="handleAiClose"></AiAssitant> -->
  </div>
</template>

<script>

import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import ContextLog from '@/features/retrieval/workspace/search-result/original-log/context-log/index.tsx';
  import RealTimeLog from '@/features/retrieval/workspace/search-result/original-log/real-time-log/index';
  import LogRows from './log-rows.tsx';
  import RetrieveHelper from '@/features/retrieval/retrieve-helper';
  export default {
    components: {
      ContextLog,
      LogRows,
      RealTimeLog,
    },
    props: {
      contentType: {
        type: String,
        default: 'table',
      },
      retrieveParams: {
        type: Object,
        default: () => ({}),
      },
    },
    data() {
      return {
        targetFields: [],
        isShowRealTimeLog: false,
        isShowContextLog: false,
        logDialog: {
          type: '',
          rowKey: '',
        },
        currentIndex: 0,
      };
    },
    computed: {
      isExternal() {
        return !useApplicationStore().isAiAssistantActive;
      },
    },
    beforeUnmount() {
      this.hideDialog();
    },
    methods: {
      // handleAiClose() {
      //   this.$el.querySelector(".ai-active")?.classList.remove("ai-active");
      // },
      openLogDialog(type, rowKey) {
        this.logDialog.type = type;
        this.logDialog.rowKey = rowKey;
        this.isShowRealTimeLog = type === 'realTimeLog';
        this.isShowContextLog = type === 'contextLog';
      },
      openWebConsole(row) {
        // (('cluster', 'container_id'),
        // ('__ext.io_tencent_bcs_cluster', '__ext.container_id'),
        // ('__ext.bk_bcs_cluster_id', '__ext.container_id')) 不能同时为空
        const { cluster, container_id: containerID, __ext } = row;
        let queryData = {};
        if (cluster && containerID) {
          queryData = {
            cluster_id: encodeURIComponent(cluster),
            container_id: containerID,
          };
        } else {
          if (!__ext) return;
          if (!__ext.container_id) return;
          queryData = { container_id: __ext.container_id };
          if (__ext.io_tencent_bcs_cluster) {
            Object.assign(queryData, {
              cluster_id: encodeURIComponent(__ext.io_tencent_bcs_cluster),
            });
          } else if (__ext.bk_bcs_cluster_id) {
            Object.assign(queryData, {
              cluster_id: encodeURIComponent(__ext.bk_bcs_cluster_id),
            });
          }
        }
        if (!queryData.cluster_id || !queryData.container_id) return;
        ServicesInstance.retrieve
          .getWebConsoleUrl({
            params: {
              index_set_id: this.$route.params.indexId,
            },
            query: queryData,
          })
          .then(res => {
            window.open(res.data);
          })
          .catch(e => {
            console.warn(e);
          });
      },
      handleClickTools(event, row, config, index, rowKey) {
        if (event === 'ai') {
          RetrieveHelper.aiAssitantHelper.openAiAssitant(true, {
            space_uid: useApplicationStore().spaceUid,
            index_set_id: useApplicationStore().indexId,
            log: row,
            index,
          });
          return;
        }

        if (event === 'add-to-ai') {
          RetrieveHelper.aiAssitantHelper.setCiteText(row);
          return;
        }
        if (['realTimeLog', 'contextLog'].includes(event)) {
          this.currentIndex = index - 1;
          const { targetFields = [] } = config.indexSetValue || {};
          this.targetFields = targetFields ?? [];
          this.openLogDialog(event, rowKey || '');
        } else if (event === 'webConsole') this.openWebConsole(row);
        else if (event === 'logSource') useApplicationStore().changeShowUnionSource();
      },
      handleDialogClosed(type) {
        // Ignore a previous dialog's leave callback after another mode opened.
        if (this.logDialog.type === type) this.hideDialog();
      },
      hideDialog() {
        this.logDialog.type = '';
        this.logDialog.rowKey = '';
        this.targetFields = [];
        this.isShowContextLog = false;
        this.isShowRealTimeLog = false;
      },
    },
  };
</script>
<style lang="scss">
  .bklog-result-box {
    position: relative;
    display: flex;
    flex-direction: column;

    .bklog-skeleton-loading {
      position: absolute;
      top: 0;
      z-index: var(--bklog-z-page);
    }
  }
</style>
