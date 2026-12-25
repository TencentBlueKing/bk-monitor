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
  <t-dialog
    :close-on-overlay-click="false"
    :close-on-esc-keydown="true"
    :close-btn="false"
    :width="880"
    :footer="true"
    :attach="'body'"
    :visible="showSelectDialog"
    @close="() => { (handleValueChange)(false); }"
    :confirm-loading="isDialogConfirming(handleConfirm)"
    @confirm="() => runDialogConfirmation(handleConfirm)"
  >
    <div
      v-loading="{ loading: isLoading, indicator: renderListRefreshSkeleton }"
      class="ip-select-container"
    >
      <div class="select-title">
        <div class="server-info">{{ $t('共 {n} 台', { n: selectedIpNodes.length }) }}：</div>
        <div class="server-options">
          <t-button @click="copyIp">{{ $t('复制IP') }}</t-button>
          <t-button
            theme="danger"
            @click="clearIp"
            >{{ $t('清空IP') }}</t-button
          >
        </div>
      </div>
      <div class="select-content">
        <div class="tree-container">
          <input
            v-model="searchWord"
            class="bk-form-input tree-filter-input"
            :placeholder="$t('搜索') + '...'"
            type="text"
            @keyup.enter="search"
          />
          <div
            v-loading="{ loading: topologyLoading, indicator: renderFieldListSkeleton }"
            :class="{ 'is-topology-loading': topologyLoading }"
          >
            <bk-big-tree
              ref="treeRef"
              :data="topoTemplate"
              :default-expanded-nodes="[topoTemplate[0] && topoTemplate[0].id]"
              display-matched-node-descendants
              show-checkbox
              @check-change="handleNodeCheck"
            >
            </bk-big-tree>
          </div>
        </div>
        <div class="selected-ip-list">
          <TTable
            class="king-table scroll-table bklog-legacy-table"
            :data="selectedIpNodes"
            :columns="[
              { colKey: 'ip', title: 'IP' },
              { colKey: 'bk_cloud_name', title: renderTableHeader($t('管控区域')) },
              { colKey: 'operation', title: renderTableHeader($t('操作')), align: 'center' },
            ]"
            :height="400"
            row-key="ip"
            hover
          >
            <template #operation="{ row, rowIndex }">
              <t-button variant="text" @click="handleRemoveIp(row, rowIndex)">{{ $t('移除') }}</t-button>
            </template>
            <template #empty>
              <div class="bklog-table-empty-region">
                <empty-status empty-type="empty" />
              </div>
            </template>
          </TTable>
        </div>
      </div>
    </div>
  </t-dialog>
</template>

<script>
import { runDialogConfirmation, isDialogConfirming } from '@/shared/ui/dialog/run-dialog-confirmation';

import { Table as TTable } from 'tdesign-vue-next';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import { copyMessage } from '@/shared/lib/util';
  import EmptyStatus from '@/shared/ui/empty-status/index';
  import { renderFieldListSkeleton, renderListRefreshSkeleton } from '@/shared/ui/loading/list-skeleton';

  export default {
  emits: ["update:show-select-dialog","update:showSelectDialog","confirm"],

    components: {
      EmptyStatus,
      TTable,
    },
    props: {
      showSelectDialog: {
        type: Boolean,
        default: false,
      },
    },
    data() {
      return {
        isLoading: false,
        topologyLoading: true,
        searchWord: '',
        topoTemplate: [],
        selectedIpNodes: [],
        topoCache: [], // 缓存已选择的树节点
      };
    },
    computed: {
      selectedIpList() {
        return this.selectedIpNodes.map(item => ({
          ip: item.ip,
          bk_cloud_id: item.bk_cloud_id,
        }));
      },
    },
    created() {
      this.initTopoTemplate();
    },
    methods: {
    runDialogConfirmation,
    isDialogConfirming,
      renderFieldListSkeleton,
      renderListRefreshSkeleton,
      renderTableHeader(label) {
        return h => this.$renderHeader(h, { column: { label } });
      },
      async initTopoTemplate() {
        try {
          this.topologyLoading = true;
          const res = await ServicesInstance.extract.getTopoIpList({
            query: {
              bk_biz_id: useApplicationStore().bkBizId,
            },
          });
          this.topoTemplate = res.data;
        } catch (e) {
          console.warn(e);
        } finally {
          this.topologyLoading = false;
        }
      },
      handleNodeCheck(checkedId, checkedNode) {
        this.handleTree(checkedNode.tree);
      },
      handleTree(tree) {
        const { nodes, checkedNodes } = tree;
        const ipSet = new Set();
        const ipObj = {};
        // 从 topo 中已勾选的节点找到带 ip 的节点，去重
        checkedNodes.forEach(node => {
          const ip = node.data?.ip;
          if (ip && !ipSet.has(ip)) {
            ipSet.add(ip);
            ipObj[ip] = {
              ip,
              bk_cloud_id: node.data.bk_cloud_id,
            };
          }
        });
        // 并将所有带此 ip 的节点勾选上
        const ipList = [...ipSet];
        nodes.forEach(node => {
          if (ipList.includes(node.data?.ip)) {
            node.checked = true;
          }
        });
        this.isLoading = true;
        ServicesInstance.collect.getHostByIp({
            params: {
              bk_biz_id: useApplicationStore().bkBizId,
            },
            data: {
              bk_biz_id: useApplicationStore().bkBizId,
              ip_list: Object.values(ipObj),
            },
          })
          .then(res => {
            this.selectedIpNodes = res.data;
          })
          .catch(err => {
            console.warn(err);
          })
          .finally(() => {
            this.isLoading = false;
          });
      },
      handleRemoveIp(row, rowIndex) {
        this.selectedIpNodes.splice(rowIndex, 1);
        this.$refs.treeRef.nodes.forEach(node => {
          if (node.data?.ip === row.ip) {
            node.checked = false;
          }
        });
      },
      handleValueChange(val) {
        if (val === true && this.topoCache.length) {
          // 恢复数据到确定选择的数据
          this.$refs.treeRef.setChecked(this.topoCache);
          this.handleTree(this.$refs.treeRef);
        }
        this.$emit('update:show-select-dialog', val);
      },
      copyIp() {
        copyMessage(JSON.stringify(this.selectedIpList));
      },
      clearIp() {
        this.selectedIpNodes.splice(0);
        this.$refs.treeRef.nodes.forEach(node => {
          node.checked = false;
        });
      },
      async handleConfirm() {
        if (!this.selectedIpList.length) {
          return;
        }

        try {
          this.isLoading = true;
          // 选择服务器后，获取可预览的路径
          const res = await ServicesInstance.extract.getAvailableExplorerPath({
            data: {
              bk_biz_id: useApplicationStore().bkBizId,
              ip_list: this.selectedIpList,
            },
          });
          const availablePaths = res.data.map(item => item.file_path);
          this.$emit('confirm', this.selectedIpList, availablePaths);
          this.$emit('update:show-select-dialog', false);

          this.topoCache = structuredClone(this.$refs.treeRef.checked);
        } catch (e) {
          console.warn(e);
        } finally {
          this.isLoading = false;
        }
      },
      search() {
        this.$refs.treeRef.filter(this.searchWord);
      },
    },
  };
</script>

<style lang="scss" scoped>
  .ip-select-container {
    .select-title {
      display: flex;
      align-items: center;
      justify-content: space-between;
      height: 60px;
      margin-bottom: 4px;
      font-size: 14px;

      .server-options .t-button {
        margin-left: 10px;
      }
    }

    .select-content {
      display: flex;
      height: 400px;

      .tree-container {
        width: 340px;
        padding: 12px;
        overflow: auto;
        border: 1px solid #dfe0e5;
        border-right: none;
      }

      .is-topology-loading {
        min-height: var(--bklog-table-skeleton-min-height);
      }

      .selected-ip-list {
        width: 492px;

        :deep(.king-table) {
          border-radius: 0;
        }
      }
    }
  }

  .scroll-table {
    overflow-y: auto;
  }
</style>
