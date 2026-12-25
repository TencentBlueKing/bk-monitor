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
    class="link-configuration-container"
    data-test-id="linkConfiguration_div_linkConfigBox"
  >
    <div class="header">
      <t-button
        data-test-id="linkConfigBox_button_addNewLinkConfig"
        theme="primary"
        @click="createConfig"
        >{{ $t('新建') }}</t-button
      >
    </div>
    <management-list-loading
      class="link-configuration-table-loading"
      data-testid="data-link-table-loading"
      :loading="tableLoading"
    >
      <t-table
        :data="tableData"
        data-test-id="linkConfigBox_table_linkConfigTable"
        :class="['bklog-legacy-table']"
        :row-key="'id'"
        :hover="true"
        :columns="[
          { colKey: 'link_group_name', title: tableTitle($renderHeader, $t('链路名称')), minWidth: '20' },
          { colKey: 'bk_biz_id', title: tableTitle($renderHeader, $t('允许的空间')), minWidth: '20' },
          { colKey: 'column-3', title: tableTitle($renderHeader, $t('链路信息')), minWidth: '60' },
          { colKey: 'column-4', title: tableTitle($renderHeader, $t('备注')), minWidth: '20' },
          { colKey: 'column-5', title: tableTitle($renderHeader, $t('是否启用')), minWidth: '10' },
          { colKey: 'column-6', title: tableTitle($renderHeader, $t('操作')), minWidth: '10' },
        ]"
      >
        <template #bk_biz_id="{ row }">
          <div>{{ filterProjectName(row) || '--' }}</div>
        </template>
        <template #column-3="{ row }">
          <div>{{ filterLinkInformation(row) || '' }}</div>
        </template>
        <template #column-4="{ row }">
          <div style="padding: 10px 0">
            {{ row.description || '--' }}
          </div>
        </template>
        <template #column-5="{ row }">
          <div>{{ row.is_active ? $t('是') : $t('否') }}</div>
        </template>
        <template #column-6="props">
          <t-button :variant="(true) ? 'text' : ('base')"
            theme="primary"

            @click="editConfig(props.row)"
          >
            {{ $t('编辑') }}
          </t-button>
          <!--<bk-button theme="primary" text @click="deleteConfig(props.row)">{{ $t('删除') }}</bk-button>-->
        </template>
        <template #empty>
          <div>
            <empty-status
              :empty-type="emptyType"
              :permission-failure="permissionFailure"
              @operation="handleOperation"
            />
          </div>
        </template>
      </t-table>
    </management-list-loading>
    <config-dialog
      :data-source="dialogSetting.dataSource"
      :project-list="projectList"
      :select-data="selectData"
      :type="dialogSetting.type"
      v-model:visible="dialogSetting.visible"
      @show-update-list="getLinkData"
    />
  </div>
</template>

<script>
import { tableTitle } from '@/shared/ui/table/table-state';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { parsePermissionFailure } from '@/platform/http/permission';
import { ServicesInstance } from '@/platform/services';

  import EmptyStatus from '@/shared/ui/empty-status/index';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

  import ConfigDialog from './config-dialog';

  export default {
    name: 'LinkConfiguration',
    components: {
      ManagementListLoading,
      ConfigDialog,
      EmptyStatus,
    },
    data() {
      return {
        tableData: [],
        tableLoading: false,
        dialogSetting: {
          visible: false,
          type: 'create', // create edit
          dataSource: {},
        },
        selectData: {
          kafka: [],
          transfer: [],
          es: [],
        },
        emptyType: 'empty',
        permissionFailure: undefined,
      };
    },
    computed: {
      projectList() {
        return [{ bk_biz_id: '0', space_full_code_name: this.$t('全部空间') }, ...useApplicationStore().mySpaceList];
      },
    },
    created() {
      this.init();
    },
    methods: {
    tableTitle,
      async init() {
        try {
          this.tableLoading = true;
          this.permissionFailure = undefined;
          const options = { permissionMode: 'local' };
          const [listRes, kafkaRes, transferRes, esRes] = await Promise.all([
            ServicesInstance.linkConfiguration.getLinkList({}, options),
            ServicesInstance.linkConfiguration.getClusterList({ query: { cluster_type: 'kafka' } }, options),
            ServicesInstance.linkConfiguration.getClusterList({ query: { cluster_type: 'transfer' } }, options),
            ServicesInstance.linkConfiguration.getClusterList({ query: { cluster_type: 'es' } }, options),
          ]);

          listRes.data.forEach(item => {
            item.bk_biz_id += '';
          });
          this.tableData = listRes.data;
          Object.assign(this.selectData, {
            kafka: kafkaRes.data,
            transfer: transferRes.data,
            es: esRes.data,
          });
        } catch (e) {
          this.permissionFailure = parsePermissionFailure(e);
          if (!this.permissionFailure) console.warn(e);
          this.emptyType = '500';
        } finally {
          this.tableLoading = false;
        }
      },
      async getLinkData() {
        try {
          this.tableLoading = true;
          this.permissionFailure = undefined;
          const res = await ServicesInstance.linkConfiguration.getLinkList({}, { permissionMode: 'local' });
          res.data.forEach(item => {
            item.bk_biz_id += '';
          });
          this.tableData = res.data;
        } catch (e) {
          this.tableData.splice(0);
          this.permissionFailure = parsePermissionFailure(e);
          if (!this.permissionFailure) console.warn(e);
        } finally {
          this.tableLoading = false;
        }
      },
      filterProjectName(row) {
        return this.projectList.find(item => item.bk_biz_id === row.bk_biz_id)?.space_name;
      },
      filterLinkInformation(row) {
        const kafkaName = this.selectData.kafka.find(item => {
          return item.cluster_id === row.kafka_cluster_id;
        })?.cluster_name;
        if (!kafkaName) {
          return '';
        }
        const transferName = this.selectData.transfer.find(item => {
          return item.cluster_id === row.transfer_cluster_id;
        })?.cluster_name;
        if (!transferName) {
          return '';
        }
        const esNameList = row.es_cluster_ids.map(
          id =>
            this.selectData.es.find(item => {
              return item.cluster_id === id;
            })?.cluster_name,
        );
        if (!esNameList.length || esNameList.includes(undefined)) {
          return '';
        }
        const esName = esNameList.join(', ');

        return `Kafka（${kafkaName}）—> Transfer（${transferName}）—> ES（${esName}）`;
      },
      createConfig() {
        this.dialogSetting = {
          visible: true,
          type: 'create',
          dataSource: {
            link_group_name: '',
            bk_biz_id: '0',
            kafka_cluster_id: '',
            transfer_cluster_id: '',
            es_cluster_ids: [],
            is_active: true,
            description: '',
          },
        };
      },
      editConfig(item) {
        this.dialogSetting = {
          visible: true,
          type: 'edit',
          dataSource: item,
        };
      },
      handleOperation(type) {
        if (type === 'refresh') {
          this.emptyType = 'empty';
          this.init();
          return;
        }
      },
      // async deleteConfig (item) {
      //     try {
      //         this.tableLoading = true
      //         await this.$http.request('linkConfiguration/deleteLink', {
      //             params: {
      //                 data_link_id: item.data_link_id
      //             }
      //         })
      //         this.messageSuccess(this.$t('删除成功'))
      //         this.getLinkData()
      //     } catch (e) {
      //         console.warn(e)
      //         this.tableLoading = false
      //     }
      // }
    },
  };
</script>

<style lang="scss" scoped>
  .link-configuration-container {
    padding: 20px 24px;

    .header {
      margin-bottom: 20px;
    }
  }
</style>
