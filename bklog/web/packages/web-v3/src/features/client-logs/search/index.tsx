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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { ServicesInstance } from '@/platform/services';

import { computed, defineComponent, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';

import SearchBar from './search-bar/index';
import UserInfoCard from './user-info-card/index';
import TaskListPanel from './task-list-panel/index';
import BatchDownloadDialog from './task-list-panel/batch-download-dialog';
import LogDetailPanel from './log-detail-panel/index';
import { MAX_BATCH_DOWNLOAD_TASKS } from './types';
import type { SearchParams, LogItem, UserReportStats, ProcessStatus, DataSource, UrlState } from './types';
import useUrlSync from './use-url-sync';


import { handleTransformToTimestamp } from '@/shared/ui/time-range/utils';
import { t } from '@/shared/composables/use-locale';
import * as authorityMap from '@/shared/lib/authority-map';
import { checkPermissionList } from '@/shared/lib/permission-actions';
import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
import { getExternalDefaultRoute } from '@/app/router/helper';
import { useDownloadFile } from '../management/hooks/use-download-file';

import ClientLogLoadingSkeleton from './loading-skeleton';
import { useSkeletonPresence } from '@/shared/ui/loading/presence';

import './index.scss';

export default defineComponent({
  name: 'ClientLogSearch',
  components: {
    SearchBar,
    UserInfoCard,
    TaskListPanel,
    BatchDownloadDialog,
    LogDetailPanel,
  },
  setup() {
    const store = useApplicationStore();
    const router = useRouter();

    // ---- URL 参数同步 ----
    const { getUrlState, syncUrlParams, clearUrlParams } = useUrlSync();
    const initialUrlState = getUrlState();

    // ---- 从 URL 回填 spaceUid 到 store ----
    const route = useRoute();
    const urlSpaceUid = route.query.spaceUid as string;
    if (urlSpaceUid && urlSpaceUid !== store.spaceUid) {
      store.updateSpace(urlSpaceUid);
    }

    /** 是否有下载权限 */
    const isAllowedDownload = ref(false);

    /** 获取下载权限 */
    let permissionVersion = 0;
    const checkDownloadPermission = async () => {
      const version = ++permissionVersion;
      const spaceUid = store.spaceUid;
      isAllowedDownload.value = false;
      try {
        const params = {
          data: {
            action_ids: [authorityMap.DOWNLOAD_FILE_AUTH],
            resources: [
              {
                type: 'space',
                id: store.spaceUid,
              },
            ],
          },
        };
        const response = await checkPermissionList<typeof params, { data: { action_id: string; is_allowed: boolean }[] }>(
          ServicesInstance.auth,
          params,
        );
        if (version !== permissionVersion || spaceUid !== store.spaceUid) return;
        isAllowedDownload.value = response.data.some(item =>
          item.action_id === authorityMap.DOWNLOAD_FILE_AUTH && item.is_allowed);
      } catch (err) {
        console.warn('权限检查失败:', err);
      }
    };

    /** 是否收起左侧任务列表面板 */
    const isTaskListCollapsed = ref(false);

    /** 是否折叠用户信息卡片 */
    const isUserInfoCollapsed = ref(false);

    /** 当前选中的日志条目 */
    const selectedLogItem = ref<LogItem | null>(null);

    /** 当前用户累计上报统计 */
    const userReportStats = ref<UserReportStats | null>(null);
    let clientInfoRequest = 0;

    /** 当前索引集ID */
    const indexSetId = ref<string>('');

    /** 任务列表数据 */
    const taskList = ref<LogItem[]>([]);

    /** 批量选择使用每条记录入列时生成的唯一标识 */
    const selectedTaskKeys = ref<string[]>([]);
    const isBatchDownloadDialogVisible = ref(false);

    let selectionSequence = 0;

    /** 原标识追加页面内自增序号，保留每条记录的对象引用 */
    const withSelectionKey = (item: Omit<LogItem, 'selectionKey'>): LogItem => {
      const originalKey =
        item.source === 'task' ? `task:${item.id ?? item.task_id ?? item.file_name}` : `report:${item.file_name}`;
      selectionSequence += 1;
      return Object.assign(item, { selectionKey: `${originalKey}:${selectionSequence}` });
    };

    /** 读取已有标识，勾选和移出时不重新生成 */
    const getTaskSelectionKey = (item: LogItem) => item.selectionKey;

    /** 将选中标识映射为当前列表里仍已采集的任务 */
    const selectedTaskItems = computed(() => {
      const keys = new Set(selectedTaskKeys.value);
      return taskList.value.filter(item => item.process_status === 'success' && keys.has(getTaskSelectionKey(item)));
    });

    /** 判断卡片是否已勾选 */
    const isTaskSelected = (item: LogItem) => selectedTaskKeys.value.includes(getTaskSelectionKey(item));

    /** 清空批量选择并关闭确认弹窗 */
    const clearBatchSelection = () => {
      selectedTaskKeys.value = [];
      isBatchDownloadDialogVisible.value = false;
    };

    /** 列表或处理状态更新后剔除已失效的勾选 */
    const reconcileBatchSelection = () => {
      const validKeys = new Set(
        taskList.value.filter(item => item.process_status === 'success').map(getTaskSelectionKey),
      );
      selectedTaskKeys.value = selectedTaskKeys.value.filter(key => validKeys.has(key));
      if (selectedTaskKeys.value.length === 0) isBatchDownloadDialogVisible.value = false;
    };

    /** 处理单张任务卡片或浮层移出时的勾选变化 */
    const handleTaskSelectionChange = (item: LogItem, checked: boolean) => {
      if (item.process_status !== 'success') return;
      const key = getTaskSelectionKey(item);
      if (checked) {
        selectedTaskKeys.value = [...new Set([...selectedTaskKeys.value, key])];
      } else {
        selectedTaskKeys.value = selectedTaskKeys.value.filter(selectedKey => selectedKey !== key);
      }
      if (selectedTaskKeys.value.length === 0) isBatchDownloadDialogVisible.value = false;
    };

    /** 合并当前已加载列表中全部已采集的任务 */
    const handleSelectAllCollected = () => {
      const loadedKeys = taskList.value.filter(item => item.process_status === 'success').map(getTaskSelectionKey);
      selectedTaskKeys.value = [...new Set([...selectedTaskKeys.value, ...loadedKeys])];
    };

    /** 已选任务不超过 20 个时打开下载确认弹窗 */
    const handleOpenBatchDownloadDialog = () => {
      if (selectedTaskItems.value.length > 0 && selectedTaskItems.value.length <= MAX_BATCH_DOWNLOAD_TASKS) {
        isBatchDownloadDialogVisible.value = true;
      }
    };

    const { downloadFiles } = useDownloadFile();

    /** 确认批量下载：快照文件名后立即清空勾选并关闭弹窗，再串行下载 */
    const handleConfirmBatchDownload = () => {
      const fileNames = selectedTaskItems.value.map(item => item.file_name).filter((item): item is NonNullable<typeof item> => Boolean(item));
      clearBatchSelection();
      if (!fileNames.length) return;
      downloadFiles(fileNames, isAllowedDownload.value, { useResponseFileName: true });
    };

    /** 轮询定时器 */
    const pollingTimer = ref<number | null>(null);

    /** 组件是否已销毁 */
    const isComponentDestroyed = ref(false);

    /** 轮询间隔（毫秒） */
    const POLLING_INTERVAL = 20000;

    /** 搜索完成后是否为空数据状态（仅"全部"tab下显示全屏遮罩） */
    const isEmptyState = computed(() => taskSource.value === '' && taskList.value.length === 0);

    /** 面板是否正在加载（仅手动查询） */
    const isPanelLoading = ref(false);

    /** 任务列表是否正在加载（含首次和加载更多） */
    const isTaskListLoading = ref(false);

    /** 分页参数 */
    const page = ref(1);
    const computedPagesize = ref(20);
    const hasMore = ref(true);

    /** task-list-panel 组件实例引用，用于初始计算 pagesize */
    const taskListPanelRef = ref<any>(null);
    const searchBarRef = ref<any>(null);

    /** content-wrapper 元素引用，用于 ResizeObserver */
    const contentWrapperRef = ref<HTMLElement | null>(null);

    /** ResizeObserver 实例 */
    let resizeObserver: ResizeObserver | null = null;
    let resizeTimer: number | undefined;

    /** 空状态区域比 taskListPanel 高出的像素差值 */
    const EMPTY_STATE_HEIGHT_OFFSET = 91;

    /** 是否已经执行过搜索 */
    const hasSearched = ref(false);
    const isContentPending = computed(() => !hasSearched.value || isPanelLoading.value);
    const contentSkeleton = useSkeletonPresence(isContentPending);


    /** 任务列表来源 */
    const taskSource = ref<string>('');

    /**
     * 根据面板可用高度计算分页大小
     * 可用高度 = 面板高度 - 上padding(12) 上margin(16) - 下padding(12) - header(24) - tabs(44)
     * 每个 item 占 75px
     * 分档：<10 → 10, 10~19 → 20, 20~49 → 50, ≥50 → 100
     */
    const calcPagesize = (panelHeight: number): number => {
      const availableHeight = panelHeight - 108;
      const itemCount = Math.floor(availableHeight / 75);
      if (itemCount < 10) return 10;
      if (itemCount < 20) return 20;
      if (itemCount < 50) return 50;
      return 100;
    };

    /** 上一次搜索参数，供触底加载更多使用 */
    const lastSearchParams = ref<SearchParams>({ conditions: [], timeRange: ['', ''], timezone: window.timezone });
    const initialSelectedFileName = initialUrlState.file_name || initialUrlState.fileName;
    let shouldRestoreInitialSelection = Boolean(initialSelectedFileName);

    /** 文件名条件存在时复用 file_name，否则用 fileName 保存当前选中项。 */
    const syncSelectedFileName = (fileName: string) => {
      const hasFileNameCondition = lastSearchParams.value.conditions.some(condition => condition.key === 'file_name');
      syncUrlParams(
        hasFileNameCondition ? { file_name: fileName, fileName: undefined } : { fileName, file_name: undefined },
      );
    };

    /**
     * 请求任务列表
     * @param isLoadMore 是否为加载更多模式
     */
    let taskListRequest = 0;

    const fetchTaskList = (params: SearchParams, isLoadMore = false) => {
      if (isComponentDestroyed.value) return;
      const request = ++taskListRequest;
      const requestedPage = isLoadMore ? page.value : 1;
      if (!isLoadMore) {
        page.value = 1;
        hasMore.value = true;
        isPanelLoading.value = true;
        hasSearched.value = true;
      }
      isTaskListLoading.value = true;

      const bkBizId = store.bkBizId;
      const [startTime, endTime] = params.timeRange;

      const query: Record<string, any> = {
        bk_biz_id: bkBizId,
        page: page.value,
        pagesize: computedPagesize.value,
      };

      if (taskSource.value) {
        query.source = taskSource.value;
      }

      for (const condition of params.conditions) {
        if (condition.value.trim()) {
          query[condition.key] = condition.value.trim();
        }
      }

      if (startTime) {
        query.start_time = startTime;
      }
      if (endTime) {
        query.end_time = endTime;
      }

      ServicesInstance.clientLog.getTaskList({ query }, { cancelWhenRouteChange: true })
        .then((res: any) => {
          if (request !== taskListRequest || isComponentDestroyed.value) return;
          const list: LogItem[] = (res?.data?.list ?? []).map(withSelectionKey);
          const total = res?.data?.total ?? 0;
          if (isLoadMore) {
            taskList.value = [...taskList.value, ...list];
          } else {
            taskList.value = list;
            // 重新查询时重置滚动位置到顶部
            taskListPanelRef.value?.resetScroll?.();
            // 首次加载默认选中第一项
            const restoreInitialSelection = shouldRestoreInitialSelection;
            shouldRestoreInitialSelection = false;
            if (list.length > 0) {
              const matchedItem = restoreInitialSelection
                ? list.find((item: LogItem) => item.file_name === initialSelectedFileName)
                : null;
              selectedLogItem.value = matchedItem || list[0];
              fetchClientInfo(selectedLogItem.value);
              syncSelectedFileName(selectedLogItem.value.file_name);
            } else {
              selectedLogItem.value = null;
              userReportStats.value = null;
            }
          }
          reconcileBatchSelection();
          hasMore.value = taskList.value.length < total;
          // 加载完成后检查是否有 running 任务，决定是否启动轮询
          const hasRunning = taskList.value.some(item => item.process_status === 'running');
          if (hasRunning && !pollingTimer.value) {
            startPolling();
          }
        })
        .catch((_err: any) => {
          if (request !== taskListRequest || isComponentDestroyed.value) return;
          if (isLoadMore) page.value = requestedPage - 1;
          if (!isLoadMore) {
            taskList.value = [];
            selectedLogItem.value = null;
            userReportStats.value = null;
            clearBatchSelection();
          }
        })
        .finally(() => {
          if (request !== taskListRequest || isComponentDestroyed.value) return;
          isPanelLoading.value = false;
          isTaskListLoading.value = false;
        });
    };

    /** 搜索回调 */
    const handleSearch = (params: SearchParams) => {
      stopPolling();
      clearBatchSelection();
      const [startTime, endTime] = params.timeRange;
      const [startTs, endTs] = handleTransformToTimestamp([String(startTime), String(endTime)]);
      lastSearchParams.value = { ...params, timeRange: [startTs, endTs] };
      const conditionState: Partial<UrlState> = {
        openid: undefined,
        task_id: undefined,
        file_name: undefined,
        extend_info: undefined,
      };
      params.conditions.forEach(condition => {
        conditionState[condition.key] = condition.value;
      });
      // 新版 URL 仅同步具体搜索字段；keyword/valueType 只保留兼容读取。
      syncUrlParams({
        ...conditionState,
        keyword: undefined,
        valueType: undefined,
        ...(conditionState.file_name ? { fileName: undefined } : {}),
        startTime: String(startTime),
        endTime: String(endTime),
        timezone: params.timezone,
      });
      fetchTaskList(lastSearchParams.value);
    };

    /** 触底加载更多 */
    const handleLoadMore = () => {
      if (isTaskListLoading.value || !hasMore.value) return;
      page.value += 1;
      fetchTaskList(lastSearchParams.value, true);
    };

    /** 切换任务列表收起状态 */
    const handleToggleTaskList = (collapsed: boolean) => {
      isTaskListCollapsed.value = collapsed;
    };

    /** 任务列表来源切换 */
    const handleSourceChange = (source: string) => {
      clearBatchSelection();
      taskSource.value = source;
      fetchTaskList(lastSearchParams.value, false);
      if (taskListPanelRef.value?.resetScroll) {
        taskListPanelRef.value.resetScroll();
      }
    };

    /** 展开任务列表（从 LogDetailPanel 触发） */
    const handleExpandTaskList = () => {
      isTaskListCollapsed.value = false;
    };

    /** LogDetailPanel URL 同步回调 */
    const handleUrlSync = (state: Partial<UrlState>) => {
      syncUrlParams(state);
    };

    /** LogDetailPanel 滚动状态变化回调（控制用户信息卡片折叠/展开） */
    const handleScrollStateChange = (collapsed: boolean) => {
      isUserInfoCollapsed.value = collapsed;
    };

    /** 点击日志条目 */
    const handleLogItemSelect = (item: LogItem) => {
      selectedLogItem.value = item;
      fetchClientInfo(item);
      // 手动切换任务时同步 URL（选中的任务文件名，同时清除文件和过滤/高亮状态）
      syncUrlParams({
        ...(lastSearchParams.value.conditions.some(condition => condition.key === 'file_name')
          ? { file_name: item.file_name, fileName: undefined }
          : { fileName: item.file_name, file_name: undefined }),
        fileId: undefined,
        filterKey: [],
        filterType: undefined,
        highlightList: [],
      });
    };

    /**
     * 请求用户信息
     */
    const fetchClientInfo = (item: LogItem) => {
      const request = ++clientInfoRequest;
      userReportStats.value = null;
      if (!item.openid) return;
      const bkBizId = store.bkBizId;
      const isCurrent = () =>
        !isComponentDestroyed.value &&
        request === clientInfoRequest &&
        store.bkBizId === bkBizId &&
        selectedLogItem.value?.openid === item.openid;
      const [startTime, endTime] = lastSearchParams.value.timeRange;

      const query: Record<string, any> = {
        bk_biz_id: bkBizId,
        openid: item.openid,
      };

      if (startTime) {
        query.start_time = startTime;
      }
      if (endTime) {
        query.end_time = endTime;
      }

      ServicesInstance.clientLog.getClientInfo({ query }, { cancelWhenRouteChange: true })
        .then((res: any) => {
          if (isCurrent()) userReportStats.value = res?.data;
        })
        .catch((_err: any) => {
          if (isCurrent()) userReportStats.value = null;
        });
    };

    /** 停止轮询 */
    const stopPolling = () => {
      if (pollingTimer.value) {
        clearTimeout(pollingTimer.value);
        pollingTimer.value = null;
      }
    };

    /** 原地更新同名文件的采集状态，保留每条记录及当前选中项的对象引用 */
    const updateTasksByFileName = (targetItem: LogItem, status: ProcessStatus, processedAt?: string | null) => {
      taskList.value.forEach(item => {
        const isMatched = targetItem.file_name ? item.file_name === targetItem.file_name : item === targetItem;
        if (!isMatched) return;
        item.process_status = status;
        if (processedAt !== null && processedAt !== undefined) {
          item.processed_at = processedAt;
        }
      });
      reconcileBatchSelection();
    };

    /** 按接口返回的标识定位文件，再同步所有同名记录的采集状态 */
    const updateTaskStatus = (
      source: DataSource,
      id: number | string,
      status: ProcessStatus,
      processedAt?: string | null,
    ) => {
      const targetItem = taskList.value.find(item => {
        if (source === 'task') {
          return item.source === 'task' && String(item.task_id) === String(id);
        }
        return item.source === 'report' && item.file_name === id;
      });
      if (targetItem) {
        updateTasksByFileName(targetItem, status, processedAt);
      }
    };

    /** 检查任务状态 */
    const checkTaskStatus = async () => {
      if (isComponentDestroyed.value) return;

      const pendingItems = taskList.value.filter(item => item.process_status === 'running');
      if (pendingItems.length === 0) {
        stopPolling();
        return;
      }

      // 按 source 分组
      const taskItems = pendingItems.filter(item => item.source === 'task');
      const reportItems = pendingItems.filter(item => item.source === 'report');

      const bkBizId = store.bkBizId;

      // 同时查询 task 和 report 类型任务状态
      const queries: Promise<void>[] = [];

      if (taskItems.length > 0) {
        const taskIdList = [
          ...new Set(
            taskItems
              .map(item => item.task_id)
              .filter((id): id is string => id !== null)
              .map(String),
          ),
        ];
        queries.push(
          ServicesInstance.clientLog.getTaskStatus(
            {
              data: {
                bk_biz_id: bkBizId,
                task_id_list: taskIdList,
              },
            },
            { permissionMode: 'silent' },
          )
            .then(res => {
              if (res?.data && Array.isArray(res.data)) {
                res.data.forEach((statusItem: any) => {
                  if (statusItem.process_status !== 'pending' && statusItem.process_status !== 'running') {
                    updateTaskStatus('task', statusItem.task_id, statusItem.process_status, statusItem.processed_at);
                  }
                });
              }
            }),
        );
      }

      if (reportItems.length > 0) {
        const fileNameList = [...new Set(reportItems.map(item => item.file_name))];
        queries.push(
          ServicesInstance.collect.getFileStatus(
            {
              data: {
                file_name_list: fileNameList,
              },
            },
            { permissionMode: 'silent' },
          )
            .then(res => {
              if (res?.data && Array.isArray(res.data)) {
                res.data.forEach((statusItem: any) => {
                  if (statusItem.status !== 'pending' && statusItem.status !== 'running') {
                    updateTaskStatus(
                      'report',
                      statusItem.file_name,
                      statusItem.status as ProcessStatus,
                      statusItem.processed_at,
                    );
                  }
                });
              }
            }),
        );
      }

      await Promise.all(queries);

      // 检查是否仍有 running 任务，决定是否继续轮询
      const stillHasRunning = taskList.value.some(item => item.process_status === 'running');
      if (stillHasRunning && !isComponentDestroyed.value) {
        startPolling();
      } else {
        stopPolling();
      }
    };

    /** 启动轮询 */
    const startPolling = () => {
      stopPolling();
      pollingTimer.value = window.setTimeout(() => {
        if (!isComponentDestroyed.value) {
          checkTaskStatus();
        }
      }, POLLING_INTERVAL);
    };

    /** 立即采集 */
    const handleCollectNow = async (item: LogItem) => {
      stopPolling();

      // 先将同名文件的所有记录修改为 running，保持当前选中项不变
      updateTasksByFileName(item, 'running');

      // 调用同步接口
      const bkBizId = store.bkBizId;
      try {
        if (item.source === 'task') {
          await ServicesInstance.clientLog.syncTask({
            data: {
              bk_biz_id: bkBizId,
              task_id_list: [item.task_id],
            },
          });
        } else {
          await ServicesInstance.collect.syncUserReport({
            data: {
              bk_biz_id: bkBizId,
              file_name_list: [item.file_name],
            },
          });
        }
      } catch (err) {
        console.error('采集失败:', err);
      }

      // 重新启动轮询
      startPolling();
    };

    // 获取索引集ID
    let indexSetRequest = 0;
    const getIndexSetId = async () => {
      const request = ++indexSetRequest;
      indexSetId.value = '';
      try {
        const params = {
          query: {
            bk_biz_id: store.bkBizId,
          },
        };

        const response = await ServicesInstance.collect.getTaskIndexSetId(params, { cancelWhenRouteChange: true });
        if (isComponentDestroyed.value || request !== indexSetRequest) return false;
        if (response.data && response.data.index_set_id) {
          indexSetId.value = String(response.data.index_set_id);
        }
      } catch (error) {
        if (isComponentDestroyed.value || request !== indexSetRequest) return false;
        console.warn('获取索引集ID失败:', error);
      }
      return true;
    };

    /** 业务切换后检查功能开关/权限，无权限则跳转 */
    watch(
      () => route.query.spaceUid as string,
      (newSpaceUid, oldSpaceUid) => {
        if (newSpaceUid && newSpaceUid !== oldSpaceUid) {
          // 业务切换时清空 URL 中的条件
          clearUrlParams();
          const isExternal = store.isExternal;
          const hasPermission = isFeatureToggleOn('tgpa_task', [String(store.bkBizId), String(newSpaceUid)]);
          const externalMenu = store.externalMenu as string[];
          const hasExternalPermission = isExternal && (externalMenu || []).includes('client-log-search');
          // 灰度开关关闭 或 外部版无权限 则跳转
          if (!hasPermission || (isExternal && !hasExternalPermission)) {
            const targetRoute = isExternal
              ? getExternalDefaultRoute((externalMenu || []).filter((m: string) => m !== 'client-log-search'))
              : 'retrieve';
            router.replace({
              name: targetRoute,
              query: {
                spaceUid: String(newSpaceUid),
                bizId: String(store.bkBizId),
              },
            });
            return;
          }
          // 重新触发搜索
          stopPolling();
          taskListRequest++;
          clientInfoRequest++;
          taskList.value = [];
          selectedLogItem.value = null;
          clearBatchSelection();
          userReportStats.value = null;
          hasMore.value = true;
          page.value = 1;
          searchBarRef.value?.reSearch();
          getIndexSetId();
          checkDownloadPermission();
        }
      },
    );

    /**
     * 重新计算分页大小，若变化则用上次搜索条件从第一页重新查询
     * @param useTaskPanel 是否使用 taskListPanelRef 的高度（否则用 contentWrapperRef 高度减去偏移量）
     * @returns 是否发生了 pagesize 变化
     */
    const recalcPagesizeAndSearch = (useTaskPanel = false) => {
      let panelHeight = 0;
      if (useTaskPanel) {
        const el = taskListPanelRef.value?.$el;
        if (el) {
          panelHeight = el.clientHeight;
        }
      } else {
        // 使用 contentWrapperRef 高度减去空状态区域多出的偏移量
        if (contentWrapperRef.value) {
          panelHeight = contentWrapperRef.value.clientHeight - EMPTY_STATE_HEIGHT_OFFSET;
        }
      }
      if (panelHeight <= 0) return false;
      const newPagesize = calcPagesize(panelHeight);
      if (newPagesize !== computedPagesize.value) {
        computedPagesize.value = newPagesize;
        // pagesize 变化时，如果已有搜索条件，从第一页重新查询
        if (hasSearched.value) {
          fetchTaskList(lastSearchParams.value);
        }
        return true;
      }
      return false;
    };

    onMounted(async () => {
      // 页面挂载时检查功能开关/权限，无权限则跳转
      const isExternal = store.isExternal;
      const hasPermission = isFeatureToggleOn('tgpa_task', [String(store.bkBizId), String(store.spaceUid)]);
      const externalMenu = store.externalMenu as string[];
      const hasExternalPermission = isExternal && (externalMenu || []).includes('client-log-search');
      // 灰度开关关闭 或 外部版无权限 则跳转
      if (!hasPermission || (isExternal && !hasExternalPermission)) {
        const targetRoute = isExternal
          ? getExternalDefaultRoute((externalMenu || []).filter((m: string) => m !== 'client-log-search'))
          : 'retrieve';
        router.replace({
          name: targetRoute,
          query: {
            spaceUid: String(store.spaceUid),
            bizId: String(store.bkBizId),
          },
        });
        return;
      }

      const initialSpaceActive = await getIndexSetId();
      if (isComponentDestroyed.value) return;
      if (initialSpaceActive) checkDownloadPermission();

      // 使用 ResizeObserver 监听 content-wrapper 高度变化
      if (contentWrapperRef.value) {
        resizeObserver = new ResizeObserver(() => {
          if (isComponentDestroyed.value) return;
          if (resizeTimer) clearTimeout(resizeTimer);
          resizeTimer = window.setTimeout(() => {
            if (!isEmptyState.value && hasSearched.value) {
              recalcPagesizeAndSearch(true);
            } else if (isEmptyState.value) {
              recalcPagesizeAndSearch(false);
            }
          }, 300);
        });
        resizeObserver.observe(contentWrapperRef.value);
      }

      recalcPagesizeAndSearch(false);
      if (initialSpaceActive) searchBarRef.value?.reSearch(false);
    });

    onUnmounted(() => {
      isComponentDestroyed.value = true;
      stopPolling();
      window.clearTimeout(resizeTimer);
      if (resizeObserver) {
        resizeObserver.disconnect();
        resizeObserver = null;
      }
    });

    /** 渲染空状态 */
    const renderEmptyState = () => (
      <div class='empty-state-overlay'>
        <log-illustrated-exception type='empty'>
          <div class='empty-state-content'>
            <div class='empty-state-title'>{t('检索无数据')}</div>
            <div class='empty-state-subtitle'>{t('未找到匹配的用户或任务')}</div>
            <div class='empty-state-tips'>
              <div>1. {t('请检查任务ID和用户ID是否输入错误')}</div>
              <div>2. {t('平台默认保存 90 天的任务记录，请检查 ID 是否过期')}</div>
              <div>
                3. {t('若检查均无问题，请联系')}
                <a
                  class='bk-helper-link'
                  href='wxwork://message/?username=BK助手'
                >
                  {t('蓝鲸助手')}
                </a>
              </div>
            </div>
          </div>
        </log-illustrated-exception>
      </div>
    );

    /** 渲染内容区域 */
    const renderContent = () => [
      <UserInfoCard
        userInfo={selectedLogItem.value}
        userReportStats={userReportStats.value}
        taskList={taskList.value}
        timezone={lastSearchParams.value.timezone}
        collapsed={isUserInfoCollapsed.value}
      />,
      <div class='task-content-area'>
        {/* 左侧：任务列表 */}
        <TaskListPanel
          ref={taskListPanelRef}
          collapsed={isTaskListCollapsed.value}
          taskList={taskList.value}
          hasMore={hasMore.value}
          isLoading={isTaskListLoading.value}
          selectedLogItem={selectedLogItem.value}
          activeSource={taskSource.value}
          selectedItems={selectedTaskItems.value}
          timezone={lastSearchParams.value.timezone}
          isTaskSelected={isTaskSelected}
          onToggle={handleToggleTaskList}
          onLogItemSelect={handleLogItemSelect}
          onLoadMore={handleLoadMore}
          onSourceChange={handleSourceChange}
          onSelectionChange={handleTaskSelectionChange}
          onSelectAllCollected={handleSelectAllCollected}
          onClearSelection={clearBatchSelection}
          onRemoveSelected={(item: LogItem) => handleTaskSelectionChange(item, false)}
          onDownloadSelected={handleOpenBatchDownloadDialog}
        />
        {/* 右侧：日志详情 */}
        <LogDetailPanel
          isTaskListCollapsed={isTaskListCollapsed.value}
          selectedLogItem={selectedLogItem.value}
          indexSetId={indexSetId.value}
          timezone={lastSearchParams.value.timezone}
          isAllowedDownload={isAllowedDownload.value}
          initialUrlState={initialUrlState}
          searchTimeRange={lastSearchParams.value.timeRange}
          hideCollectButton={taskSource.value !== '' && taskList.value.length === 0}
          onExpand={handleExpandTaskList}
          onCollect={handleCollectNow}
          onUrlSync={handleUrlSync}
          onScrollStateChange={handleScrollStateChange}
        />
      </div>,
    ];

    return () => (
      <div class='client-log-search-root'>
        {/* 搜索区域 */}
        <SearchBar
          ref={searchBarRef}
          initialUrlState={initialUrlState}
          loading={isPanelLoading.value}
          onSearch={handleSearch}
        />

        {/* 用户信息展示区域 + 任务内容区域 */}
        <div
          ref={contentWrapperRef}
          class={['content-wrapper', { 'is-pending': isContentPending.value }]}
          aria-busy={isContentPending.value}
        >
          {isEmptyState.value ? (!isContentPending.value && renderEmptyState()) : renderContent()}
          {contentSkeleton.visible.value && <ClientLogLoadingSkeleton leaving={contentSkeleton.leaving.value} />}
        </div>
        <BatchDownloadDialog
          visible={isBatchDownloadDialogVisible.value}
          selectedItems={selectedTaskItems.value}
          timezone={lastSearchParams.value.timezone}
          onClose={() => (isBatchDownloadDialogVisible.value = false)}
          onConfirm={handleConfirmBatchDownload}
        />
      </div>
    );
  },
});
