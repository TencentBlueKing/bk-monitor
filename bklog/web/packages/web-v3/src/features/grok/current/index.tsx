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
import { useApplicationStore } from '@/app/state/domains/application-store';
import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { parsePermissionFailure, reportPermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, onBeforeUnmount, onMounted, ref, computed } from 'vue';


import { debounce } from 'lodash-es';


import { t } from '@/shared/composables/use-locale';

import useUtils from '@/shared/composables/use-utils';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';
import { tenantManager, UserInfoLoadedEventData } from '@/features/retrieval/core/tenant-manager';
import useAdaptivePagination from '@/features/management/manage-v2/hooks/use-adaptive-pagination';

import GrokSlider from './grok-slider';
import GrokTable from './grok-table';
import { IGrokItem } from './types';

import './index.scss';

export default defineComponent({
  name: 'GrokManage',
  components: {
    GrokTable,
    GrokSlider,
  },
  setup() {
    const store = useApplicationStore();
    const { formatResponseListTimeZoneString } = useUtils();

    const searchKeyword = ref('');
    const appliedKeyword = ref('');
    const isLoading = ref(false);
    const listFailed = ref(false);
    const permissionFailure = ref<PermissionFailure>();
    let listRequest = 0;
    const tableData = ref<{
      list: IGrokItem[];
      total: number;
    }>({
      list: [],
      total: 0,
    });

    // 更新人列表
    const updatedBys = ref<{ text: string; value: string }[]>([]);

    // 分页大小列表
    const LIMIT_LIST = [10, 20, 50, 100];

    // 自适应分页大小
    const { limit } = useAdaptivePagination({
      fixedHeight: 254,
      limitList: LIMIT_LIST,
    });

    // 分页配置
    const pagination = ref({
      current: 1,
      count: 0,
      limit: limit.value,
      limitList: LIMIT_LIST,
    });

    // 排序状态
    const sortParams = ref({
      ordering: '',
    });

    // 筛选状态
    const filterParams = ref<{
      is_builtin?: boolean;
      updated_by?: string;
    }>({
      is_builtin: undefined,
      updated_by: undefined,
    });

    // 是否有过滤条件
    const hasFilter = computed(() => {
      return !!(appliedKeyword.value || filterParams.value.is_builtin !== undefined || filterParams.value.updated_by);
    });

    // 弹窗状态
    const dialogVisible = ref(false);
    const dialogLoading = ref(false);
    const isEditMode = ref(false);
    const editGrokData = ref<IGrokItem | null>(null);

    // 获取更新人列表
    const fetchUpdatedByList = async (request: number) => {
      try {
        const response = await ServicesInstance.grok.getUpdatedByList({
          query: {
            bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
          },
        }, { permissionMode: 'local' });
        if (request !== listRequest) return;
        // 将接口返回的数据转换为过滤器所需的格式
        updatedBys.value = response.data.map((username: string) => ({
          text: username,
          value: username,
        }));
        // 批量获取用户信息，用于更新 text 为 display_name
        tenantManager.batchGetUserDisplayInfo(response.data);
      } catch (error) {
        const failure = parsePermissionFailure(error);
        if (failure) return failure;
        console.warn('获取更新人列表失败:', error);
      }
    };

    // 处理用户信息更新事件
    const handleUserInfoUpdate = (data: UserInfoLoadedEventData) => {
      const userInfo = data.userInfo;

      // 更新 updatedBys 中的 text 为 display_name
      updatedBys.value = updatedBys.value.map(item => {
        const info = userInfo.get(item.value);
        if (info && info.display_name) {
          return {
            ...item,
            text: info.display_name,
          };
        }
        return item;
      });
    };

    // 获取 Grok 列表数据
    const fetchGrokData = async () => {
      const request = ++listRequest;
      isLoading.value = true;
      listFailed.value = false;
      permissionFailure.value = undefined;
      try {
        const params = {
          query: {
            bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
            page: pagination.value.current,
            pagesize: pagination.value.limit,
            ...(appliedKeyword.value && { keyword: appliedKeyword.value }),
            ...(sortParams.value.ordering && {
              ordering: sortParams.value.ordering,
            }),
            ...(filterParams.value.is_builtin !== undefined && {
              is_builtin: filterParams.value.is_builtin,
            }),
            ...(filterParams.value.updated_by && {
              updated_by: filterParams.value.updated_by,
            }),
          },
        };
        const response = await ServicesInstance.grok.getGrokList(params, { permissionMode: 'local' });
        if (request !== listRequest) return;
        const formattedList = formatResponseListTimeZoneString(response.data.list || [], {}, [
          'updated_at',
          'created_at',
        ]);
        const total = response.data.total || 0;
        tableData.value = {
          list: formattedList,
          total,
        };
        // 同步更新分页总数
        pagination.value.count = total;
      } catch (error) {
        if (request !== listRequest) return;
        permissionFailure.value = parsePermissionFailure(error);
        if (!permissionFailure.value) console.warn('获取 Grok 数据失败:', error);
        tableData.value = { list: [], total: 0 };
        pagination.value.count = 0;
        listFailed.value = true;
      } finally {
        if (request === listRequest) isLoading.value = false;
      }
    };

    // 统一获取数据的方法
    const fetchAllData = async () => {
      const space = store.spaceUid;
      const list = fetchGrokData();
      const request = listRequest;
      const [, filterFailure] = await Promise.all([list, fetchUpdatedByList(request)]);
      // 列表拒绝由表格就地展示；只有筛选项单独被拒绝时才走全局提示。
      if (filterFailure && request === listRequest && space === store.spaceUid && !permissionFailure.value) {
        reportPermissionFailure(filterFailure);
      }
    };

    // 防抖版本的请求数据
    const fetchAllDataDebounced = debounce(fetchAllData, 300);

    // 搜索处理
    const handleSearch = () => {
      appliedKeyword.value = searchKeyword.value;
      pagination.value.current = 1;
      fetchAllData();
    };

    // 分页变化处理
    const handlePageChange = (current: number) => {
      pagination.value.current = current;
      fetchAllData();
    };

    // 分页大小变化处理
    const handlePageLimitChange = (limit: number) => {
      pagination.value.limit = limit;
      pagination.value.current = 1;
      fetchAllData();
    };

    // 排序变化处理
    const handleSortChange = (sortData: { orderField: string; orderType: string }) => {
      const { orderField, orderType } = sortData;
      if (orderField && orderType) {
        // 转换为接口需要的格式：updated_at / -updated_at
        sortParams.value.ordering = orderType === 'descending' ? `-${orderField}` : orderField;
      } else {
        sortParams.value.ordering = '';
      }
      fetchAllData();
    };

    // 筛选变化处理
    const handleFilterChange = (filters: { is_builtin?: boolean[]; updated_by?: string[] }) => {
      Object.keys(filters).forEach(key => {
        filterParams.value[key] = filters[key]?.[0];
      });
      pagination.value.current = 1;
      fetchAllDataDebounced(); // 使用防抖版本
    };

    // 新建 Grok
    const handleCreate = () => {
      isEditMode.value = false;
      editGrokData.value = null;
      dialogVisible.value = true;
    };

    // 编辑 Grok
    const handleEdit = (row: IGrokItem) => {
      isEditMode.value = true;
      editGrokData.value = row;
      dialogVisible.value = true;
    };

    // 删除 Grok
    const handleDelete = (row: IGrokItem) => {
      showConfirmation({
        type: 'warning',
        subTitle: t('当前Grok名称为{n}，确认要删除？', { n: row.name }),
        confirmFn: () => requestDeleteGrok(row),
      });
    };

    // 执行删除请求
    const requestDeleteGrok = async (row: IGrokItem) => {
      try {
        await ServicesInstance.grok.deleteGrok({
          params: { id: row.id },
        });
        TDesignMessage("success", { content: t('Grok 模式删除成功') });
        fetchAllData();
      } catch (error) {
        console.warn('删除 Grok 失败:', error);
      }
    };

    // 侧栏确认
    const handleDialogConfirm = async (formData: {
      name: string;
      description: string;
      pattern: string;
      sample?: string;
      id?: number;
    }) => {
      dialogLoading.value = true;
      try {
        if (isEditMode.value && formData.id) {
          // 更新
          await ServicesInstance.grok.updateGrok({
            params: { id: formData.id },
            data: {
              bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
              pattern: formData.pattern,
              sample: formData.sample || '',
              description: formData.description,
            },
          });
          TDesignMessage("success", { content: t('Grok 模式更新成功') });
        } else {
          // 创建
          await ServicesInstance.grok.createGrok({
            data: {
              bk_biz_id: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
              name: formData.name,
              pattern: formData.pattern,
              sample: formData.sample || '',
              description: formData.description,
            },
          });
          TDesignMessage("success", { content: t('Grok 模式创建成功') });
        }
        dialogVisible.value = false;
        fetchAllData();
      } catch (error) {
        console.warn(isEditMode.value ? '更新 Grok 失败:' : '创建 Grok 失败:', error);
      } finally {
        dialogLoading.value = false;
      }
    };

    // 侧栏取消
    const handleDialogCancel = () => {
      dialogVisible.value = false;
    };

    // 清空搜索
    const handleClearSearch = () => {
      fetchAllDataDebounced.cancel(); // 取消防抖请求
      searchKeyword.value = '';
      handleSearch();
    };

    // 处理输入框内容改变事件
    const handleInputChange = (value: string) => {
      searchKeyword.value = value;
      setTimeout(() => {
        if (searchKeyword.value === '' && !isLoading.value) {
          handleSearch();
        }
      });
    };

    onMounted(() => {
      fetchAllData();

      // 监听用户信息更新事件
      tenantManager.on('userInfoUpdated', handleUserInfoUpdate);
    });

    onBeforeUnmount(() => {
      listRequest++;
      // 清理防抖函数
      fetchAllDataDebounced.cancel();

      // 清理事件监听
      tenantManager.off('userInfoUpdated', handleUserInfoUpdate);
    });

    return () => (
      <div class='grok-manage'>
        {/* 操作区域 */}
        <div class='operating-area'>
          <div class='operating-left'>
            <TButton
              theme='primary'
              disabled={isLoading.value}
              onClick={handleCreate}
            >
              {t('新建')}
            </TButton>
          </div>
          <div class='operating-right'>
            <t-input
              value={searchKeyword.value}
              placeholder={t('搜索 名称、描述、更新人、定义')}
              clearable
              v-slots={{ suffix: () => <i class='bk-icon icon-search' onClick={() => handleSearch()} /> }}
              onEnter={handleSearch}
              onClear={() => handleClearSearch()}
              onChange={handleInputChange}
            ></t-input>
          </div>
        </div>

        {/* 表格区域 */}
        <GrokTable
          data={tableData.value.list}
          loading={isLoading.value}
          failed={listFailed.value}
          permissionFailure={permissionFailure.value}
          onRetry={fetchGrokData}
          updatedBys={updatedBys.value}
          hasFilter={hasFilter.value}
          pagination={pagination.value}
          onPageChange={handlePageChange}
          onPageLimitChange={handlePageLimitChange}
          onSortChange={handleSortChange}
          onFilterChange={handleFilterChange}
          onClearKeyword={handleClearSearch}
          onEdit={handleEdit}
          onDelete={handleDelete}
        />

        {/* 新建/编辑侧栏 */}
        <GrokSlider
          isShow={dialogVisible.value}
          isEdit={isEditMode.value}
          editData={editGrokData.value}
          loading={dialogLoading.value}
          onConfirm={handleDialogConfirm}
          onCancel={handleDialogCancel}
        />
      </div>
    );
  },
});
