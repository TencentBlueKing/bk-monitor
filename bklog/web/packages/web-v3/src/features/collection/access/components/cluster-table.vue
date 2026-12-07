<!-- eslint-disable vue/no-deprecated-slot-attribute -->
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
  <div class="cluster-container">
    <div class="cluster-title">
      <div
        :class="['cluster-title-container', !isShowTable && 'is-active']"
        @click="isShowTable = !isShowTable"
      >
        <span class="bk-icon icon-angle-up-fill"></span>
        <p>{{ tableShowType ? $t('共享集群') : $t('业务独享集群') }}</p>
        <p
          v-if="!tableShowType"
          class="title-tips"
        >
          {{ $t('您可以随时切换所选集群。切换集群后，不会造成数据丢失。原数据将在新集群存储时长到期后自动清除。') }}
        </p>
      </div>
    </div>
    <div
      v-show="isShowTable"
      class="cluster-main"
    >
      <template v-if="tableLoading || tableList.length">
        <management-list-loading :loading="tableLoading">
          <bk-table
            class="cluster-table"
            :data="tableList"
            :max-height="254"
            @row-click="handleSelectCluster"
          >
            <bk-table-column
              native-cell-slot
              :label="$t('集群名')"
              :render-header="$renderHeader"
              min-width="240"
            >
              <template #default="{ row }">
                <t-radio :checked="clusterSelect === row.storage_cluster_id">
                  <div
                    v-log-overflow-tips
                    class="overflow-tips"
                  >
                    <span @click.stop>{{ row.storage_display_name }}</span>
                  </div>
                </t-radio>
              </template>
            </bk-table-column>
            <bk-table-column
              native-cell-slot
              :label="$t('总量')"
              :render-header="$renderHeader"
              min-width="100"
            >
              <template #default="{ row }">
                <span>{{ formatFileSize(row.storage_total) }}</span>
              </template>
            </bk-table-column>
            <bk-table-column
              native-cell-slot
              :label="$t('空闲率')"
              :render-header="$renderHeader"
              min-width="110"
            >
              <template #default="{ row }">
                <div class="percent">
                  <div class="percent-progress">
                    <t-progress
                      :percentage="Number(((getPercent(row)) * 100).toFixed(0))"
                      :label="false"
                      :color="'#2dcb56'"
                    ></t-progress>
                  </div>
                  <span>{{ `${100 - row.storage_usage}%` }}</span>
                </div>
              </template>
            </bk-table-column>
            <bk-table-column
              :label="$t('索引数')"
              :render-header="$renderHeader"
              prop="index_count"
            ></bk-table-column>
            <bk-table-column
              v-if="tableShowType"
              :label="$t('业务数')"
              :render-header="$renderHeader"
              prop="biz_count"
            >
            </bk-table-column>
          </bk-table>
        </management-list-loading>
        <div
          v-show="!!activeItem && !isDorisMode"
          class="cluster-illustrate"
        >
          <p class="illustrate-title">{{ $t('说明') }}</p>
          <div
            v-en-class="'en-container'"
            class="illustrate-container"
          >
            <div
              v-for="[key, value] of Object.entries(illustrateLabelData)"
              :key="key"
            >
              <span class="illustrate-label">{{ key }}：</span>
              <span class="illustrate-value">{{ value }}</span>
            </div>
          </div>
          <div class="illustrate-list">
            <pre>{{ description }}</pre>
          </div>
        </div>
      </template>
      <template v-else>
        <div class="noData-container">
          <div class="bklog-table-empty-region">
            <empty-status
              :show-text="false"
              empty-type="empty"
            >
              <div class="noData-message">
                <p class="empty-message">
                  {{
                    tableShowType
                      ? $t('当前还没有共享集群，请联系平台管理员提供')
                      : $t('当前还没有业务独享集群，快去创建吧')
                  }}
                </p>
                <p
                  v-if="!tableShowType"
                  class="button-text"
                  @click="handleCreateCluster"
                >
                  {{ $t('创建集群') }}
                </p>
              </div>
            </empty-status>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>
<script>
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
import { mapState as mapPiniaState } from 'pinia';


import { useApplicationStore } from '@/app/state/domains/application-store';
import EmptyStatus from '@/shared/ui/empty-status/index';


  import { formatFileSize } from '../../../../shared/lib/util';

  export default {
  emits: ["update:is-change-select","update:isChangeSelect","update:storage-cluster-id","update:storageClusterId"],

    components: {
      ManagementListLoading,
      EmptyStatus,
    },
    props: {
      tableList: {
        type: Array,
        default: () => [],
      },
      tableType: {
        type: String,
        default: 'shared',
      },
      storageClusterId: {
        type: [Number, String],
        require: true,
      },
      isChangeSelect: {
        type: Boolean,
        require: true,
      },
      externalDorisMode: {
        type: Boolean,
        default: false,
      },
      tableLoading: {
        type: Boolean,
        default: false,
      },
    },
    data() {
      return {
        isShowTable: true,
        clusterSelect: null,
        illustrateLabelData: {
          [this.$t('副本数')]: '',
          [this.$t('过期时间')]: '',
          [this.$t('热冷数据')]: '',
          [this.$t('日志归档')]: '',
        },
        description: '',
        activeItem: null,
        isShow: false,
        throttle: false,
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {
        curCollect: state => state.collect.curCollect,
      }),
      tableShowType() {
        return this.tableType !== 'exclusive';
      },
      isDorisMode() {
        return this.externalDorisMode;
      },
    },
    watch: {
      storageClusterId(val) {
        if (val === undefined) return;
        this.clusterSelect = val;
        this.activeItem = this.tableList.find(item => item.storage_cluster_id === val);
        if (this.activeItem) {
          const { number_of_replicas_max: replicasMax, retention_days_max: daysMax } = this.activeItem.setup_config;
          const { enable_hot_warm: hotWarm, enable_archive: archive } = this.activeItem;
          this.illustrateLabelData = {
            [this.$t('副本数')]: `${this.$t('最大')} ${replicasMax} ${this.$t('个')}`,
            [this.$t('过期时间')]: `${this.$t('最大')} ${daysMax} ${this.$t('天')}`,
            [this.$t('热冷数据')]: hotWarm ? this.$t('支持') : this.$t('不支持'),
            [this.$t('日志归档')]: archive ? this.$t('支持') : this.$t('不支持'),
          };
          this.description = this.activeItem.description;
        } else {
          this.illustrateLabelData = {
            [this.$t('副本数')]: '',
            [this.$t('过期时间')]: '',
            [this.$t('热冷数据')]: '',
            [this.$t('日志归档')]: '',
          };
          this.description = '';
        }
      },
    },
    mounted() {
      this.formatFileSize = formatFileSize;
    },
    methods: {
      handleSelectCluster($row) {
        if (this.throttle || this.storageClusterId === $row.storage_cluster_id) return;

        this.throttle = true;
        setTimeout(() => {
          this.throttle = false;
        }, 300);
        if (this.isChangeSelect || this.storageClusterId === '') {
          this.$emit('update:is-change-select', true);
          this.$emit('update:storage-cluster-id', $row.storage_cluster_id);
          return;
        }
        this.$emit('update:is-change-select', true);
        this.$emit('update:storage-cluster-id', $row.storage_cluster_id);
      },
      handleCreateCluster() {
        const newUrl = this.$router.resolve({
          name: 'es-cluster-manage',
          query: {
            spaceUid: useApplicationStore().spaceUid,
          },
        });
        window.open(newUrl.href, '_blank', 'noopener,noreferrer');
      },
      getPercent($row) {
        return (100 - $row.storage_usage) / 100;
      },
    },
  };
</script>
<style lang="scss" scoped>
@use '@/shared/styles/mixins/flex.scss' as *;
  @use '@/shared/styles/mixins/overflow-tips.scss' as *;
  .cluster-container {
    min-width: 900px;
    line-height: 14px;

    .overflow-tips {
      display: inline-block;
      transform: translateY(2px);

      @include overflow-tips;
    }

    .cluster-title {
      width: 100%;
      height: 32px;
      font-size: 12px;
      color: #626369;
      background: #eff1f5;
      border: 1px solid var(--bk-border-strong);
      border-bottom: none;

      .cluster-title-container {
        height: 100%;
        cursor: pointer;

        @include flex-align;

        .icon-angle-up-fill {
          margin: 0 10px;
          font-size: 16px;
        }

        .title-tips {
          margin-left: 12px;
          color: var(--bklog-brand-primary);
        }

        &.is-active {
          border-bottom: 1px solid var(--bk-border-strong);

          .icon-angle-up-fill {
            transform: rotateZ(-90deg);
          }
        }
      }
    }

    .cluster-main {
      display: flex;
      min-height: 170px;

      .cluster-table {
        width: 58%;
        min-width: 420px;
      }

      .cluster-illustrate {
        width: 42%;
        min-width: 460px;
        max-height: 254px;
        padding: 16px;
        overflow: hidden;
        font-size: 12px;
        border: 1px solid var(--bk-border-strong);
        border-left: none;

        .illustrate-title {
          font-weight: 700;
          color: var(--bk-text-body);
        }

        .illustrate-container {
          padding: 12px 0;
          border-bottom: 1px solid #eee;

          @include flex-justify(space-between);

          &.en-container div {
            display: flex;
            flex-wrap: wrap;
          }
        }

        .illustrate-label {
          color: var(--bk-text-caption);
        }

        .illustrate-value {
          color: var(--bk-text-strong);
        }

        .illustrate-list {
          height: calc(100% - 46px);
          overflow-y: auto;
          color: var(--bk-text-body);
        }
      }

      .noData-container {
        width: 100%;
        border: 1px solid var(--bk-border-strong);

        @include flex-center;

        .noData-message {
          flex-direction: column;
          padding: 20px 0;
          font-size: 12px;

          @include flex-center;

          .empty-message {
            margin-bottom: 6px;
            color: var(--bk-text-body);
          }
        }

        .icon-empty {
          font-size: 65px;
          color: #c3cdd7;
        }
      }

      .percent {
        display: flex;
        align-items: center;

        .percent-progress {
          width: 40px;
          margin-right: 4px;
        }
      }
    }
  }

  :deep(.t-radio) {
    display: flex;
    align-items: center;
    white-space: nowrap;

    & > input[type='radio'] {
      /* stylelint-disable-next-line declaration-no-important */
      display: block !important;
      min-width: 16px;
    }
  }

  :deep(.t-radio__label) {
    display: inline;
    width: 100%;
    font-size: var(--bklog-font-body, 12px);
  }
</style>
