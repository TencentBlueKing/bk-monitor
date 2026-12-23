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
    class="main-container"
    data-test-id="logExtraction_div_fromBox"
  >
    <div class="option-container">
      <t-button
        style="width: 120px"
        data-test-id="fromBox_button_addNewExtraction"
        theme="primary"
        @click="handleCreateTask"
        >{{ $t('新建') }}</t-button
      >
      <t-input
        v-model="searchKeyword"
        class="king-input-search"
        :clearable="true"
        :placeholder="$t('搜索文件名、创建人，按 enter 键搜索')"
        data-test-id="fromBox_input_searchExtraction"
        @change="handleSearchChange"
        @clear="handleSearch()"
        @enter="handleSearch"
      >
        <template #prefix-icon>
          <i class="bk-icon icon-search" @click="handleSearch()"></i>
        </template>
      </t-input>
    </div>
    <management-list-loading :loading="isLoading">
      <t-table
        :data="taskList"
        data-test-id="fromBox_table_tableBox"
        :class="['bklog-legacy-table', 'king-table']"
        :row-key="'task_id'"
        :hover="true"
        :pagination="tablePagination(pagination)"
        :disable-data-page="true"
        :columns="[
          { colKey: 'column-1', title: tableTitle($renderHeader, $t('文件来源主机')), minWidth: '140' },
          { colKey: 'column-2', title: tableTitle($renderHeader, $t('文件')), minWidth: '240' },
          { colKey: 'created_at', title: tableTitle($renderHeader, $t('创建时间')), minWidth: '120' },
          { colKey: 'column-4', title: tableTitle($renderHeader, $t('备注')), minWidth: '120' },
          { colKey: 'created_by', title: tableTitle($renderHeader, $t('创建人')), minWidth: '100' },
          { colKey: 'column-6', title: tableTitle($renderHeader, $t('任务状态')), minWidth: '120' },
          { colKey: 'column-7', title: tableTitle($renderHeader, $t('操作')), width: '200' },
        ]"
        @page-change="next => updateTablePage(pagination, next, handlePageChange, handlePageLimitChange)"
      >
        <template #column-1="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ getShowIpList(row) }}</span>
            </div>
          </template>
        <template #column-2="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.file_path.join('; ') }}</span>
            </div>
          </template>
        <template #column-4="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.remark || '--' }}</span>
            </div>
          </template>
        <template #created_by="{ row }">
            <bk-user-display-name :user-id="row.created_by"></bk-user-display-name>
          </template>
        <template #column-6="{ row }">
            <div
              :class="{
                'task-status-warning': true,
                'task-status-success': row.download_status === 'downloadable' || row.download_status === 'redownloadable',
                'task-status-error': row.download_status === 'expired' || row.download_status === 'failed',
              }"
            >
              <span
                v-if="!notLoadingStatus.includes(row.download_status)"
                class="bk-icon icon-refresh"
              ></span>
              <span>{{ row.download_status_display }}</span>
              <span
                v-if="row.download_status === 'failed'"
                v-log-tooltip="{
                  disabled: !row.task_process_info,
                  content: row.task_process_info,
                }"
                class="bklog-icon bklog-info-fill"
              />
            </div>
          </template>
        <template #column-7="{ row }">
            <div class="task-operation-container">
              <span
                class="task-operation"
                @click="viewDetail(row)"
                >{{ $t('详情') }}</span
              >
              <span
                v-log-tooltip.top="{
                  content: row.message,
                  disabled: row.enable_clone,
                  delay: 500,
                }"
                :class="['task-operation', !row.enable_clone && 'cannot-click']"
                text
                @click="cloneTask(row)"
              >
                {{ $t('克隆') }}
              </span>
              <span
                v-if="row.download_status === 'downloadable'"
                class="task-operation"
                @click="downloadFile(row)"
              >
                {{ $t('下载') }}
              </span>
              <t-button
                v-if="row.download_status === 'redownloadable'"
                variant="text"
                theme="primary"
                :loading="retryingTasks.has(retryKey(row.task_id))"
                :disabled="retryingTasks.has(retryKey(row.task_id))"
                @click="reDownloadFile(row)"
              >
                {{ $t('重试') }}
              </t-button>
            </div>
          </template>
        <template #empty>
          <div v-if="!isLoading" class="bklog-table-empty-region">
            <empty-status
              :empty-type="emptyType"
              @operation="handleOperation"
            />
          </div>
        </template>
      </t-table>
    </management-list-loading>
    <!-- 表格侧边栏 -->
    <t-drawer
      v-model:visible="sideSlider.isShow"
      :z-index="drawerZIndex"
      drawer-class-name="bklog-compat-drawer"
      attach="body"
      close-on-esc-keydown
      close-on-overlay-click
      :footer="false"
      :header="$t('详情')"
      size="660px"
    >
      <template #body>
        <div
          v-if="sideSlider.isShow"
          v-loading="{ loading: sideSlider.isLoading, indicator: renderDrawerDetailSkeleton }"
          class="task-detail-content"
        >
          <list-box
            :mark="true"
            :title="sideSlider.data.task_process_info"
            icon="bklog-icon bklog-info-fill"
          />
          <task-status-detail :status-data="sideSlider.data.task_step_status" />
          <download-url :task-id="sideSlider.data.task_id" />
          <list-box
            :list="sideSlider.data.preview_directory"
            :title="$t('文件路径')"
            icon="bk-icon icon-sitemap"
          />
          <list-box
            :list="getDownloadTheTargetList(sideSlider.data)"
            :title="$t('文件来源主机')"
            icon="bk-icon icon-data"
          />
          <list-box
            :list="sideSlider.data.file_path"
            :title="$t('文件列表')"
            icon="bk-icon icon-file"
          />
          <list-box
            :list="sideSlider.data.expiration_date"
            :title="$t('过期时间')"
            icon="bk-icon icon-clock"
          />
          <text-filter-detail
            v-if="sideSlider.data.filter_type"
            :data="sideSlider.data"
          />
        </div>
      </template>
    </t-drawer>
  </div>
</template>

<script>
import { tablePagination, tableTitle, updateTablePage } from '@/shared/ui/table/table-state';

import { allocateOverlayZIndex } from '@/shared/global/overlay';
import { renderDrawerDetailSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { manageDraftCacheService } from '@/platform/persistence/index';
  import EmptyStatus from '@/shared/ui/empty-status/index';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
  import useUtils from '@/shared/composables/use-utils';

  import DownloadUrl from './download-url';
  import ListBox from './list-box';
  import TaskStatusDetail from './task-status-detail';
  import TextFilterDetail from './text-filter-detail';

  export default {
    name: 'ExtractHome',
    components: {
      ListBox,
      DownloadUrl,
      TaskStatusDetail,
      TextFilterDetail,
      EmptyStatus,
      ManagementListLoading,
    },
    data() {
      return {
        searchKeyword: '',
        isLoading: false,
        listRequestId: 0,
        retryingTasks: new Set(),
        // 列表数据
        taskList: [],
        pagination: {
          count: 0,
          current: 1,
          limit: 10,
        },
        // 轮询时间(s)
        timeout: 10,
        timeoutID: null,
        // 侧边栏
        drawerZIndex: undefined,
        sideSlider: {
          isLoading: false,
          isShow: false,
          data: {},
        },
        // 不需要转圈的状态
        notLoadingStatus: ['downloadable', 'redownloadable', 'expired', 'failed'],
        // 不需要轮询的状态
        doneStatus: ['redownloadable', 'expired', 'failed'],
        emptyType: 'empty',
        displayNameList: [],
      };
    },
    computed: {
      bkBizId() {
        return useApplicationStore().bkBizId;
      },
      pollingList() {
        // 需要轮询状态的下载项
        return this.taskList.filter(item => !this.doneStatus.includes(item.download_status));
      },
    },
    watch: {
      'sideSlider.isShow': {
        immediate: true,
        handler(visible) {
          if (visible) this.drawerZIndex = allocateOverlayZIndex('DRAWER');
        },
      },
      bkBizId() {
        this.pagination.current = 1;
        this.pagination.count = 0;
        this.taskList = [];
        this.displayNameList = [];
        this.initTaskList();
      },
    },
    created() {
      this.initTaskList();
    },
    mounted() {
      document.addEventListener('visibilitychange', this.handleVisibilityChange);
    },
    beforeUnmount() {
      this.listRequestId += 1;
      clearTimeout(this.timeoutID);
      document.removeEventListener('visibilitychange', this.handleVisibilityChange);
    },
    methods: {
    tableTitle,
    tablePagination,
    updateTablePage,
      renderDrawerDetailSkeleton,
      async initTaskList() {
        const requestId = ++this.listRequestId;
        const bizId = this.bkBizId;
        const isCurrent = () => requestId === this.listRequestId && bizId === this.bkBizId;
        try {
          clearTimeout(this.timeoutID);
          this.isLoading = true;
          this.emptyType = this.searchKeyword ? 'search-empty' : 'empty';
          const payload = {
            query: {
              bk_biz_id: bizId,
              page: this.pagination.current,
              pagesize: this.pagination.limit,
            },
          };
          if (this.searchKeyword) {
            payload.query.keyword = this.searchKeyword;
          }
          const res = await ServicesInstance.extract.getTaskList(payload);
          if (!isCurrent()) return;
          // 获取请求displayName的 ipList参数列表
          const tasks = res.data.list ?? [];
          const allIpList = tasks.reduce((pre, cur) => {
            if (!cur.enable_clone) return pre;
            pre.push(
              ...(cur.ip_list ?? []).map(item => {
                if (item?.bk_host_id) {
                  return {
                    host_id: item.bk_host_id,
                  };
                }
                return {
                  ip: item.ip ?? '',
                  cloud_id: item.bk_cloud_id ?? '',
                };
              }),
            );
            return pre;
          }, []);
          this.displayNameList = [];
          this.pagination.count = res.data.total;
          const { formatResponseListTimeZoneString } = useUtils();
          this.taskList = formatResponseListTimeZoneString(tasks, {}, ['created_at', 'updated_at']);
          this.timeout = res.data.timeout || 10;
          this.pollingTaskStatus();
          void this.queryDisplayName(allIpList, bizId).then(displayNames => {
            if (isCurrent()) this.displayNameList = displayNames;
          });
        } catch (e) {
          console.warn(e);
          if (isCurrent()) this.emptyType = '500';
        } finally {
          if (isCurrent()) this.isLoading = false;
        }
      },
      async queryDisplayName(hostList, bizId) {
        if (!hostList.length) return [];
        try {
          const res = await ServicesInstance.extract.getIpListDisplayName({
            data: {
              host_list: hostList,
            },
            params: {
              bk_biz_id: bizId,
            },
          });
          return res.data ?? [];
        } catch {
          return [];
        }
      },
      pollingTaskStatus() {
        if (this.$route.name !== 'extract-home') {
          clearTimeout(this.timeoutID);
          this.timeoutID = null;
          return;
        }

        const requestId = this.listRequestId;
        this.timeoutID = setTimeout(async () => {
          if (!this.pollingList.length) {
            return;
          }
          try {
            const res = await ServicesInstance.extract.pollingTaskStatus(
              {
                query: {
                  task_list: this.pollingList.map(item => item.task_id).join(','),
                },
              },
              { permissionMode: 'silent' },
            );

            if (requestId !== this.listRequestId) return;
            res.data.forEach(newItem => {
              const taskItem = this.taskList.find(item => item.task_id === newItem.task_id);
              if (taskItem) {
                taskItem.task_process_info = newItem.task_process_info;
                taskItem.download_status = newItem.download_status;
                taskItem.download_status_display = newItem.download_status_display;
              }
            });
          } catch (err) {
            console.warn(err);
          }
          if (requestId === this.listRequestId) this.pollingTaskStatus();
        }, this.timeout * 1000);
      },
      handleVisibilityChange() {
        if (document.hidden) {
          clearTimeout(this.timeoutID);
        } else {
          this.initTaskList();
        }
      },
      handleSearch() {
        this.pagination.current = 1;
        this.initTaskList();
      },
      async viewDetail(row) {
        try {
          this.sideSlider.isShow = true;
          this.sideSlider.isLoading = true;
          this.sideSlider.data = {};
          const res = await ServicesInstance.extract.getTaskDetail({
            params: {
              id: row.task_id,
            },
          });
          this.sideSlider.data = res.data;
        } catch (err) {
          console.warn(err);
        } finally {
          this.sideSlider.isLoading = false;
        }
      },
      handlePageChange(page) {
        if (this.pagination.current !== page) {
          this.pagination.current = page;
          this.initTaskList();
        }
      },
      handlePageLimitChange(limit) {
        this.pagination.limit = limit;
        this.pagination.current = 1;
        this.initTaskList();
      },
      handleCreateTask() {
        this.$router.push({
          name: 'extract-create',
          query: {
            ...this.$route.query,
          },
        });
      },
      // 克隆
      cloneTask(row) {
        if (!row.enable_clone) return;
        sessionStorage.setItem('cloneData', JSON.stringify(row));
        manageDraftCacheService.set('cloneData', row, { source: 'extract-home' }).catch(() => {});
        this.$router.push({
          name: 'extract-clone',
          query: {
            ...this.$route.query,
          },
        });
      },
      // 下载文件
      downloadFile({ task_id: taskId }) {
        let urlPrefix = window.AJAX_URL_PREFIX;
        if (!urlPrefix.endsWith('/')) urlPrefix += '/';
        const { bkBizId } = useApplicationStore();

        const downloadUrl = `${urlPrefix}log_extract/tasks/download/?task_id=${taskId}&bk_biz_id=${bkBizId}`;
        window.open(downloadUrl);
      },
      retryKey(taskId) {
        return `${this.bkBizId}:${taskId}`;
      },
      async reDownloadFile({ task_id }) {
        const bizId = this.bkBizId;
        const key = this.retryKey(task_id);
        if (this.retryingTasks.has(key)) return;
        this.retryingTasks.add(key);
        try {
          await ServicesInstance.extract.reDownloadFile({
            data: { task_id, bk_biz_id: bizId },
          });
          if (this.bkBizId === bizId && this.$route.name === 'extract-home') {
            await this.initTaskList();
          }
        } catch (e) {
          console.warn(e);
        } finally {
          this.retryingTasks.delete(key);
        }
      },
      // 列表的下载目标显示
      getShowIpList(row) {
        if (row.enable_clone) {
          return this.getIPDisplayNameList(row.ip_list).join('; ');
        }
        return row.ip_list.join('; ');
      },
      // 下载目标列表显示
      getDownloadTheTargetList(targetItem) {
        if (targetItem.enable_clone) {
          return this.getIPDisplayNameList(targetItem.ip_list);
        }
        return targetItem.ip_list;
      },
      getIPDisplayNameList(ipList) {
        // 获取displayName字符串列表
        if (ipList?.length) {
          return ipList.map(item => {
            return (
              this.displayNameList.find(dItem => {
                const hostMatch = item.bk_host_id === dItem.bk_host_id;
                const ipMatch = `${item.ip}_${item.bk_cloud_id}` === `${dItem.bk_host_innerip}_${dItem.bk_cloud_id}`;
                if (item?.bk_host_id) return hostMatch || ipMatch;
                return ipMatch;
              })?.display_name || item.ip || ''
            );
          });
        }
        return [];
      },
      handleSearchChange(val) {
        if (val === '' && !this.isLoading) {
          this.initTaskList();
        }
      },
      handleOperation(type) {
        if (type === 'clear-filter') {
          this.searchKeyword = '';
          this.pagination.current = 1;
          this.initTaskList();
          return;
        }

        if (type === 'refresh') {
          this.emptyType = 'empty';
          this.pagination.current = 1;
          this.initTaskList();
          return;
        }
      },
    },
  };
</script>

<style lang="scss" scoped>
@use '@/shared/ui/loading/shimmer' as *;
  .main-container {
    /*新增任务样式*/
    .option-container {
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 20px 0;

      .king-input-search {
        width: 486px;

        :deep(.icon-search) {
          &:hover {
            color: #3b84ff;
            cursor: pointer;
          }
        }
      }
    }

    /*表格内容样式*/
    :deep(.king-table) {
      background-color: var(--bklog-surface);

      /*分页下拉*/
      .bk-select-name {
        /* stylelint-disable-next-line declaration-no-important */
        width: 76px !important;
      }

      .task-operation-container {
        display: flex;
        align-items: center;

        .task-operation {
          margin-right: 12px;
          color: var(--bklog-brand-primary);
          cursor: pointer;
        }

        .cannot-click {
          color: #989dab;
          cursor: no-drop;
        }
      }

      .task-status-warning {
        display: flex;
        align-items: center;
        color: #ff9c01;

        .icon-info-fill {
          margin-left: 2px;
          cursor: pointer;
        }

        .icon-refresh {
          margin-right: 2px;
          @include loading-shimmer;
          color: transparent;
          &::before { content: ""; }

          @keyframes refresh-rotate {
            0% {
              transform: rotate(0deg);
            }

            100% {
              transform: rotate(360deg);
            }
          }
        }
      }

      .task-status-success {
        color: #2dcb56;
      }

      .task-status-error {
        color: #ea3636;
      }
    }
  }

  /*侧边栏插槽*/
  .task-detail-content {
    height: calc(100vh - 60px);
    padding-bottom: 20px;
    overflow: auto;

    :deep(.list-box-container) {
      padding: 14px 20px 10px;
      font-size: 15px;
      line-height: 40px;
      color: var(--bk-text-body);

      .list-title {
        display: flex;
        align-items: center;

        .bk-icon {
          margin-right: 6px;
          font-size: 14px;
        }

        .text {
          padding: 10px 0;
          margin: 0;
          font-size: 16px;
          font-weight: 500;
          line-height: 20px;
          color: var(--bk-text-strong);
          word-break: break-all;
        }

        &.mark {
          .bklog-icon {
            margin-right: 4px;
            font-size: 16px;
            color: #ea3636;
          }

          .text {
            color: #ea3636;
          }
        }
      }

      .list-box {
        border-top: 1px solid var(--bk-border-strong);

        .list-item {
          padding: 10px 0;
          line-height: 20px;
          word-break: break-all;
          border-bottom: 1px solid var(--bk-border-strong);

          &:hover {
            background-color: #f0f1f5;
          }
        }
      }
    }
  }
</style>
