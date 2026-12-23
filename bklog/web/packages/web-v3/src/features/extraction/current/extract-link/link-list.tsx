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
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Table as TTable, MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, computed, onMounted } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import { checkPermission, requestPermission } from '@/shared/lib/permission-actions';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import useLocale from '@/shared/composables/use-locale';
import useRouter from '@/shared/composables/use-router';





import './link-list.scss';

export default defineComponent({
  name: 'ExtractLinkList',
  setup() {
    const store = useApplicationStore();
    const router = useRouter();
    const { t } = useLocale();

    const isLoading = ref(true); // 加载状态
    const extractLinkList = ref<any[]>([]); // 链路数据
    const isAllowedManage = ref<boolean | null>(null); // 是否有管理权限
    const isButtonLoading = ref(false); // 新增按钮 loading
    const emptyType = ref('empty'); // 空状态类型
    const linkNameMap = computed(() => ({
      // 链路类型映射
      common: t('内网链路'),
      qcloud_cos: t('腾讯云链路'),
      bk_repo: t('蓝鲸制品库'),
    }));
    const pagination = ref({
      // 分页配置
      count: 0,
      current: 1,
      limit: 10,
      limitList: [10, 20, 50, 100],
    });

    const spaceUid = computed(() => store.spaceUid); // 空间UID

    // 权限校验，校验通过后拉取链路列表
    const checkManageAuth = async () => {
      try {
        const res = await checkPermission(store, {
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
          await initList();
        } else {
          isLoading.value = false;
        }
      } catch (err) {
        console.warn(err);
        isLoading.value = false;
        isAllowedManage.value = false;
      }
    };

    // 初始化链路列表
    const initList = async () => {
      try {
        isLoading.value = true;
        const res = await ServicesInstance.extractManage.getLogExtractLinks();
        // 分页处理
        const allList = res.data;
        pagination.value.count = allList.length;
        const start = (pagination.value.current - 1) * pagination.value.limit;
        const end = start + pagination.value.limit;
        extractLinkList.value = allList.slice(start, end);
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
        initList();
      }
    };

    // 处理每页数量变化
    const handleLimitChange = (limit: number) => {
      pagination.value.limit = limit;
      pagination.value.current = 1;
      initList();
    };

    // 新增链路
    const handleCreate = async () => {
      if (isAllowedManage.value) {
        router.push({
          name: 'extract-link-create',
          query: {
            spaceUid: spaceUid.value,
          },
        });
      } else {
        try {
          isButtonLoading.value = true;
          await requestPermission(store, {
            action_ids: [authorityMap.MANAGE_EXTRACT_AUTH],
            resources: [
              {
                type: 'space',
                id: spaceUid.value,
              },
            ],
          });
        } catch (err) {
          console.warn(err);
        } finally {
          isButtonLoading.value = false;
        }
      }
    };

    // 编辑链路
    const handleEditStrategy = (row: any) => {
      router.push({
        name: 'extract-link-edit',
        params: {
          linkId: row.link_id,
        },
        query: {
          spaceUid: spaceUid.value,
          editName: row.name,
        },
      });
    };

    // 删除链路
    const handleDeleteStrategy = (row: any) => {
      showConfirmation({
        title: `${t('确定要删除')}【${row.name}】？`,
        confirmLoading: true,
        confirmFn: () => confirmDeleteStrategy(row.link_id),
      });
    };

    // 确认删除策略
    const confirmDeleteStrategy = async (id: number) => {
      try {
        isLoading.value = true;
        await ServicesInstance.extractManage.deleteLogExtractLink({
          params: {
            link_id: id,
          },
        });
        TDesignMessage("success", { content: t('删除成功') });
        await initList();
      } catch (e) {
        console.warn(e);
        isLoading.value = false;
      }
    };

    // 空状态操作
    const handleOperation = (type: string) => {
      if (type === 'refresh') {
        emptyType.value = 'empty';
        pagination.value.current = 1;
        initList();
      }
    };

    // 表头渲染
    const renderHeader = (_: any, { column }: any) => <span>{column.label}</span>;

    onMounted(() => {
      checkManageAuth();
    });

    // 渲染函数
    return () => (
      <div
        class='extract-link-list-container'
        aria-busy={isLoading.value}
        data-test-id='extractLinkList_div_extractLinkListBox'
      >
        {/* 新增按钮 */}
        <div>
          <TButton
            class='extract-toolbar-button king-button'
            v-cursor={{ active: isAllowedManage.value === false }}
            data-test-id='extractLinkListBox_button_addNewLinkList'
            disabled={isAllowedManage.value === null || isLoading.value}
            loading={isButtonLoading.value}
            theme='primary'
            onClick={handleCreate}
          >
            {t('新增')}
          </TButton>
        </div>
        {/* 链路表格 */}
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
          data={extractLinkList.value}
          data-test-id='extractLinkListBox_table_LinkListTableBox'
          row-key='strategy_id'
          class={['bklog-legacy-table', 'king-table']}
          hover={true}
          pagination={tablePagination(pagination.value)}
          disableDataPage={true}
          columns={[
            { colKey: 'column-1', title: tableTitle(renderHeader, t('链路名称')), cell: tableCell({
              default: ({ row }: any) => (
                <div class='table-ceil-container'>
                  <span v-log-overflow-tips>{row.name}</span>
                </div>
              ),
            }) },
            { colKey: 'created_at', title: tableTitle(renderHeader, t('链路类型')), cell: tableCell({
              default: ({ row }: any) => <div>{linkNameMap.value[row.link_type]}</div>,
            }) },
            { colKey: 'column-3', title: tableTitle(renderHeader, t('操作')), width: '200', cell: tableCell({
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
      </div>
    );
  },
});
