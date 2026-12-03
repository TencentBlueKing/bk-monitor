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

import { Button as TButton } from 'tdesign-vue-next';

import { computed, defineComponent, ref, type PropType } from 'vue';

import { clearTableFilter } from '@/shared/lib/util';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

import { t } from '@/shared/composables/use-locale';
import { TRIGGER_FREQUENCY_OPTIONS, CLIENT_TYPE_OPTIONS } from '../constant';
import { TaskStatus, TaskScene, type CollectionTask, type CreatorFilterOption, type TaskPagination } from './types';
import { useTableSetting } from '@/features/management/manage-v2/hooks/use-table-setting';
import { useSearchTask } from '../hooks/use-search-task';
import { useDownloadFile } from '../hooks/use-download-file';
import TableColumnSetting from '../components/table-column-setting';
import LoadingIcon from '../components/loading-icon';

import './collection-table.scss';

export default defineComponent({
  name: 'CollectionTable',
  components: {
    EmptyStatus,
  },
  props: {
    hasListError: Boolean,
    loading: { type: Boolean, default: false },
    keyword: {
      type: String,
      default: '',
    },
    pagination: {
      type: Object as PropType<TaskPagination>,
      default: () => ({
        current: 1,
        count: 0,
        limit: 10,
        limitList: [10, 20, 50, 100],
      }),
    },
    isAllowedDownload: {
      type: Boolean,
      default: false,
    },
    data: {
      type: Array as PropType<CollectionTask[]>,
      default: () => [],
    },
    indexSetId: {
      type: String,
      default: '',
    },
    hasFilter: {
      type: Boolean,
      default: false,
    },
    createdBys: {
      type: Array as PropType<CreatorFilterOption[]>,
      default: () => [],
    },
  },
  emits: [
    'retry',
    'clear-keyword',
    'clone-task',
    'view-task',
    'page-change',
    'page-limit-change',
    'filter-change',
    'sort-change',
    "pageChange", "pageLimitChange", "filterChange", "sortChange", "clearKeyword", "cloneTask", "viewTask"],
  setup(props, { emit }) {
    const logTableRef = ref<Parameters<typeof clearTableFilter>[0] | null>(null); // 表格引用

    // 表格字段配置
    const tableFields = [
      { id: 'task_id', label: t('任务 ID') },
      { id: 'task_name', label: t('任务名称'), disabled: true },
      { id: 'openid', label: 'openid', disabled: true },
      { id: 'status_name', label: t('任务状态') },
      { id: 'scene_name', label: t('任务阶段') },
      { id: 'created_by', label: t('创建人') },
      { id: 'created_at', label: t('创建时间') },
      { id: 'log_path', label: t('日志路径') },
      { id: 'frequency', label: t('触发频率') },
      { id: 'platform', label: t('客户端类型') },
      { id: 'max_file_num', label: t('最大文件个数') },
    ];

    // 默认显示的字段ID
    const defaultSelectedIds = [
      'task_id',
      'task_name',
      'openid',
      'status_name',
      'scene_name',
      'created_by',
      'created_at',
      'log_path',
    ];

    // 使用表格设置 hook
    const { columnSetting, checkFields, handleSettingChange } = useTableSetting({
      cacheKey: 'clientLog',
      fields: tableFields,
      defaultSelectedIds,
    });

    // 使用检索任务 Hook
    const { searchTask } = useSearchTask();

    // 使用文件下载 Hook
    const { downloadFile: download } = useDownloadFile();

    const allFilterOption = { text: t('全部'), value: '' };

    // 任务状态选项
    const taskStatuses = [
      allFilterOption,
      { text: t('待审批'), value: TaskStatus.PENDING_APPROVAL },
      { text: t('审批通过'), value: TaskStatus.APPROVED },
      { text: t('审批拒绝'), value: TaskStatus.REJECTED },
      { text: t('已创建'), value: TaskStatus.CREATED },
      { text: t('执行中'), value: TaskStatus.RUNNING },
      { text: t('停止'), value: TaskStatus.STOPPED },
      { text: t('执行失败'), value: TaskStatus.FAILED },
      { text: t('执行完成'), value: TaskStatus.COMPLETED },
      { text: t('创建失败'), value: TaskStatus.CREATE_FAILED },
      { text: t('认领超时'), value: TaskStatus.CLAIM_TIMEOUT },
      { text: t('执行超时'), value: TaskStatus.EXECUTION_TIMEOUT },
      { text: t('认领中'), value: TaskStatus.CLAIMING },
      { text: t('已删除'), value: TaskStatus.DELETED },
      { text: t('创建中'), value: TaskStatus.CREATING },
      { text: t('启动中'), value: TaskStatus.STARTING },
    ];

    // 任务阶段选项
    const taskScenes = [
      allFilterOption,
      { text: t('登录后'), value: TaskScene.AFTER_LOGIN },
      { text: t('登录前'), value: TaskScene.BEFORE_LOGIN },
    ];

    // 添加分页变化事件处理函数
    const handlePageChange = (current: number) => {
      emit('page-change', current);
    };

    // 添加分页限制变化事件处理函数
    const handlePageLimitChange = (limit: number) => {
      emit('page-limit-change', limit);
    };

    // 过滤器变化事件处理函数
    const handleFilterChange = (filters: any) => {
      emit('filter-change', filters);
    };

    // 排序变化事件处理函数
    const handleSortChange = (sort: any) => {
      emit('sort-change', sort);
    };

    // 空状态类型计算属性
    const emptyType = computed(() => {
      if (props.hasListError) return '500';
      return props.hasFilter ? 'search-empty' : 'empty';
    });

    // 清空过滤条件
    const clearFilters = () => {
      clearTableFilter(logTableRef.value!);
      emit('clear-keyword');
    };

    // 克隆任务
    const cloneTask = (task: CollectionTask) => {
      emit('clone-task', task);
    };

    // 查看任务
    const viewTask = (task: CollectionTask) => {
      emit('view-task', task);
    };

    // 下载文件
    const downloadFile = async (fileName: string, status: number) => {
      if (status !== TaskStatus.COMPLETED) {
        return;
      }
      download(fileName, props.isAllowedDownload, { useResponseFileName: true });
    };

    // 检索任务 - 直接传入查询条件
    const handleSearchTask = (row: CollectionTask) => {
      const conditions = [
        {
          field: 'task_id',
          operator: '=',
          value: row.task_id,
        },
      ];
      searchTask(props.indexSetId, conditions, [row.processed_at, 'now']);
    };

    const textSlot = (field: string) => ({
      default: ({ row }: { row: CollectionTask }) => (
        <div
          class='overflow-hidden-text'
          v-log-overflow-tips
        >
          {String(row[field] ?? '')}
        </div>
      ),
    });

    // 任务名称插槽
    const nameSlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <TButton
          class='king-button name-button'

          theme='primary'
          onClick={() => viewTask(row)} variant={(true) ? 'text' : ('base')}
        >
          <span
            class='name-button-text'
            v-log-overflow-tips
          >
            {row.task_name}
          </span>
        </TButton>
      ),
    };

    // openid插槽
    const openidSlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <div
          class='overflow-hidden-text'
          v-log-overflow-tips
        >
          {row.openid.split('\n').join(';')}
        </div>
      ),
    };

    // 任务状态插槽
    const statusSlot = {
      default: ({ row }: { row: CollectionTask }) => {
        // 加载中状态：执行中、创建中、启动中、认领中
        const loadingStatuses = [TaskStatus.RUNNING, TaskStatus.CREATING, TaskStatus.STARTING, TaskStatus.CLAIMING];

        // 失败状态：创建失败、认领超时、审批拒绝、执行失败、执行超时
        const failedStatuses = [
          TaskStatus.CREATE_FAILED,
          TaskStatus.CLAIM_TIMEOUT,
          TaskStatus.REJECTED,
          TaskStatus.FAILED,
          TaskStatus.EXECUTION_TIMEOUT,
        ];

        // 成功状态：审批通过、执行完成、已创建
        const successStatuses = [TaskStatus.APPROVED, TaskStatus.COMPLETED, TaskStatus.CREATED];

        // 停止状态：停止、已删除
        const stoppedStatuses = [TaskStatus.STOPPED, TaskStatus.DELETED];

        // 待审批状态
        const pendingStatuses = [TaskStatus.PENDING_APPROVAL];

        const renderStatusIcon = () => {
          if (loadingStatuses.includes(row.status)) {
            return <LoadingIcon />;
          }
          if (failedStatuses.includes(row.status)) {
            return <div class='status-dot status-failed'></div>;
          }
          if (successStatuses.includes(row.status)) {
            return <div class='status-dot status-success'></div>;
          }
          if (stoppedStatuses.includes(row.status)) {
            return <div class='status-dot status-stopped'></div>;
          }
          if (pendingStatuses.includes(row.status)) {
            return <div class='status-dot status-pending'></div>;
          }
          return null;
        };

        return (
          <div class='status-row'>
            <div
              class='status-icon'
              key={row.status}
            >
              {renderStatusIcon()}
            </div>
            <div
              class='overflow-hidden-text'
              v-log-overflow-tips
            >
              {row.status_name}
            </div>
          </div>
        );
      },
    };

    // 创建人插槽
    const creatorSlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <div
          class='overflow-hidden-text'
          v-log-overflow-tips
        >
          <bk-user-display-name user-id={row.created_by}></bk-user-display-name>
        </div>
      ),
    };

    // 客户端类型插槽
    const platformSlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <div
          class='platform-row overflow-hidden-text'
          v-log-overflow-tips
        >
          {CLIENT_TYPE_OPTIONS.find(option => option.value === row.platform)?.label || row.platform}
        </div>
      ),
    };

    // 触发频率插槽
    const frequencySlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <div
          class='frequency-row overflow-hidden-text'
          v-log-overflow-tips
        >
          {TRIGGER_FREQUENCY_OPTIONS.find(option => option.value === row.frequency)?.label || row.frequency}
        </div>
      ),
    };

    // 操作项插槽
    const operateSlot = {
      default: ({ row }: { row: CollectionTask }) => (
        <div class='log-table-operate'>
          <span
            class='king-button'
            v-log-tooltip={{
              content: t('任务未处理完成'),
              disabled: row.process_status === 'success',
            }}
          >
            <TButton

              theme='primary'
              disabled={row.process_status !== 'success'}
              onClick={() => handleSearchTask(row)} variant={(true) ? 'text' : ('base')}
            >
              {t('检索')}
            </TButton>
          </span>
          <TButton
            class='king-button'

            theme='primary'
            onClick={() => cloneTask(row)} variant={(true) ? 'text' : ('base')}
          >
            {t('克隆')}
          </TButton>
          <span
            class='king-button'
            v-log-tooltip={{
              content: t('暂无下载链接，请在任务完成后点击下载'),
              disabled: row.status === TaskStatus.COMPLETED,
            }}
          >
            <TButton
              disabled={row.status !== TaskStatus.COMPLETED}

              class={[
                {
                  'disabled-download': !props.isAllowedDownload,
                },
              ]}
              theme='primary'
              v-cursor={{
                active: row.status === TaskStatus.COMPLETED && !props.isAllowedDownload,
              }}
              onClick={() => downloadFile(row.file_name, row.status)} variant={(true) ? 'text' : ('base')}
            >
              {t('下载文件')}
            </TButton>
          </span>
        </div>
      ),
    };

    return () => (
      <ManagementListLoading class='log-table' loading={props.loading}>
        <bk-table
          data={props.data}
          pagination={props.pagination}
          outer-border={false}
          filter-row={() => null}
          ref={logTableRef}
          onPage-change={handlePageChange}
          onPage-limit-change={handlePageLimitChange}
          onFilter-change={handleFilterChange}
          onSort-change={handleSortChange}
          v-slots={{
            empty: () => (
              <div class='bklog-table-empty-region'>
                {!props.loading && <EmptyStatus emptyType={emptyType.value} onOperation={operation => operation === 'refresh' ? emit('retry') : clearFilters()} />}
              </div>
            ),
          }}
        >
          {checkFields('task_id') && (
            <bk-table-column
              key='task_id'
              class-name='filter-column overflow-hidden-text'
              width='100'
              label={t('任务 ID')}
              prop='task_id'
              v-slots={textSlot('task_id')}
            />
          )}
          <bk-table-column
            nativeCellSlot={true}
            key='task_name'
            class-name='filter-column'
            min-width='140'
            label={t('任务名称')}
            prop='task_name'
            v-slots={nameSlot}
          />
          <bk-table-column
            nativeCellSlot={true}
            key='openid'
            class-name='filter-column overflow-hidden-text'
            min-width='140'
            label='openid'
            prop='openid'
            v-slots={openidSlot}
          />
          {checkFields('status_name') && (
            <bk-table-column
              nativeCellSlot={true}
              key='status_name'
              class-name='filter-column overflow-hidden-text'
              width='120'
              label={t('任务状态')}
              prop='status_name'
              column-key='status'
              filters={taskStatuses}
              filter-multiple={false}
              v-slots={statusSlot}
            />
          )}
          {checkFields('scene_name') && (
            <bk-table-column
              key='scene_name'
              class-name='filter-column overflow-hidden-text'
              width='120'
              label={t('任务阶段')}
              prop='scene_name'
              column-key='scene'
              filters={taskScenes}
              filter-multiple={false}
              v-slots={textSlot('scene_name')}
            />
          )}
          {checkFields('created_by') && (
            <bk-table-column
              nativeCellSlot={true}
              key='created_by'
              class-name='filter-column overflow-hidden-text'
              min-width='100'
              label={t('创建人')}
              prop='created_by'
              column-key='created_by'
              filters={[allFilterOption, ...props.createdBys]}
              filter-multiple={false}
              filter-searchable
              v-slots={creatorSlot}
            />
          )}
          {checkFields('created_at') && (
            <bk-table-column
              key='created_at'
              class-name='filter-column overflow-hidden-text'
              width='190'
              label={t('创建时间')}
              prop='created_at'
              sortable='custom'
              v-slots={textSlot('created_at')}
            />
          )}
          {checkFields('log_path') && (
            <bk-table-column
              key='log_path'
              class-name='filter-column overflow-hidden-text'
              min-width='160'
              label={t('日志路径')}
              prop='log_path'
              v-slots={textSlot('log_path')}
            />
          )}
          {checkFields('frequency') && (
            <bk-table-column
              nativeCellSlot={true}
              key='frequency'
              class-name='filter-column overflow-hidden-text'
              width='100'
              label={t('触发频率')}
              prop='frequency'
              v-slots={frequencySlot}
            />
          )}
          {checkFields('platform') && (
            <bk-table-column
              nativeCellSlot={true}
              key='platform'
              class-name='filter-column overflow-hidden-text'
              width='100'
              label={t('客户端类型')}
              prop='platform'
              v-slots={platformSlot}
            />
          )}
          {checkFields('max_file_num') && (
            <bk-table-column
              key='max_file_num'
              class-name='filter-column overflow-hidden-text'
              width='120'
              label={t('最大文件个数')}
              prop='max_file_num'
              v-slots={textSlot('max_file_num')}
            />
          )}
          <bk-table-column
            nativeCellSlot={true}
            label={t('操作')}
            width='190'
            fixed='right'
            v-slots={operateSlot}
          />
          <bk-table-column
            key='setting'
            width='44'
            fixed='right'
            render-header={() => (
              <TableColumnSetting
                fields={columnSetting.value.fields}
                selected={columnSetting.value.selectedFields}
                onChange={handleSettingChange}
              />
            )}
          />
        </bk-table>
      </ManagementListLoading>
    );
  },
});
