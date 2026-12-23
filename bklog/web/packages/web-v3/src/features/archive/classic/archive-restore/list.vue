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
    class="log-archive-restore"
    data-test-id="archive_section_restoreContainer"
  >
    <section class="top-operation">
      <t-button
        class="fl"
        data-test-id="restoreContainer_button_addNewRestore"
        theme="primary"
        @click="handleCreate"
      >
        {{ $t('回溯') }}
      </t-button>
      <div class="restore-search fr">
        <t-input
          v-model="params.keyword"
          :clearable="true"
          data-test-id="restoreContainer_input_searchRestoreItem"
          @change="handleSearchChange"
          @enter="search"
          placeholder=""
        >
          <template #suffix>
            <i class="bk-icon icon-search"></i>
          </template>
        </t-input>
      </div>
    </section>
    <section class="log-restore-table">
      <management-list-loading :loading="isTableLoading">
        <t-table
        :data="dataList"
        data-test-id="restoreContainer_div_restoreTable"
        :class="['bklog-legacy-table', 'restore-table']"
        :row-key="'archive_restore_id'"
        :hover="true"
        :pagination="tablePagination(pagination, pagination.limitList)"
        :disable-data-page="true"
        :columns="[
          { colKey: 'column-1', title: tableTitle($renderHeader, $t('索引集名称')), minWidth: '200' },
          { colKey: 'column-2', title: tableTitle($renderHeader, $t('归档项')) },
          { colKey: 'column-3', title: tableTitle($renderHeader, $t('时间范围')), minWidth: '240' },
          { colKey: 'column-4', title: tableTitle($renderHeader, $t('资源占用')), className: 'filter-column' },
          { colKey: 'column-5', title: tableTitle($renderHeader, $t('过期时间')), minWidth: '120' },
          { colKey: 'column-6', title: tableTitle($renderHeader, $t('回溯状态')) },
          { colKey: 'column-7', title: tableTitle($renderHeader, $t('是否过期')) },
          { colKey: 'column-8', title: tableTitle($renderHeader, $t('操作')), width: '180' },
        ]"
        @page-change="next => updateTablePage(pagination, next, handlePageChange, handleLimitChange)"
      >
        <template #column-1="props">
            {{ props.row.index_set_name }}
          </template>
        <template #column-2="props">
            {{ props.row.instance_name }}
          </template>
        <template #column-3="props">
            {{ `${props.row.start_time} - ${props.row.end_time}` }}
          </template>
        <template #column-4="props">
            {{ getFileSize(props.row.total_store_size) }}
          </template>
        <template #column-5="props">
            {{ props.row.expired_time }}
          </template>
        <template #column-6="props">
            <div class="restore-status">
              <span :class="`status-icon is-${props.row.status}`"></span>
              <span class="status-text">{{ props.row.status_name }}</span>
            </div>
          </template>
        <template #column-7="props">
            {{ props.row.is_expired ? $t('是') : $t('否') }}
          </template>
        <template #column-8="props">
            <div class="restore-table-operate">
              <!-- 检索 -->
              <log-button
                ext-cls="mr10 king-button"
                :button-text="$t('检索')"
                :cursor-active="!(props.row.permission && props.row.permission[authorityMap.SEARCH_LOG_AUTH])"
                :disabled="props.row.is_expired"
                theme="primary"
                text
                @on-click="operateHandler(props.row, 'search')"
              >
              </log-button>
              <!-- 编辑 -->
              <t-button :variant="(true) ? 'text' : ('base')"
                v-cursor="{
                  active: !(props.row.permission && props.row.permission[authorityMap.MANAGE_COLLECTION_AUTH]),
                }"
                class="mr10 king-button"
                :disabled="props.row.is_expired"
                theme="primary"

                @click.stop="operateHandler(props.row, 'edit')"
              >
                {{ $t('编辑') }}
              </t-button>
              <!-- 删除 -->
              <t-button :variant="(true) ? 'text' : ('base')"
                v-cursor="{
                  active: !(props.row.permission && props.row.permission[authorityMap.MANAGE_COLLECTION_AUTH]),
                }"
                class="mr10 king-button"
                :disabled="props.row.is_expired"
                theme="primary"

                @click.stop="operateHandler(props.row, 'delete')"
              >
                {{ $t('删除') }}
              </t-button>
            </div>
          </template>
        <template #empty>
          <div>
            <empty-status
              :empty-type="emptyType"
              @operation="handleOperation"
            />
          </div>
        </template>
      </t-table>
      </management-list-loading>
    </section>
    <!-- 新增/编辑回溯 -->
    <RestoreSlider
      v-if="isRenderSlider"
      :edit-restore="editRestore"
      v-model:show-slider="showSlider"
      @updated="handleUpdated"
    />
  </section>
</template>

<script>
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { tablePagination, tableTitle, updateTablePage } from '@/shared/ui/table/table-state';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { formatFileSize } from '@/shared/lib/util';
  import { requestPermission } from '@/shared/lib/permission-actions';
  import EmptyStatus from '@/shared/ui/empty-status/index';

  import useUtils from '@/shared/composables/use-utils';

  import * as authorityMap from '../../../../shared/lib/authority-map';
  import RestoreSlider from './restore-slider';

  export default {
    name: 'ArchiveRestore',
    components: {
    ManagementListLoading,
      RestoreSlider,
      EmptyStatus,
    },
    data() {
      return {
        isTableLoading: false,
        isRenderSlider: true,
        showSlider: false,
        editRestore: null,
        timer: null,
        timerNum: 0,
        keyword: '',
        dataList: [],
        restoreIds: [], // 异步获取状态参数
        pagination: {
          current: 1,
          count: 0,
          limit: 10,
          limitList: [10, 20, 50, 100],
        },
        params: {
          keyword: '',
        },
        emptyType: 'empty',
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
      }),
      authorityMap() {
        return authorityMap;
      },
    },
    created() {
      this.search();
    },
    beforeUnmount() {
      this.timerNum = -1;
      this.stopStatusPolling();
    },
    methods: {
    tableTitle,
    tablePagination,
    updateTablePage,
      search() {
        this.pagination.current = 1;
        this.stopStatusPolling();
        this.requestData();
      },
      handleFilterChange(data) {
        Object.keys(data).forEach(item => {
          this.params[item] = data[item].join('');
        });
        this.pagination.current = 1;
        this.search();
      },
      handleCreate() {
        this.showSlider = true;
        this.editRestore = null;
      },
      /**
       * 分页变换
       * @param  {Number} page 当前页码
       * @return {[type]}      [description]
       */
      handlePageChange(page) {
        if (this.pagination.current !== page) {
          this.pagination.current = page;
          this.stopStatusPolling();
          this.requestData();
        }
      },
      /**
       * 分页限制
       * @param  {Number} page 当前页码
       * @return {[type]}      [description]
       */
      handleLimitChange(page) {
        if (this.pagination.limit !== page) {
          this.pagination.current = 1;
          this.pagination.limit = page;
          this.stopStatusPolling();
          this.requestData();
        }
      },
      // 轮询
      startStatusPolling() {
        this.timerNum += 1;
        const { timerNum } = this;
        this.stopStatusPolling();
        this.timer = setTimeout(() => {
          timerNum === this.timerNum && this.restoreIds && this.requestRestoreStatus(true);
        }, 10000);
      },
      stopStatusPolling() {
        clearTimeout(this.timer);
      },
      requestRestoreList() {
        return new Promise((resolve, reject) => {
          ServicesInstance.archive.restoreList({
              query: {
                ...this.params,
                bk_biz_id: this.bkBizId,
                page: this.pagination.current,
                pagesize: this.pagination.limit,
              },
            })
            .then(res => {
              const { data } = res;
              const { formatResponseListTimeZoneString } = useUtils();
              this.restoreIds = [];
              this.pagination.count = data.total;
              this.restoreIds = [];
              const formattedList = formatResponseListTimeZoneString(data.list || [], {}, [
                'expired_time',
                'created_at',
                'updated_at',
              ]);
              formattedList.forEach(row => {
                row.status = '';
                row.status_name = '';
                this.restoreIds.push(row.restore_config_id);
              });
              this.dataList.splice(0, this.dataList.length, ...formattedList);
              resolve(res);
            })
            .catch(err => {
              reject(err);
            })
            .finally(() => {
              this.isTableLoading = false;
            });
        });
      },
      requestData() {
        this.isTableLoading = true;
        this.emptyType = this.params.keyword ? 'search-empty' : 'empty';
        Promise.all([this.requestRestoreList()])
          .then(() => {
            if (this.restoreIds.length) {
              this.requestRestoreStatus();
            }
          })
          .catch(() => {
            this.emptyType = '500';
          })
          .finally(() => {
            this.isTableLoading = false;
          });
      },
      requestRestoreStatus(isPrivate) {
        const { timerNum } = this;
        ServicesInstance.archive.getRestoreStatus(
          {
            data: {
              restore_config_ids: this.restoreIds,
            },
          },
          ...(isPrivate ? [{ permissionMode: 'silent' }] : []),
        )
          .then(res => {
            if (timerNum === this.timerNum) {
              this.statusHandler(res.data || []);
              this.startStatusPolling();
            }
            if (!isPrivate) {
              this.loadingStatus = true;
            }
          })
          .catch(() => {
            if (isPrivate) {
              this.stopStatusPolling();
            }
          });
      },
      statusHandler(data) {
        data.forEach(item => {
          this.dataList.forEach(row => {
            if (row.restore_config_id === item.restore_config_id) {
              const completeCount = item.complete_doc_count;
              const totalCount = item.total_doc_count;

              if (completeCount >= totalCount) {
                row.status = 'finish';
                row.status_name = this.$t('完成');
              }
              if (completeCount === 0) {
                row.statusHandler = 'unStart';
                row.status_name = this.$t('未开始');
              }
              if (completeCount > 0 && completeCount < totalCount) {
                const precent = `${Math.round((completeCount / totalCount) * 100)}%`;
                row.status = 'restoring';
                row.status_name = `${this.$t('回溯中')}(${precent})`;
              }
            }
          });
        });
      },
      handleUpdated() {
        this.showSlider = false;
        this.search();
      },
      operateHandler(row, operateType) {
        if (operateType === 'search') {
          if (!row.permission?.[authorityMap.SEARCH_LOG_AUTH]) {
            return this.getOptionApplyData({
              action_ids: [authorityMap.SEARCH_LOG_AUTH],
              resources: [
                {
                  type: 'indices',
                  id: row.index_set_id,
                },
              ],
            });
          }
        }

        if (operateType === 'edit' || operateType === 'delete') {
          if (!row.permission?.[authorityMap.MANAGE_COLLECTION_AUTH]) {
            return this.getOptionApplyData({
              action_ids: [authorityMap.MANAGE_COLLECTION_AUTH],
              resources: [
                {
                  type: 'collection',
                  id: row.instance_id,
                },
              ],
            });
          }
        }

        if (operateType === 'search') {
          this.$router.push({
            name: 'retrieve',
            params: {
              indexId: row.index_set_id,
            },
          });
          return;
        }

        if (operateType === 'edit') {
          this.editRestore = row;
          this.showSlider = true;
          return;
        }

        if (operateType === 'delete') {
          showConfirmation({
            type: 'warning',
            title: this.$t('确认删除该回溯？'),
            confirmFn: () => {
              this.requestDelete(row);
            },
          });
        }
      },
      requestDelete(row) {
        ServicesInstance.archive.deleteRestore({
            params: {
              restore_config_id: row.restore_config_id,
            },
          })
          .then(res => {
            if (res.result) {
              const page =
                this.dataList.length <= 1
                  ? this.pagination.current > 1
                    ? this.pagination.current - 1
                    : 1
                  : this.pagination.current;
              this.messageSuccess(this.$t('删除成功'));
              if (page !== this.pagination.current) {
                this.handlePageChange(page);
              } else {
                this.requestData();
              }
            }
          })
          .catch(() => {});
      },
      getFileSize(size) {
        return formatFileSize(size);
      },
      async getOptionApplyData(paramData) {
        try {
          this.isTableLoading = true;
          await requestPermission(useApplicationStore(), paramData);
        } catch (err) {
          console.warn(err);
        } finally {
          this.isTableLoading = false;
        }
      },
      handleSearchChange(val) {
        if (val === '' && !this.isTableLoading) {
          this.search();
        }
      },
      handleOperation(type) {
        if (type === 'clear-filter') {
          this.params.keyword = '';
          this.search();
          return;
        }

        if (type === 'refresh') {
          this.emptyType = 'empty';
          this.search();
          return;
        }
      },
    },
  };
</script>

<style lang="scss">
@use '@/shared/styles/mixins/clearfix' as *;
  @use '@/shared/styles/conf' as *;
  @use '@/shared/styles/devops-common.scss' as *;
  .log-archive-restore {
    padding: 20px 24px;

    .top-operation {
      margin-bottom: 20px;

      @include clearfix;

      .t-button {
        width: 120px;
      }
    }

    .restore-search {
      width: 320px;
    }

    .restore-table {
      .filter-column {
        .cell {
          display: flex;
        }
      }

      .restore-status {
        display: flex;
        align-items: center;
      }

      .status-icon {
        display: inline-block;
        width: 4px;
        height: 4px;
        margin-right: 6px;
        border-radius: 50%;

        &.is-finish {
          background: #6dd400;
        }

        &.is-unStart {
          background: #e02020;
        }

        &.is-restoring {
          background: #fe9c00;
        }
      }
    }
  }
</style>
