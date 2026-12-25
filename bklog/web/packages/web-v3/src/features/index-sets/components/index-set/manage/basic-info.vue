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
  <div class="data-storage-container">
    <section class="partial-content">
      <div class="header">
        <div class="main-title">
          {{ $t('基础信息') }}
        </div>
        <!-- 编辑按钮和创建人信息 -->
        <div
          v-if="isV2Enabled"
          class="edit-btn-container"
        >
          <t-button
            v-cursor="{ active: !editAuth }"
            style="min-width: 88px; color: var(--bklog-brand-primary, #3a84ff)"
            class="mr10"
            :theme="'default'"
            @click="handleClickEdit"
          >
            {{ $t('编辑') }}
          </t-button>
          <TPopup
            attach="body"
            placement="bottom-right"
            show-arrow
            :popper-options="{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }"
          >
            <t-button theme="default" class="history-record-button bklog-icon bklog-lishijilu" />
            <template #content>
              <div class="create-name-and-time">
                <div
                  v-for="item in createAndTimeData"
                  :key="item.key"
                >
                  <span>{{ item.label }}</span>
                  <span>
                    <template v-if="item.isUserAccount">
                      <bk-user-display-name :user-id="item.value" />
                    </template>
                    <template v-else>
                      {{ item.value }}
                    </template>
                  </span>
                </div>
              </div>
            </template>
          </TPopup>
        </div>
      </div>
      <dl class="description-list">
        <div class="description-row">
          <dt class="description-term">{{ $t('索引集名称') }}</dt>
          <dd
            v-log-overflow-tips
            class="description-definition"
          >
            {{ indexSetData.index_set_name || '--' }}
          </dd>
          <dt class="description-term">{{ $t('所属集群') }}</dt>
          <dd class="description-definition">
            <span
              v-log-tooltip.top="{
                content: `${indexSetData.storage_cluster_domain_name}:${indexSetData.storage_cluster_port}`,
                disabled: !(indexSetData.storage_display_name || indexSetData.storage_cluster_name),
              }"
              >{{ indexSetData.storage_display_name || indexSetData.storage_cluster_name || '-' }}</span
            >
          </dd>
        </div>
        <div class="description-row">
          <dt class="description-term">{{ $t('数据分类') }}</dt>
          <dd
            v-log-overflow-tips
            class="description-definition"
          >
            {{ categoryMap[indexSetData.category_id] || '--' }}
          </dd>
          <dt class="description-term">{{ $t('创建人') }}</dt>
          <dd class="description-definition">
            <bk-user-display-name :user-id="indexSetData.created_by"></bk-user-display-name>
          </dd>
        </div>
        <div class="description-row">
          <dt class="description-term">{{ $t('数据源') }}</dt>
          <dd
            v-log-overflow-tips
            class="description-definition"
          >
            {{ scenarioMap[indexSetData.scenario_id] || '--' }}
          </dd>
          <dt class="description-term">{{ $t('创建时间') }}</dt>
          <dd class="description-definition">{{ indexSetData.created_at || '--' }}</dd>
        </div>
      </dl>
    </section>
    <section
      style="margin-bottom: 20px"
      class="partial-content"
    >
      <div class="main-title">
        {{ $t('采集项') }}
        <TButton theme="primary" variant="text" :loading="tableLoading1" @click="fetchIndexes">
          <template #icon><span class="bk-icon icon-refresh" aria-hidden="true"></span></template>
          {{ $t('刷新') }}
        </TButton>
      </div>
      <management-list-loading :loading="tableLoading1">
        <t-table
        :data="pagedIndexesList"
        :max-height="526"
        :class="['bklog-legacy-table']"
        :row-key="'result_table_id'"
        :hover="true"
        :pagination="tablePagination(indexesPagination)"
        :disable-data-page="true"
        :columns="[
          { colKey: 'result_table_id', title: $t('索引') },
          { colKey: 'column-2', title: $t('状态') },
          { colKey: 'column-3', title: $t('主分片') },
          { colKey: 'column-4', title: $t('副本分片') },
          { colKey: 'column-5', title: $t('文档计数') },
          { colKey: 'column-6', title: $t('存储大小') },
          { colKey: 'column-7', title: $t('操作'), width: '150' },
        ]"
        @page-change="next => updateTablePage(indexesPagination, next, handleIndexesPageChange, handleIndexesLimitChange)"
      >
        <template #column-2="{ row }">
            <div :class="['status-text', row.stat.health]">
              {{ healthMap[row.stat.health] }}
            </div>
          </template>
        <template #column-3="{ row }">
            {{ row.stat.pri }}
          </template>
        <template #column-4="{ row }">
            {{ row.stat.rep }}
          </template>
        <template #column-5="{ row }">
            {{ row.stat['docs.count'] }}
          </template>
        <template #column-6="{ row }">
            {{ getFileSize(row.stat['store.size']) }}
          </template>
        <template #column-7="{ row }">
            <t-button :variant="(true) ? 'text' : ('base')"
              :disabled="pagedIndexesList.length === 1"
              theme="primary"

              @click="removeIndex(row)"
            >
              {{ $t('删除') }}
            </t-button>
          </template>
        <template #empty>
          <div class="bklog-table-empty-region">
            <empty-status
              v-if="!tableLoading1"
              :empty-type="indexesFailed ? '500' : 'empty'"
              @operation="fetchIndexes"
            />
          </div>
        </template>
      </t-table>
      </management-list-loading>
    </section>
    <section class="partial-content">
      <div class="main-title">
        {{ $t('操作记录') }}
        <TButton theme="primary" variant="text" :loading="tableLoading2" @click="fetchRecords">
          <template #icon><span class="bk-icon icon-refresh" aria-hidden="true"></span></template>
          {{ $t('刷新') }}
        </TButton>
      </div>
      <management-list-loading :loading="tableLoading2">
        <t-table
        :data="recordsData"
        :max-height="526"
        :class="['bklog-legacy-table', 'king-table']"
        :row-key="'id'"
        :hover="true"
        :pagination="tablePagination(recordsPagination)"
        :disable-data-page="true"
        :columns="[
          { colKey: 'column-1', title: $t('操作日期'), width: '200' },
          { colKey: 'content', title: $t('操作内容') },
          { colKey: 'created_by', title: $t('操作人'), width: '160' },
          { colKey: 'column-4', title: $t('操作结果'), width: '140' },
        ]"
        @page-change="next => updateTablePage(recordsPagination, next, handleRecordsPageChange, handleRecordsLimitChange)"
      >
        <template #column-1="{ row }">
            {{ row.created_at }}
          </template>
        <template #created_by="{ row }">
            <bk-user-display-name :user-id="row.created_by"></bk-user-display-name>
          </template>
        <template #column-4="{ row }">
            <div :class="['status-text', row.result && 'success-status']">
              {{ row.result ? $t('成功') : $t('失败') }}
            </div>
          </template>
        <template #empty>
          <div class="bklog-table-empty-region">
            <empty-status
              v-if="!tableLoading2"
              :empty-type="recordsFailed ? '500' : 'empty'"
              @operation="fetchRecords"
            />
          </div>
        </template>
      </t-table>
      </management-list-loading>
    </section>
  </div>
</template>

<script>
import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { tablePagination, updateTablePage } from '@/shared/ui/table/table-state';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

import { Button as TButton, Popup as TPopup } from 'tdesign-vue-next';
import EmptyStatus from '@/shared/ui/empty-status/index';
import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';

import { useCollectionStore } from '@/app/state/domains/collection-store';
import { ServicesInstance } from '@/platform/services';

  import { formatFileSize, utcFormatDate } from '@/shared/lib/util';
  import { presentPermission } from '@/shared/lib/permission-actions';

  import useUtils from '@/shared/composables/use-utils';
  import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';

  export default {
    components: {
    ManagementListLoading, EmptyStatus, TButton, TPopup },
    props: {
      indexSetData: {
        type: Object,
        required: true,
      },
      editAuth: {
        type: Boolean,
        default: false,
      },
      editAuthData: {
        type: Object,
        default: null,
      },
    },
    data() {
      return {
        indexesFailed: false,
        indexesRequest: 0,
        tableLoading1: true, // 采集项
        indexesData: [],
        // 健康状态，文案待定，先不国际化
        healthMap: {
          green: this.$t('健康'),
          yellow: this.$t('部分故障'),
          red: this.$t('严重故障'),
        },
        indexesPagination: {
          current: 1,
          limit: 10,
          count: 0,
        },
        recordsFailed: false,
        recordsRequest: 0,
        tableLoading2: true, // 操作记录
        recordsData: [],
        recordsPagination: {
          current: 1,
          limit: 10,
          count: 0,
        },
        createAndTimeData: [],
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, ['spaceUid', 'bkBizId']),
      ...mapPiniaState(useCollectionStore, ['scenarioMap']),
      isV2Enabled() {
        return isFeatureToggleOn('log_manage_v2', [String(this.bkBizId), String(this.spaceUid)]);
      },
      pagedIndexesList() {
        const start = (this.indexesPagination.current - 1) * this.indexesPagination.limit;
        const end = start + this.indexesPagination.limit;
        return this.indexesData.slice(start, end);
      },
      categoryMap() {
        const map = {};
        useGlobalsStore().$state.globalsData.category.forEach(child => {
          child.children.forEach(item => {
            map[item.id] = item.name;
          });
        });
        return map;
      },
    },
    mounted() {
      this.getCollectDetail();
      this.deferFetchTables();
    },
    beforeDestroy() {
      if (this.deferFetchTimer) {
        if (window.cancelIdleCallback) {
          window.cancelIdleCallback(this.deferFetchTimer);
        } else {
          window.clearTimeout(this.deferFetchTimer);
        }
        this.deferFetchTimer = null;
      }
    },
    methods: {
    tablePagination,
    updateTablePage,
      deferFetchTables() {
        const fetchTables = () => {
          if (this._isDestroyed || this._isBeingDestroyed) {
            return;
          }
          this.fetchIndexes();
          this.fetchRecords();
        };
        if (window.requestIdleCallback) {
          this.deferFetchTimer = window.requestIdleCallback(fetchTables, { timeout: 1500 });
        } else {
          this.deferFetchTimer = window.setTimeout(fetchTables, 300);
        }
      },
      getCollectDetail() {
        try {
          const { indexSetData } = this;
          const createAndTimeData = [
            {
              key: 'updated_by',
              label: this.$t('更新人'),
              isUserAccount: true,
            },
            {
              key: 'updated_at',
              label: this.$t('更新时间'),
            },
            {
              key: 'created_by',
              label: this.$t('创建人'),
              isUserAccount: true,
            },
            {
              key: 'created_at',
              label: this.$t('创建时间'),
            },
          ];
          this.createAndTimeData = createAndTimeData.map(item => {
            if (item.key === 'created_at' || item.key === 'updated_at') {
              item.value = utcFormatDate(indexSetData[item.key], true);
            } else {
              item.value = indexSetData[item.key];
            }
            return item;
          });
        } catch (e) {
          console.warn(e);
        }
      },
      handleClickEdit() {
        if (!this.editAuth && this.editAuthData) {
          presentPermission(useApplicationStore(), this.editAuthData);
          return;
        }
        const params = {};
        // bkdata/es 类型使用 index_set_id 作为 collectorId
        params.collectorId = this.indexSetData.index_set_id;
        const backRoute = this.$route.name;
        this.$router.push({
          name: 'collectEdit',
          params,
          query: {
            spaceUid: useApplicationStore().spaceUid,
            backRoute,
            type: 'basicInfo',
            typeKey: this.$route.query.typeKey,
            indexSetId: this.$route.query.indexSetId,
          },
        });
      },
      async fetchIndexes() {
        const request = ++this.indexesRequest;
        this.tableLoading1 = true;
        this.indexesFailed = false;
        try {
          // 获取索引列表
          const res = await ServicesInstance.indexSet.indexes({
            params: {
              index_set_id: this.indexSetData.index_set_id,
            },
          });
          if (request !== this.indexesRequest) return;
          this.indexesData = res.data.list;
          this.indexesPagination.count = res.data.total;
        } catch (e) {
          if (request !== this.indexesRequest) return;
          console.warn(e);
          this.indexesFailed = true;
          this.indexesData = [];
          this.indexesPagination.count = 0;
        } finally {
          if (request === this.indexesRequest) this.tableLoading1 = false;
        }
      },
      handleIndexesPageChange(page) {
        this.indexesPagination.current = page;
      },
      handleIndexesLimitChange(limit) {
        this.indexesPagination.limit = limit;
        this.indexesPagination.current = 1;
      },
      // 移除索引（采集项）
      removeIndex(row) {
        showConfirmation({
          title: `${this.$t('确认删除索引')}【${row.result_table_id}】`,
          maskClose: true,
          confirmLoading: true,
          width: 600,
          confirmFn: async () => {
            try {
              const scenarioId = this.$route.name.split('-')[0];
              const requestBody = {
                scenario_id: scenarioId,
                index_set_name: this.indexSetData.index_set_name,
                category_id: this.indexSetData.category_id,
                indexes: this.indexSetData.indexes.filter(item => item.result_table_id !== row.result_table_id),
                view_roles: [], // 兼容后端历史遗留代码
                space_uid: this.spaceUid,
              };
              if (this.$route.name.includes('track')) {
                // 全链路追踪
                requestBody.is_trace_log = true;
              }
              if (this.scenarioId === 'es') {
                Object.assign(requestBody, {
                  time_field: this.indexSetData.time_field,
                  time_field_type: this.indexSetData.time_field_type,
                  time_field_unit: this.indexSetData.time_field_unit,
                  storage_cluster_id: this.indexSetData.storage_cluster_id,
                });
              }
              const res = await ServicesInstance.indexSet.update({
                params: {
                  index_set_id: this.$route.params.indexSetId,
                },
                data: requestBody,
              });
              this.indexesData.splice(
                this.indexesData.findIndex(item => item === row),
                1,
              );
              this.indexesPagination.count -= 1;
              useCollectionStore().updateCurIndexSet(res.data);
              this.messageSuccess(this.$t('删除成功'));
            } catch (e) {
              console.warn(e);
            }
          },
        });
      },
      async fetchRecords() {
        const request = ++this.recordsRequest;
        this.tableLoading2 = true;
        this.recordsFailed = false;
        try {
          // 获取操作记录数据
          const res = await ServicesInstance.indexSet.getOperationRecord({
            query: {
              bk_biz_id: this.bkBizId,
              record_type: 'index_set',
              record_object_id: this.indexSetData.index_set_id,
              page: this.recordsPagination.current,
              pagesize: this.recordsPagination.limit,
            },
          });
          if (request !== this.recordsRequest) return;
          const { formatResponseListTimeZoneString } = useUtils();
          this.recordsData = formatResponseListTimeZoneString(res.data.list || [], {}, ['created_at', 'updated_at']);
          this.recordsPagination.count = res.data.total;
        } catch (e) {
          if (request !== this.recordsRequest) return;
          console.warn(e);
          this.recordsFailed = true;
          this.recordsData = [];
          this.recordsPagination.count = 0;
        } finally {
          if (request === this.recordsRequest) this.tableLoading2 = false;
        }
      },
      handleRecordsPageChange(page) {
        this.recordsPagination.current = page;
        this.fetchRecords();
      },
      handleRecordsLimitChange(limit) {
        this.recordsPagination.limit = limit;
        this.recordsPagination.current = 1;
        this.fetchRecords();
      },
      getFileSize(size) {
        return formatFileSize(size);
      },
    },
  };
</script>

<style lang="scss" scoped>
  .description-list {
    font-size: 12px;
    line-height: 16px;

    .description-row {
      display: flex;
      align-items: center;
    }

    .description-term {
      min-width: 120px;
      height: 40px;
      padding-right: 20px;
      color: var(--bk-text-body);
      text-align: right;
    }

    .description-definition {
      width: 200px;
      height: 40px;
      margin-right: 10px;
      overflow: hidden;
      color: var(--bk-text-strong);
      text-overflow: ellipsis;
      white-space: nowrap;
    }
  }

  .king-table {
    :deep(.bk-table-body) {
      .cell {
        padding-top: 8px;
        padding-bottom: 8px;
      }
    }
  }

  .status-text {
    color: #ea3636;

    &.success-status {
      color: #2dcb56;
    }

    &.green {
      color: #2dcb56;
    }

    &.yellow {
      color: #ff9c01;
    }

    &.red {
      color: #ea3636;
    }
  }

  .header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin-bottom: 16px;
    border-bottom: 1px solid var(--bk-border-strong);
    position: relative;

    .main-title {
      border-bottom: none;
      margin-bottom: 0;
    }

    .edit-btn-container {
      position: absolute;
      right: 0;
      top: -4px;
      display: flex;
      align-items: center;
      gap: 10px;

      .history-record-button {
        width: var(--bklog-control-size-medium);
        min-width: var(--bklog-control-size-medium);
        height: var(--bklog-control-size-medium);
        padding: 0;
        color: var(--td-text-color-secondary);
        background: var(--td-bg-color-container);
      }
    }
  }
</style>
