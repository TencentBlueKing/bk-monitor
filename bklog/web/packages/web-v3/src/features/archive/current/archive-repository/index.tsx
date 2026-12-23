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
import { tableCell, tableFilterOptions, tableFilterValues, tablePagination, tableTitle, updateTablePage } from '@/shared/ui/table/table-state';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';


import { Table as TTable, MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref, reactive, computed, onMounted } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import { requestPermission } from '@/shared/lib/permission-actions';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import useLocale from '@/shared/composables/use-locale';



import RepositorySlider from './repository-slider.tsx';


import './index.scss';

export default defineComponent({
  name: 'ArchiveRepository',
  components: {
    RepositorySlider,
    EmptyStatus,
  },
  setup() {
    const store = useApplicationStore();
    const { t } = useLocale();

    const isTableLoading = ref(false); // 表格加载状态
    const isPermissionLoading = ref(false);
    const listFailed = ref(false);
    let listRequest = 0;
    const showSlider = ref(false); // 侧滑弹窗显示状态
    const editClusterId = ref<null | number>(null); // 当前编辑的集群ID
    const tableDataOrigin = ref<any[]>([]); // 原始表格数据
    const tableDataSearched = ref<any[]>([]); // 搜索/过滤后的表格数据
    const tableDataPaged = ref<any[]>([]); // 当前分页展示的数据
    const emptyType = ref('empty'); // 空状态类型
    const params = reactive({ keyword: '' }); // 搜索参数
    const filterConditions = ref({ type: '', cluster_source_type: '' }); // 过滤条件
    const isFilterSearch = computed(() => !!(filterConditions.value.type || filterConditions.value.cluster_source_type));
    const pagination = reactive({
      // 分页参数
      current: 1,
      count: 0,
      limit: 10,
      limitList: [10, 20, 50, 100],
    });

    // 仓库类型映射
    const repoTypeMap = computed(() => ({
      hdfs: 'HDFS',
      fs: t('共享目录'),
      cos: 'COS',
    }));

    const bkBizId = computed(() => store.bkBizId); // 业务ID
    const authorityMapComputed = computed(() => authorityMap); // 权限映射计算属性
    const globalsData = computed(() => useGlobalsStore().globalsData); // 全局数据

    // 仓库类型过滤项
    const repositoryFilters = computed(() =>
      Object.keys(repoTypeMap.value).map(item => ({ text: repoTypeMap.value[item], value: item })),
    );

    // 来源过滤项
    const sourceFilters = computed(() => {
      const esSourceType = globalsData.value?.es_source_type || [];
      return esSourceType.map((data: any) => ({ text: data.name, value: data.id }));
    });

    // 加载表格数据
    const getTableData = async (resetPage = true) => {
      const request = ++listRequest;
      isTableLoading.value = true;
      try {
        const { data } = await ServicesInstance.archive.getRepositoryList({
          query: { bk_biz_id: bkBizId.value },
        });
        if (request !== listRequest) return;
        tableDataOrigin.value = Array.isArray(data) ? data : [];
        applyTableFilters(resetPage);
        listFailed.value = false;
      } catch {
        if (request === listRequest) listFailed.value = true;
      } finally {
        if (request === listRequest) isTableLoading.value = false;
      }
    };

    // 计算当前分页数据
    const computePageData = () => {
      emptyType.value = params.keyword || isFilterSearch.value ? 'search-empty' : 'empty';
      const { current, limit } = pagination;
      const start = (current - 1) * limit;
      const end = current * limit;
      tableDataPaged.value = tableDataSearched.value.slice(start, end);
    };

    // 搜索、类型和来源始终共同过滤原始数据
    const applyTableFilters = (resetPage = true) => {
      const { keyword } = params;
      const { type, cluster_source_type: clusterType } = filterConditions.value;
      tableDataSearched.value = tableDataOrigin.value.filter(
        repo =>
          (!keyword || (repo.repository_name || '').includes(keyword)) &&
          (!type || repo.type === type) &&
          (!clusterType || repo.cluster_source_type === clusterType),
      );
      pagination.count = tableDataSearched.value.length;
      const lastPage = Math.max(1, Math.ceil(pagination.count / pagination.limit));
      pagination.current = resetPage ? 1 : Math.min(pagination.current, lastPage);
      computePageData();
    };

    // 搜索处理
    const handleSearch = () => {
      applyTableFilters();
    };

    const handleSearchChange = (value: string) => {
      params.keyword = value;
      if (!value) {
        handleSearch();
      }
    };

    // 过滤条件变更处理
    const handleFilterChange = (data: Record<string, string[]>) => {
      const nextFilters = { ...filterConditions.value };
      for (const key of ['type', 'cluster_source_type'] as const) {
        if (key in data) {
          nextFilters[key] = data[key]?.[0] ?? '';
        }
      }
      filterConditions.value = nextFilters;
      applyTableFilters();
    };

    // 新建仓库按钮点击
    const handleCreate = () => {
      editClusterId.value = null;
      showSlider.value = true;
    };

    // 关闭侧滑弹窗
    const handleCancelSlider = () => {
      showSlider.value = false;
    };

    // 分页页码变更
    const handlePageChange = (page: number) => {
      if (pagination.current !== page) {
        pagination.current = page;
        computePageData();
      }
    };

    // 分页条数变更
    const handleLimitChange = (limit: number) => {
      if (pagination.limit !== limit) {
        pagination.current = 1;
        pagination.limit = limit;
        computePageData();
      }
    };

    // 表格操作按钮处理（如删除）
    const operateHandler = (row: any, operateType: string) => {
      if (!row.permission?.[authorityMapComputed.value.MANAGE_ES_SOURCE_AUTH]) {
        return getOptionApplyData({
          action_ids: [authorityMapComputed.value.MANAGE_ES_SOURCE_AUTH],
          resources: [{ type: 'es_source', id: row.cluster_id }],
        });
      }
      if (operateType === 'delete') {
        showConfirmation({
          type: 'warning',
          subTitle: t('当前仓库名称为{n}，确认要删除？', { n: row.repository_name }),
          confirmFn: () => requestDeleteRepo(row),
        });
      }
    };

    // 删除仓库请求
    const requestDeleteRepo = (row: any) => {
      ServicesInstance.archive.deleteRepository({
          data: {
            cluster_id: row.cluster_id,
            snapshot_repository_name: row.repository_name,
          },
        })
        .then((res: any) => {
          if (res.result) {
            TDesignMessage("success", { content: t('删除成功') });
            tableDataOrigin.value = tableDataOrigin.value.filter(
              item => !(item.cluster_id === row.cluster_id && item.repository_name === row.repository_name),
            );
            applyTableFilters(false);
          }
        });
    };

    // 权限申请弹窗
    const getOptionApplyData = async (paramData: any) => {
      try {
        isPermissionLoading.value = true;
        await requestPermission(store, paramData);
      } catch (err) {
        console.warn(err);
      } finally {
        isPermissionLoading.value = false;
      }
    };

    // 仓库信息更新后回调
    const handleUpdatedTable = () => {
      showSlider.value = false;
      pagination.current = 1;
      getTableData();
    };

    // 清空筛选条件
    const handleOperation = (type: string) => {
      if (type === 'clear-filter') {
        params.keyword = '';
        filterConditions.value = { type: '', cluster_source_type: '' };
        handleSearch();
        return;
      }
      if (type === 'refresh') {
        void getTableData(false);
        return;
      }
    };

    onMounted(() => {
      // 组件挂载时获取表格数据
      getTableData();
    });

    // 表头渲染函数
    const renderHeader = (_: any, { column }: any) => <span>{column.label}</span>;

    return () => (
      <section
        class='log-archive-repository'
        data-test-id='archive_section_storehouseContainer'
      >
        {/* 顶部操作栏 */}
        <section class='top-operation'>
          <TButton
            class='fl'
            data-test-id='storehouseContainer_button_addNewStoreHouse'
            theme='primary'
            onClick={handleCreate}
          >
            {t('新建')}
          </TButton>
          <div class='repository-search fr'>
            <t-input
              data-test-id='storehouseContainer_input_searchTableItem'
              placeholder={t('搜索 仓库名称')}
              v-slots={{ suffix: () => <i class='bk-icon icon-search' onClick={() => handleSearch()} /> }}
              value={params.keyword}
              clearable
              onChange={handleSearchChange}
              onEnter={handleSearch}
            />
          </div>
        </section>

        {/* 表格区域 */}
        <section
          class='log-repository-table'
          data-test-id='storehouseContainer_section_tableList'
        >
          <ManagementListLoading loading={isTableLoading.value || isPermissionLoading.value}>
            <TTable
            filterRow={() => null}
            filterValue={filterConditions.value}
            v-slots={{
              empty: () => (
                <div class='bklog-table-empty-region'>
                  {!isTableLoading.value && !isPermissionLoading.value && (
                    <EmptyStatus
                      emptyType={listFailed.value ? '500' : emptyType.value}
                      onOperation={handleOperation}
                    />
                  )}
                </div>
              ),
            }}
            data={listFailed.value ? [] : tableDataPaged.value}
            class={['bklog-legacy-table', 'repository-table']}
            rowKey={'repository_name'}
            hover={true}
            pagination={tablePagination(pagination, pagination.limitList)}
            disableDataPage={true}
            columns={[
              { colKey: 'column-1', title: tableTitle(renderHeader, t('集群ID')), width: '120', cell: tableCell({ default: (props: any) => props.row.cluster_id }) },
              { colKey: 'column-2', title: tableTitle(renderHeader, t('仓库名称')), cell: tableCell({ default: (props: any) => props.row.repository_name }) },
              { colKey: 'column-3', title: tableTitle(renderHeader, t('ES集群')), cell: tableCell({ default: (props: any) => props.row.display_name }) },
              { colKey: 'type', title: tableTitle(renderHeader, t('类型')), className: 'filter-column', filter: tableFilterOptions([{ text: t('全部'), value: '' }, ...repositoryFilters.value], false), cell: tableCell({ default: (props: any) => repoTypeMap.value[props.row.type] }) },
              { colKey: 'cluster_source_type', title: tableTitle(renderHeader, t('来源')), className: 'filter-column', filter: tableFilterOptions([{ text: t('全部'), value: '' }, ...sourceFilters.value], false), cell: tableCell({ default: (props: any) => props.row.cluster_source_name }) },
              { colKey: 'column-6', title: tableTitle(renderHeader, t('创建人')), cell: tableCell({
                default: (props: any) => <bk-user-display-name user-id={props.row.creator}></bk-user-display-name>,
              }) },
              { colKey: 'column-7', title: tableTitle(renderHeader, t('创建时间')), width: '190', cell: tableCell({ default: (props: any) => props.row.create_time }) },
              { colKey: 'column-8', title: tableTitle(renderHeader, t('操作')), width: '160', cell: tableCell({
                default: (props: any) => (
                  <div class='repository-table-operate'>
                    <TButton
                      class='mr10 king-button'
                      disabled={!props.row.permission?.[authorityMapComputed.value.MANAGE_ES_SOURCE_AUTH]}
                      theme='primary'

                      onClick={() => operateHandler(props.row, 'delete')} variant={(true) ? 'text' : ('base')}
                    >
                      {t('删除')}
                    </TButton>
                  </div>
                ),
              }) },
            ]}
            onPageChange={next => updateTablePage(pagination, next, handlePageChange, handleLimitChange)}
            onFilterChange={value => (handleFilterChange)(tableFilterValues(value))}
          />
          </ManagementListLoading>
        </section>

        {/* 新建/编辑归档仓库侧滑 */}
        <RepositorySlider
          editClusterId={editClusterId.value ?? undefined}
          showSlider={showSlider.value}
          onHandleCancelSlider={handleCancelSlider}
          onHandleUpdatedTable={handleUpdatedTable}
        />
      </section>
    );
  },
});
