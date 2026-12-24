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
    class="log-archive-list"
    data-test-id="archive_section_archiveList"
  >
    <section class="top-operation">
      <t-button
        class="fl"
        data-test-id="archiveList_button_newArchive"
        theme="primary"
        @click="handleCreate"
      >
        {{ $t('归档') }}
      </t-button>
      <div class="list-search fr">
        <t-input
          v-model="keyword"
          :clearable="true"
          data-test-id="archiveList_input_searchListItem"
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
    <section class="log-archive-table">
      <management-list-loading :loading="isTableLoading">
        <t-table
          :data="dataList"
          data-test-id="archiveList_section_tableList"
          :class="['bklog-legacy-table', 'archive-table']"
          :row-key="'archive_config_id'"
          :hover="true"
          :pagination="tablePagination(pagination, pagination.limitList)"
          :disable-data-page="true"
          :columns="[
            { colKey: 'column-1', title: 'ID', width: '100' },
            { colKey: 'column-2', title: tableTitle($renderHeader, $t('名称')) },
            { colKey: 'column-3', title: tableTitle($renderHeader, $t('过期设置')) },
            { colKey: 'column-4', title: tableTitle($renderHeader, $t('总大小')) },
            { colKey: 'column-5', title: tableTitle($renderHeader, $t('索引数量')) },
            { colKey: 'target_snapshot_repository_name', title: tableTitle($renderHeader, $t('归档仓库')) },
            { colKey: 'column-7', title: tableTitle($renderHeader, $t('操作')), width: '200' },
          ]"
          :expanded-row="'expandedRow'"
          @page-change="next => updateTablePage(pagination, next, handlePageChange, handleLimitChange)"
          @filter-change="value => (handleFilterChange)(tableFilterValues(value))"
        >
          <template #expandedRow="props">
              <div class="state-table-wrapper">
                <state-table :archive-config-id="props.row.archive_config_id" />
              </div>
            </template>
          <template #column-1="props">
              {{ props.row.archive_config_id }}
            </template>
          <template #column-2="props">
              {{ props.row.instance_name }}
            </template>
          <template #column-3="props">
              <!-- `${props.row.snapshot_days}天` -->
              {{ getExpiredDays(props) }}
            </template>
          <template #column-4="props">
              {{ getFileSize(props.row.store_size) }}
            </template>
          <template #column-5="props">
              {{ props.row.index_count }}
            </template>
          <template #target_snapshot_repository_name="props">
              {{ props.row.target_snapshot_repository_name }}
            </template>
          <template #column-7="props">
              <div class="collect-table-operate">
                <!-- 回溯 -->
                <t-button :variant="(true) ? 'text' : ('base')"
                  v-cursor="{
                    active: !(props.row.permission && props.row.permission[authorityMap.MANAGE_COLLECTION_AUTH]),
                  }"
                  class="mr10 king-button"
                  theme="primary"

                  @click.stop="operateHandler(props.row, 'restore')"
                >
                  {{ $t('回溯') }}
                </t-button>
                <!-- 编辑 -->
                <t-button :variant="(true) ? 'text' : ('base')"
                  v-cursor="{
                    active: !(props.row.permission && props.row.permission[authorityMap.MANAGE_COLLECTION_AUTH]),
                  }"
                  class="mr10 king-button"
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
                  theme="primary"

                  @click.stop="operateHandler(props.row, 'delete')"
                >
                  {{ $t('删除') }}
                </t-button>
              </div>
            </template>
          <template #empty>
            <div class="bklog-table-empty-region">
              <empty-status
                :empty-type="emptyType"
                @operation="handleOperation"
              />
            </div>
          </template>
        </t-table>
      </management-list-loading>
    </section>
    <!-- 新增/编辑归档 -->
    <archive-slider
      v-if="isRenderSlider"
      :edit-archive="editArchive"
      v-model:show-slider="showSlider"
      @updated="handleUpdated"
    />

    <!-- 新建回溯 -->
    <restore-slider
      :archive-id="editArchiveId"
      v-model:show-slider="showRestoreSlider"
      @updated="handleUpdatedRestore"
    />
  </section>
</template>

<script>
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { tableFilterValues, tablePagination, tableTitle, updateTablePage } from '@/shared/ui/table/table-state';

  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { formatFileSize, clearTableFilter } from '@/shared/lib/util';
  import EmptyStatus from '@/shared/ui/empty-status/index';

  import useUtils from '@/shared/composables/use-utils';

  import * as authorityMap from '../../../../shared/lib/authority-map';
  import RestoreSlider from '../archive-restore/restore-slider.vue';
  import ArchiveSlider from './components/archive-slider';
  import StateTable from './components/state-table.vue';

  export default {
    name: 'ArchiveList',
    components: {
      ManagementListLoading,
      StateTable,
      ArchiveSlider,
      RestoreSlider,
      EmptyStatus,
    },
    data() {
      return {
        isTableLoading: false,
        isRenderSlider: true,
        showRestoreSlider: false,
        showSlider: false,
        keyword: '',
        curExpandArchiveId: '', // 展开当前归档项
        editArchiveId: null, // 回溯归档项id
        editArchive: null,
        dataList: [],
        pagination: {
          current: 1,
          count: 0,
          limit: 10,
          limitList: [10, 20, 50, 100],
        },
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        bkBizId: 'bkBizId',
      }),
      authorityMap() {
        return authorityMap;
      },
      repositoryFilters() {
        return [];
      },
    },
    created() {
      this.search();
    },
    methods: {
    tableTitle,
    tablePagination,
    updateTablePage,
    tableFilterValues,
      search() {
        this.pagination.current = 1;
        this.requestData();
      },
      handleFilterChange() {},
      handleCreate() {
        this.editArchive = null;
        this.showSlider = true;
      },
      /**
       * 分页变换
       * @param  {Number} page 当前页码
       * @return {[type]}      [description]
       */
      handlePageChange(page) {
        if (this.pagination.current !== page) {
          this.pagination.current = page;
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
          this.requestData();
        }
      },
      requestData() {
        this.isTableLoading = true;
        this.emptyType = this.keyword ? 'search-empty' : 'empty';
        ServicesInstance.archive.getArchiveList({
            query: {
              ...this.params,
              keyword: this.keyword,
              bk_biz_id: this.bkBizId,
              page: this.pagination.current,
              pagesize: this.pagination.limit,
            },
          })
          .then(res => {
            const { data } = res;
            const { formatResponseListTimeZoneString } = useUtils();
            this.pagination.count = data.total;
            this.dataList = formatResponseListTimeZoneString(data.list || []);
          })
          .catch(err => {
            console.warn(err);
          })
          .finally(() => {
            this.isTableLoading = false;
          });
      },
      handleUpdated() {
        this.showSlider = false;
        this.search();
      },
      handleUpdatedRestore() {
        this.showRestoreSlider = false;
        this.editArchiveId = null;
      },
      operateHandler(row, operateType) {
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

        if (operateType === 'restore') {
          this.editArchiveId = row.archive_config_id;
          this.showRestoreSlider = true;
        }

        if (operateType === 'edit') {
          this.editArchive = row;
          this.showSlider = true;
          return;
        }

        if (operateType === 'delete') {
          showConfirmation({
            type: 'warning',
            subTitle: this.$t('当前归档ID为{n}，确认要删除？', { n: row.archive_config_id }),
            confirmFn: () => {
              this.requestDelete(row);
            },
          });
        }
      },
      requestDelete(row) {
        ServicesInstance.archive.deleteArchive({
            params: {
              archive_config_id: row.archive_config_id,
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
      async getOptionApplyData(paramData) {
        try {
          this.isTableLoading = true;
          const res = await useApplicationStore().getApplyData(paramData);
          useApplicationStore().updateState({ authDialogData: res.data });
        } catch (err) {
          console.warn(err);
        } finally {
          this.isTableLoading = false;
        }
      },
      getFileSize(size) {
        return formatFileSize(size);
      },
      getExpiredDays(props) {
        return props.row.snapshot_days ? `${props.row.snapshot_days} ${this.$t('天')}` : this.$t('永久');
      },
      handleSearchChange(val) {
        if (val === '' && !this.isTableLoading) {
          this.search();
        }
      },
      handleOperation(type) {
        if (type === 'clear-filter') {
          this.keyword = '';
          clearTableFilter(this.$refs.cleanTable);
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
  .log-archive-list {
    padding: 20px 24px;

    .top-operation {
      margin-bottom: 20px;

      @include clearfix;

      .t-button {
        width: 120px;
      }
    }

    .list-search {
      width: 320px;
    }

    .archive-table {
      .filter-column {
        .cell {
          display: flex;
        }
      }
    }

    .bk-table-body td.bk-table-expanded-cell {
      padding: 0;
    }
  }
</style>
