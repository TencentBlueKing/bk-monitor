/*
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
 */


import { showConfirmation } from '@/shared/ui/dialog/show-confirmation';
import { tableCell, tablePagination, tableTitle, updateTablePage } from '@/shared/ui/table/table-state';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
import { renderDrawerInlineFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Table as TTable, MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, computed, onMounted } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import useLocale from '@/shared/composables/use-locale';



import ConfigSlider from './config-slider.tsx';


import './index.scss';

export default defineComponent({
  name: 'ManageExtract',
  components: {
    ConfigSlider,
    EmptyStatus,
  },
  setup() {
    const store = useApplicationStore();
    const { t } = useLocale();
    const directoryRef = ref<{ hasChanges: () => boolean } | null>(null);

    const isLoading = ref(true); // 页面加载状态
    const strategyList = ref<any[]>([]); // 策略列表
    const pagination = ref({
      // 分页配置
      count: 0,
      current: 1,
      limit: 10,
      limitList: [10, 20, 50, 100],
    });
    const allowCreate = ref(false); // 是否允许创建
    const isAllowedManage = ref<(boolean) | null>(null); // 是否有管理权限
    const isButtonLoading = ref(false); // 没有权限时点击新增按钮请求权限链接
    const showManageDialog = ref(false); // 是否显示右侧滑栏
    const isSliderLoading = ref(false); // 侧滑加载状态
    const type = ref(''); // 新增或编辑策略
    const strategyData = ref<any>({}); // 新增或编辑策略时传递的数据
    const userApi = ref(''); // 用户API
    const emptyType = ref('empty'); // 空状态类型

    const spaceUid = computed(() => store.spaceUid); // 空间UID
    const bkBizId = computed(() => store.bkBizId); // 业务ID
    const userMeta = computed(() => store.userMeta); // 用户元数据

    // 检查管理权限
    const checkManageAuth = async () => {
      try {
        const res = await store.checkAllowed({
          action_ids: [authorityMap.MANAGE_EXTRACT_AUTH],
          resources: [
            {
              type: 'space',
              id: spaceUid.value,
            },
          ],
        });
        isAllowedManage.value = res.isAllowed;
        if (res.isAllowed) {
          initStrategyList();
          allowCreate.value = false;
          userApi.value = (window as any).BK_LOGIN_URL;
        } else {
          isLoading.value = false;
        }
      } catch (err) {
        console.warn(err);
        isLoading.value = false;
        isAllowedManage.value = false;
      }
    };

    // 初始化策略列表
    const initStrategyList = async () => {
      try {
        isLoading.value = true;
        const res = await ServicesInstance.extractManage.getStrategyList({
          query: {
            bk_biz_id: bkBizId.value,
          },
        });
        // 分页处理
        const allList = res.data;
        pagination.value.count = allList.length;
        const start = (pagination.value.current - 1) * pagination.value.limit;
        const end = start + pagination.value.limit;
        strategyList.value = allList.slice(start, end);
      } catch (e) {
        console.warn(e);
        emptyType.value = '500';
      } finally {
        isLoading.value = false;
      }
    };

    // 处理分页变化
    const handlePageChange = (page: number) => {
      if (pagination.value.current !== page) {
        pagination.value.current = page;
        initStrategyList();
      }
    };

    // 处理每页数量变化
    const handleLimitChange = (limit: number) => {
      pagination.value.limit = limit;
      pagination.value.current = 1;
      initStrategyList();
    };

    // 处理创建策略
    const handleCreateStrategy = async () => {
      if (!isAllowedManage.value) {
        try {
          isButtonLoading.value = true;
          const res = await store.getApplyData({
            action_ids: [authorityMap.MANAGE_EXTRACT_AUTH],
            resources: [
              {
                type: 'space',
                id: spaceUid.value,
              },
            ],
          });
          store.updateState({ authDialogData: res.data });
        } catch (err) {
          console.warn(err);
        } finally {
          isButtonLoading.value = false;
        }
        return;
      }

      type.value = 'create';
      showManageDialog.value = true;
      strategyData.value = {
        strategy_name: '',
        user_list: [],
        visible_dir: [''],
        file_type: [''],
        operator: userMeta.value.operator,
        select_type: 'topo',
        modules: [],
      };
    };

    // 处理编辑策略
    const handleEditStrategy = (row: any) => {
      type.value = 'edit';
      showManageDialog.value = true;
      strategyData.value = row;
    };

    // 处理删除策略
    const handleDeleteStrategy = (row: any) => {
      showConfirmation({
        title: `${t('确定要删除')}【${row.strategy_name}】？`,
        closeIcon: false,
        confirmFn: () => confirmDeleteStrategy(row.strategy_id),
      });
    };

    // 确认删除策略
    const confirmDeleteStrategy = async (id: number) => {
      try {
        isLoading.value = true;
        await ServicesInstance.extractManage.deleteStrategy({
          params: {
            strategy_id: id,
          },
        });
        TDesignMessage("success", { content: t('删除成功') });
        await initStrategyList();
      } catch (e) {
        console.warn(e);
        isLoading.value = false;
      }
    };

    // 确认创建或编辑
    const handleUpdatedTable = async (newStrategyData: any) => {
      isSliderLoading.value = true;
      const data = Object.assign(newStrategyData, {
        bk_biz_id: bkBizId.value,
      });

      if (type.value === 'create') {
        try {
          await ServicesInstance.extractManage.createStrategy({
            data,
          });
          showManageDialog.value = false;
          TDesignMessage("success", { content: t('创建成功') });
          await initStrategyList();
        } catch (e) {
          console.warn(e);
        } finally {
          isSliderLoading.value = false;
        }
      } else if (type.value === 'edit') {
        try {
          await ServicesInstance.extractManage.updateStrategy({
            params: {
              strategy_id: data.strategy_id,
            },
            data,
          });
          TDesignMessage("success", { content: t('修改成功') });
          showManageDialog.value = false;
          await initStrategyList();
        } catch (e) {
          console.warn(e);
        } finally {
          isSliderLoading.value = false;
        }
      }
    };

    // 处理操作
    const handleOperation = (newType: string) => {
      if (newType === 'refresh') {
        emptyType.value = 'empty';
        pagination.value.current = 1;
        initStrategyList();
        return;
      }
    };

    // 处理关闭侧边栏
    const handleCloseSidebar = () => {
      if (directoryRef.value?.hasChanges() === false) {
        showManageDialog.value = false;
        return;
      }
      showConfirmation({
        title: t('确认离开当前页？'),
        subTitle: t('离开将会导致未保存信息丢失'),
        okText: t('离开'),
        cancelText: t('取消'),
        confirmFn: () => {
          showManageDialog.value = false;
        },
      });
    };

    // 组件挂载时初始化
    onMounted(() => {
      checkManageAuth();
    });

    // 表头渲染函数
    const renderHeader = (_: any, { column }: any) => <span>{column.label}</span>;

    // 主渲染函数
    return () => (
      <div
        class='extract-auth-manage'
        aria-busy={isLoading.value}
        data-test-id='extractAuthManage_div_extractAuthManageBox'
      >
        {/* 新增按钮区域 */}
        <div>
          <TButton
            class='extract-toolbar-button king-button'
            {...{
              directives: [
                {
                  name: 'cursor',
                  value: {
                    active: isAllowedManage.value === false,
                  },
                },
              ],
            }}
            data-test-id='extractAuthManageBox_button_addNewExtractAuthManage'
            disabled={isAllowedManage.value === null || isLoading.value}
            loading={isButtonLoading.value}
            theme='primary'
            onClick={handleCreateStrategy}
          >
            {t('新增')}
          </TButton>
        </div>

        {/* 策略列表表格 */}
        <ManagementListLoading loading={isLoading.value}>
          <TTable
          v-slots={{
            empty: () => (
              <div>
                <EmptyStatus
                  emptyType={emptyType.value}
                  onOperation={handleOperation}
                />
              </div>
            ),
          }}
          data={strategyList.value}
          row-key='strategy_id'
          class={['bklog-legacy-table', 'king-table']}
          hover={true}
          pagination={tablePagination(pagination.value)}
          disableDataPage={true}
          columns={[
            { colKey: 'column-1', title: tableTitle(renderHeader, t('名称')), minWidth: '100', cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <span v-log-overflow-tips>{row.strategy_name}</span>
                </div>
              ),
            }) },
            { colKey: 'column-2', title: tableTitle(renderHeader, t('授权目标')), minWidth: '100', cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <span v-log-overflow-tips>{row.modules.map((item: any) => item.bk_inst_name).join('; ')}</span>
                </div>
              ),
            }) },
            { colKey: 'column-3', title: tableTitle(renderHeader, t('文件目录')), minWidth: '100', cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <span v-log-overflow-tips>{row.visible_dir.join('; ')}</span>
                </div>
              ),
            }) },
            { colKey: 'column-4', title: tableTitle(renderHeader, t('文件后缀')), minWidth: '100', cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <span v-log-overflow-tips>{row.file_type.join('; ')}</span>
                </div>
              ),
            }) },
            { colKey: 'column-5', title: tableTitle(renderHeader, t('执行人')), minWidth: '100', cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <bk-user-display-name user-id={row.operator || '--'}></bk-user-display-name>
                </div>
              ),
            }) },
            { colKey: 'created_at', title: tableTitle(renderHeader, t('创建时间')), width: '190' },
            { colKey: 'created_by', title: tableTitle(renderHeader, t('创建人')), minWidth: '80', cell: tableCell({
              default: (props: any) => <bk-user-display-name user-id={props.row.created_by}></bk-user-display-name>,
            }) },
            { colKey: 'column-8', title: tableTitle(renderHeader, t('操作')), minWidth: '80', cell: tableCell({
              default: ({ row }: any) => (
                <div class='task-operation-container'>
                  <span
                    class='task-operation'
                    onClick={() => handleEditStrategy(row)}
                  >
                    {t('编辑')}
                  </span>
                  <span
                    class='task-operation'
                    onClick={() => handleDeleteStrategy(row)}
                  >
                    {t('删除')}
                  </span>
                </div>
              ),
            }) },
          ]}
          onPageChange={next => updateTablePage(pagination.value, next, handlePageChange, handleLimitChange)}
        />
        </ManagementListLoading>

        {/* 侧边栏弹窗 - 用于新增/编辑策略 */}
        <t-drawer
          v-slots={{
            body: () => (showManageDialog.value) ? (
              <>
                {/* 侧边栏内容组件 */}
                <ConfigSlider
                  ref={directoryRef}
                  v-loading={{ loading: isSliderLoading.value, indicator: renderDrawerInlineFormSkeleton }}
                  allowCreate={allowCreate.value}
                  strategyData={strategyData.value}
                  userApi={userApi.value}
                  onHandleCancelSlider={handleCloseSidebar}
                  onHandleUpdatedTable={handleUpdatedTable}
                />
              </>
            ) : null,
          }}
          size={typeof (520) === 'number' ? (520) + 'px' : (520)}
          drawerClassName={'bklog-compat-drawer'}
          closeOnOverlayClick={true}
          showOverlay={true}
          closeOnEscKeydown={true}
          footer={false}
          attach={'body'}
          visible={showManageDialog.value}
          header={type.value === 'create' ? t('新增') : t('编辑')}
          onClose={() => { (handleCloseSidebar)(); }}
        ></t-drawer>
      </div>
    );
  },
});
