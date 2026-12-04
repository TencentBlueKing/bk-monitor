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
    class="extract-auth-manage"
    data-test-id="extractAuthManage_div_extractAuthManageBox"
  >
    <div>
      <t-button
        v-cursor="{ active: isAllowedManage === false }"
        style="width: 120px; margin: 20px 0"
        class="king-button"
        :disabled="isAllowedManage === null || isLoading"
        :loading="isButtonLoading"
        data-test-id="extractAuthManageBox_button_addNewExtractAuthManage"
        theme="primary"
        @click="handleCreateStrategy"
      >
        {{ $t('新增') }}
      </t-button>
    </div>
    <management-list-loading :loading="isLoading">
      <bk-table
        class="king-table"
        :data="strategyList"
        row-key="strategy_id"
      >
        <bk-table-column
          native-cell-slot
          :label="$t('名称')"
          :render-header="$renderHeader"
          min-width="100"
        >
          <template #default="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.strategy_name }}</span>
            </div>
          </template>
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('授权目标')"
          :render-header="$renderHeader"
          min-width="100"
        >
          <template #default="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.modules.map(item => item.bk_inst_name).join('; ') }}</span>
            </div>
          </template>
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('文件目录')"
          :render-header="$renderHeader"
          min-width="100"
        >
          <template #default="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.visible_dir.join('; ') }}</span>
            </div>
          </template>
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('文件后缀')"
          :render-header="$renderHeader"
          min-width="100"
        >
          <template #default="{ row }">
            <div class="table-ceil-container">
              <span v-log-overflow-tips>{{ row.file_type.join('; ') }}</span>
            </div>
          </template>
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('执行人')"
          :render-header="$renderHeader"
          min-width="100"
        >
          <template #default="{ row }">
            <div class="table-ceil-container">
              <!-- <span v-log-overflow-tips>{{ row.operator || '--' }}</span> -->
              <bk-user-display-name :user-id="row.operator"></bk-user-display-name>
            </div>
          </template>
        </bk-table-column>
        <bk-table-column
          :label="$t('创建时间')"
          :render-header="$renderHeader"
          min-width="100"
          prop="created_at"
        >
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('创建人')"
          :render-header="$renderHeader"
          min-width="80"
          prop="created_by"
        >
          <template #default="{ row }">
            <bk-user-display-name :user-id="row.created_by"></bk-user-display-name>
          </template>
        </bk-table-column>
        <bk-table-column
          native-cell-slot
          :label="$t('操作')"
          :render-header="$renderHeader"
          min-width="80"
        >
          <template #default="{ row }">
            <div class="task-operation-container">
              <span
                class="task-operation"
                @click="handleEditStrategy(row)"
                >{{ $t('编辑') }}</span
              >
              <span
                class="task-operation"
                @click="handleDeleteStrategy(row)"
                >{{ $t('删除') }}</span
              >
            </div>
          </template>
        </bk-table-column>
        <template #empty>
          <div v-if="!isLoading" class="bklog-table-empty-region">
            <empty-status
              :empty-type="emptyType"
              @operation="handleOperation"
            />
          </div>
        </template>
      </bk-table>
    </management-list-loading>

    <bk-sideslider
      :before-close="handleCloseSidebar"
      :is-show.sync="showManageDialog"
      :quick-close="true"
      :title="type === 'create' ? $t('新增') : $t('编辑')"
      :width="520"
      transfer
    >
      <template #content>
        <directory-manage
          ref="directoryRef"
          v-loading="{ loading: isSliderLoading, indicator: renderDrawerInlineFormSkeleton }"
          :allow-create="allowCreate"
          :strategy-data="strategyData"
          :user-api="userApi"
          @confirm="confirmCreateOrEdit"
        />
      </template>
    </bk-sideslider>
  </div>
</template>

<script>
import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { mapState as mapPiniaState } from 'pinia';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

  import EmptyStatus from '@/shared/ui/empty-status/index';
  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

  import useUtils from '@/shared/composables/use-utils';

  import * as authorityMap from '../../../../shared/lib/authority-map';
  import DirectoryManage from './directory-manage';

  export default {
    name: 'ManageExtract',
    components: {
      DirectoryManage,
      EmptyStatus,
      ManagementListLoading,
    },
    data() {
      return {
        isLoading: true,
        strategyList: [],
        allowCreate: false,
        isAllowedManage: null, // 是否有管理权限
        isButtonLoading: false, // 没有权限时点击新增按钮请求权限链接
        users: [],
        showManageDialog: false,
        isSliderLoading: false,
        type: '', // 新增或编辑策略
        strategyData: {}, // 新增或编辑策略时传递的数据
        userApi: '',
        emptyType: 'empty',
      };
    },
    computed: {
      ...mapPiniaState(useApplicationStore, {"spaceUid": "spaceUid"}),
    },
    created() {
      this.checkManageAuth();
    },
    methods: {
      renderDrawerInlineFormSkeleton,
      async checkManageAuth() {
        try {
          const res = await useApplicationStore().checkAllowed({
            action_ids: [authorityMap.MANAGE_EXTRACT_AUTH],
            resources: [
              {
                type: 'space',
                id: this.spaceUid,
              },
            ],
          });
          this.isAllowedManage = res.isAllowed;
          if (res.isAllowed) {
            this.initStrategyList();
            this.allowCreate = false;
            this.userApi = window.BK_LOGIN_URL;
          } else {
            this.isLoading = false;
          }
        } catch (err) {
          console.warn(err);
          this.isLoading = false;
          this.isAllowedManage = false;
        }
      },
      async initStrategyList() {
        try {
          this.isLoading = true;
          const res = await ServicesInstance.extractManage.getStrategyList({
            query: { bk_biz_id: useApplicationStore().bkBizId },
          });
          const { formatResponseListTimeZoneString } = useUtils();
          this.strategyList = formatResponseListTimeZoneString(res.data || []);
          this.emptyType = 'empty';
        } catch (e) {
          console.warn(e);
          this.emptyType = '500';
        } finally {
          this.isLoading = false;
        }
      },
      async handleCreateStrategy() {
        if (!this.isAllowedManage) {
          try {
            this.isButtonLoading = true;
            const res = await useApplicationStore().getApplyData({
              action_ids: [authorityMap.MANAGE_EXTRACT_AUTH],
              resources: [
                {
                  type: 'space',
                  id: this.spaceUid,
                },
              ],
            });
            useApplicationStore().updateState({ authDialogData: res.data });
          } catch (err) {
            console.warn(err);
          } finally {
            this.isButtonLoading = false;
          }
          return;
        }

        this.type = 'create';
        this.showManageDialog = true;
        this.strategyData = {
          strategy_name: '',
          user_list: [],
          visible_dir: [''],
          file_type: [''],
          operator: useApplicationStore().userMeta.operator,
          select_type: 'topo',
          modules: [],
        };
      },
      handleEditStrategy(row) {
        this.type = 'edit';
        this.showManageDialog = true;
        this.strategyData = row;
      },
      handleDeleteStrategy(row) {
        this.$bkInfo({
          title: `${this.$t('确定要删除')}【${row.strategy_name}】？`,
          closeIcon: false,
          confirmFn: this.syncConfirmFn.bind(this, row.strategy_id),
        });
      },
      // 这里使用同步是为了点击确认后立即关闭info
      syncConfirmFn(id) {
        this.confirmDeleteStrategy(id);
      },
      async confirmDeleteStrategy(id) {
        try {
          this.isLoading = true;
          await ServicesInstance.extractManage.deleteStrategy({
            params: {
              strategy_id: id,
            },
          });
          this.messageSuccess(this.$t('删除成功'));
          await this.initStrategyList();
        } catch (e) {
          console.warn(e);
          this.isLoading = false;
        }
      },
      async confirmCreateOrEdit(strategyData) {
        if (strategyData === null) {
          this.showManageDialog = false;
          return;
        }

        this.isSliderLoading = true;
        const data = Object.assign(strategyData, {
          bk_biz_id: useApplicationStore().bkBizId,
        });

        if (this.type === 'create') {
          try {
            await ServicesInstance.extractManage.createStrategy({
              data,
            });
            this.showManageDialog = false;
            this.messageSuccess(this.$t('创建成功'));
            await this.initStrategyList();
          } catch (e) {
            console.warn(e);
          } finally {
            this.isSliderLoading = false;
          }
        } else if (this.type === 'edit') {
          try {
            await ServicesInstance.extractManage.updateStrategy({
              params: {
                strategy_id: data.strategy_id,
              },
              data,
            });
            this.messageSuccess(this.$t('修改成功'));
            this.showManageDialog = false;
            await this.initStrategyList();
          } catch (e) {
            console.warn(e);
          } finally {
            this.isSliderLoading = false;
          }
        }
      },
      handleOperation(type) {
        if (type === 'refresh') {
          this.emptyType = 'empty';
          this.initStrategyList();
          return;
        }
      },
      async handleCloseSidebar() {
        return await this.$refs.directoryRef.handleCloseSidebar();
      },
    },
  };
</script>

<style lang="scss" scoped>
  .extract-auth-manage {
    padding: 0 24px 20px;

    /*表格内容样式*/
    :deep(.king-table) {
      .task-operation-container {
        display: flex;
        align-items: center;

        .task-operation {
          margin-right: 12px;
          color: var(--bklog-brand-primary);
          cursor: pointer;
        }
      }
    }
  }
</style>
