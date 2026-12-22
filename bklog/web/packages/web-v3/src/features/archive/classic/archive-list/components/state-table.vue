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
    ref="scrollContainer"
    class="archive-state-list"
    @scroll.passive="handleScroll"
  >
    <section>
      <management-list-loading :loading="isTableLoading">
        <TTable
          class="state-table bklog-legacy-table is-borderless"
          :data="dataList"
          :columns="[
            { colKey: 'index_name', title: $t('索引名'), minWidth: 300 },
            { colKey: 'time_range', title: $t('数据起止时间'), minWidth: 200 },
            { colKey: 'expired_time', title: $t('剩余') },
            { colKey: 'store_size', title: $t('大小') },
            { colKey: 'state', title: $t('归档状态') },
            { colKey: 'is_stored', title: $t('是否已回溯'), width: 200 },
          ]"
          row-key="index_name"
          :empty="() => []"
          hover
        >
          <template #time_range="{ row }">
            {{ `${row.start_time} - ${row.end_time}` }}
          </template>
          <template #store_size="{ row }">
            {{ getFileSize(row.store_size) }}
          </template>
          <template #state="{ row }">
            <div class="restore-status">
              <span :class="`status-icon is-${row.state}`"></span>
              <span class="status-text">{{ stateMap[row.state] }}</span>
            </div>
          </template>
          <template #is_stored="{ row }">
            {{ row.is_stored ? $t('是') : $t('否') }}
          </template>
        </TTable>
      </management-list-loading>
      <template v-if="dataList.length">
        <div
          v-show="!isPageOver"
          v-loading="{ loading: true, indicator: renderListRefreshSkeleton }"
          style="height: 40px"
        ></div>
      </template>
    </section>
  </section>
</template>

<script>
  import { Table as TTable } from 'tdesign-vue-next';
  import { renderListRefreshSkeleton } from '@/shared/ui/loading/list-skeleton';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
  import { ServicesInstance } from '@/platform/services';

  import { formatFileSize } from '@/shared/lib/util';

  export default {
    name: 'ArchiveState',
    components: { ManagementListLoading, TTable },
    props: {
      archiveConfigId: {
        type: Number,
      },
    },
    data() {
      return {
        isTableLoading: false,
        throttle: false, // 滚动节流
        isPageOver: false,
        dataList: [],
        stateMap: {
          SUCCESS: this.$t('成功'),
          FAIL: this.$t('失败'),
          PARTIAL: this.$t('失败'),
          IN_PROGRESS: this.$t('回溯中'),
        },
        curPage: 0,
        pageSize: 20,
      };
    },
    created() {
      this.init();
    },
    methods: {
      renderListRefreshSkeleton,
      handleScroll() {
        if (this.throttle || this.isPageOver) {
          return;
        }
        this.throttle = true;
        setTimeout(() => {
          this.throttle = false;
          const el = this.$refs.scrollContainer;
          if (el.scrollHeight - el.offsetHeight - el.scrollTop < 60) {
            this.loadMore(el.scrollTop);
          }
        }, 200);
      },
      loadMore() {
        this.curPage = this.curPage + 1;
        this.requestData();
      },
      init() {
        this.isTableLoading = true;
        Promise.all([this.requestData()]).finally(() => {
          this.isTableLoading = false;
        });
      },
      requestData() {
        return new Promise(() => {
          ServicesInstance.archive.archiveConfig({
              query: {
                page: this.curPage,
                pagesize: this.pageSize,
              },
              params: {
                archive_config_id: this.archiveConfigId,
              },
            })
            .then(res => {
              const { data } = res;
              this.isPageOver = data.indices.length < this.pageSize;
              if (data.indices.length) {
                const list = [];
                data.indices.forEach(item => {
                  list.push({
                    ...item,
                  });
                });
                this.dataList.splice(this.dataList.length, 0, ...list);
              }
            })
            .finally(() => {
              this.isTableLoading = false;
            });
        });
      },
      operateHandler() {},
      getFileSize(size) {
        return formatFileSize(size);
      },
    },
  };
</script>

<style lang="scss">
@use '@/shared/styles/mixins/clearfix' as *;
  @use '@/shared/styles/conf' as *;
  @use '@/shared/styles/devops-common.scss' as *;
  .archive-state-list {
    max-height: 500px;
    overflow: auto;

    .state-table {
      th.is-first,
      td.is-first {
        padding-left: 80px;
      }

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

        &.is-SUCCESS {
          background: #6dd400;
        }

        &.is-FAIL,
        &.is-PARTIAL {
          background: #e02020;
        }

        &.is-IN_PROGRESS {
          background: #fe9c00;
        }
      }
    }
  }
</style>
