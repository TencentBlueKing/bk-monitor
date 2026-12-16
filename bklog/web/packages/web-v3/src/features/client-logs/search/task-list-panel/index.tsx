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

import ItemSkeleton from '@/app/skeleton/item-skeleton';
import EmptyStatus from '@/shared/ui/empty-status/index';
import LoadingIcon from '@/shared/ui/loading/status-icon';

import { Checkbox as TCheckbox } from 'tdesign-vue-next';

import { defineComponent, ref, watch, type PropType } from 'vue';

import TaskSelectionInfo from './selection-info';
import type { LogItem, ProcessStatus } from '../types';
import { t } from '@/shared/composables/use-locale';

import './index.scss';

/** 面板展开宽度 */
const EXPANDED_WIDTH = 360;

export default defineComponent({
  name: 'TaskListPanel',
  props: {
    /** 外部控制的收起状态，用于从父组件展开 */
    collapsed: {
      type: Boolean,
      default: false,
    },
    /** 任务列表数据 */
    taskList: {
      type: Array as () => LogItem[],
      default: () => [],
    },
    /** 是否还有更多数据 */
    hasMore: {
      type: Boolean,
      default: true,
    },
    /** 是否正在加载 */
    isLoading: {
      type: Boolean,
      default: false,
    },
    /** 当前选中的日志条目 */
    selectedLogItem: {
      type: Object as () => LogItem | null,
      default: null,
    },
    /** 当前选中的任务来源 */
    activeSource: {
      type: String,
      default: '',
    },
    /** 当前批量选中的任务 */
    selectedItems: {
      type: Array as () => LogItem[],
      default: () => [],
    },
    /** 搜索使用的时区，传给已选任务浮层 */
    timezone: {
      type: String,
      default: '',
    },
    /** 使用页面层的稳定标识判断卡片是否已勾选 */
    isTaskSelected: {
      type: Function as PropType<(item: LogItem) => boolean>,
      default: () => false,
    },
  },
  emits: [
    'log-item-select',
    'toggle',
    'load-more',
    'source-change',
    'selection-change',
    'select-all-collected',
    'clear-selection',
    'remove-selected',
    'download-selected',
  , "loadMore", "logItemSelect", "sourceChange", "selectAllCollected", "clearSelection", "removeSelected", "downloadSelected", "selectionChange"],
  setup(props: { collapsed: any; isLoading: any; hasMore: any; selectedLogItem: LogItem; activeSource: string; selectedItems: string|any[]|undefined; timezone: string|undefined; taskList: any[]; isTaskSelected: (arg0: any) => any; }, { emit, expose }: unknown) {
    /** 是否收起 */
    const isCollapsed = ref(false);

    /** 滚动容器引用 */
    const scrollContainerRef = ref<HTMLElement | null>(null);

    /** 重置滚动位置到顶部，供父组件在重新查询时调用 */
    const resetScroll = () => {
      scrollContainerRef.value?.scrollTo({
        top: 0,
        behavior: 'auto',
      });
    };

    // 暴露 resetScroll 方法供父组件调用
    expose({ resetScroll });

    /** 监听外部 collapsed 变化，同步内部状态 */
    watch(
      () => props.collapsed,
      val => {
        isCollapsed.value = val;
      },
    );

    /**
     * 切换收起/展开
     */
    const handleToggle = () => {
      isCollapsed.value = !isCollapsed.value;
      emit('toggle', isCollapsed.value);
    };

    /**
     * 隐藏滚动区域内的 overflow-tips tooltip，
     * 防止滚动后 tooltip 不消失并随滚动偏移
     */
    const hideOverflowTips = () => {
      scrollContainerRef.value?.querySelectorAll('.task-title, .task-id, .task-checkbox-wrapper').forEach((el: any) => {
        if (el._tippy) {
          el._tippy.hide();
        }
      });
    };

    /**
     * 触底加载检测
     */
    const handleScroll = (e: Event) => {
      hideOverflowTips();
      const el = e.target as HTMLElement;
      if (el.scrollTop + el.clientHeight + 50 >= el.scrollHeight) {
        if (!props.isLoading && props.hasMore) {
          emit('load-more');
        }
      }
    };

    /**
     * 点击日志条目
     */
    const handleLogItemSelect = (item: LogItem) => {
      if (item === props.selectedLogItem) return;
      emit('log-item-select', item);
    };

    /**
     * 将任务处理状态映射为采集状态
     */
    const mapToCollectionStatus = (status: ProcessStatus | null): string => {
      const statusMap: Record<ProcessStatus, string> = {
        init: 'uncollected',
        pending: 'uncollected',
        running: 'collecting',
        success: 'collected',
        failed: 'failed',
      };
      return status ? statusMap[status] : 'uncollected';
    };

    /** 采集状态对应的显示文本 */
    const mapToCollectionStatusText = (status: ProcessStatus | null): string => {
      const statusMap: Record<ProcessStatus, string> = {
        init: '未采集',
        pending: '未采集',
        running: '采集中',
        success: '已采集',
        failed: '采集失败',
      };
      return status ? statusMap[status] : '未采集';
    };

    const handleTabChange = (source: string) => {
      if (props.activeSource === source) return;
      emit('source-change', source);
    };

    /** 非已采集任务的勾选提示 */
    const getSelectionDisabledTooltip = (status: ProcessStatus | null) => {
      if (status === 'running') return t('采集中，无法选择');
      if (status === 'failed') return t('采集失败，无法选择');
      return t('未采集，无法选择');
    };

    return () => {
      const tabIndex = props.activeSource === '' ? 0 : props.activeSource === 'report' ? 1 : 2;

      return (
        <div
          class={['client-log-card', 'task-list-panel', { 'is-collapsed': isCollapsed.value }]}
          style={{ width: `${isCollapsed.value ? 0 : EXPANDED_WIDTH}px` }}
        >
          {/* 标题栏：收起箭头 + 标题 */}
          <div
            class='panel-header'
            onClick={handleToggle}
          >
            <i class='bklog-icon bklog-collapse'></i>
            <span class='panel-title'>{t('任务列表')}</span>
          </div>

          {props.selectedItems.length > 0 && (
            <TaskSelectionInfo
              selectedItems={props.selectedItems}
              timezone={props.timezone}
              onSelectAll={() => emit('select-all-collected')}
              onClear={() => emit('clear-selection')}
              onRemove={(item: LogItem) => emit('remove-selected', item)}
              onDownload={() => emit('download-selected')}
            />
          )}

          {/* 选项卡：全部 / 用户上报 / 主动采集 */}
          <div class='task-source-tabs'>
            <div
              class='tab-slider'
              style={{ transform: `translateX(${tabIndex * 100}%)` }}
            ></div>
            <div
              class={[
                'tab-item',
                { active: props.activeSource === '', 'hide-divider': tabIndex === 0 || tabIndex === 1 },
              ]}
              onClick={() => handleTabChange('')}
            >
              {t('全部')}
            </div>
            <div
              class={[
                'tab-item',
                { active: props.activeSource === 'report', 'hide-divider': tabIndex === 1 || tabIndex === 2 },
              ]}
              onClick={() => handleTabChange('report')}
            >
              {t('用户上报')}
            </div>
            <div
              class={['tab-item', { active: props.activeSource === 'task' }]}
              onClick={() => handleTabChange('task')}
            >
              {t('主动采集')}
            </div>
          </div>

          {/* 日志条目列表 */}
          <div
            class='task-list'
            ref={scrollContainerRef}
            onScroll={handleScroll}
          >
            {props.taskList.map((item: LogItem) => (
              <div
                key={item.selectionKey}
                class={['task-item', { active: props.selectedLogItem === item }]}
                onClick={() => handleLogItemSelect(item)}
              >
                <span
                  class='task-checkbox-wrapper'
                  v-log-tooltip={{
                    content: getSelectionDisabledTooltip(item.process_status),
                    disabled: item.process_status === 'success',
                  }}
                  onClick={(event: MouseEvent) => event.stopPropagation()}
                >
                  <TCheckbox
                    aria-label={t('选择任务')}
                    disabled={item.process_status !== 'success'}
                    checked={props.isTaskSelected(item)}
                    onChange={(checked: boolean) => emit('selection-change', item, checked)}
                  />
                </span>
                <div class='task-item-content'>
                  {/* 第一行：时间 + 状态标签 */}
                  <div class='task-header'>
                    <span class='task-time'>{item.report_time ?? item.processed_at}</span>
                    <span class={`task-status ${mapToCollectionStatus(item.process_status)}`}>
                      {item.process_status === 'running' ? <LoadingIcon variant='segments' size={14} /> : <i class='status-dot'></i>}
                      {t(mapToCollectionStatusText(item.process_status))}
                    </span>
                  </div>

                  {/* 第二行：文件名 + openid */}
                  <div class='task-title-row'>
                    <span
                      class='task-title'
                      v-log-overflow-tips
                    >
                      {item.file_name}
                    </span>
                    {item.openid && (
                      <span
                        class='task-id'
                        v-log-overflow-tips
                      >
                        {item.openid}
                      </span>
                    )}
                  </div>
                </div>
              </div>
            ))}
            {props.taskList.length === 0 && (props.isLoading ? (
              <div class='task-list-skeleton' role='status' aria-label={t('加载中')}>
                {[0, 1, 2].map(index => (
                  <div key={index} class='task-item task-item-skeleton' aria-hidden='true'>
                    <ItemSkeleton rows={2} columns={1} type='list' gap='8px' rowHeight='14px' widths={['48%', '80%']} />
                  </div>
                ))}
              </div>
            ) : (
              <div class='task-list-empty'>
                <EmptyStatus emptyType='empty' />
              </div>
            ))}
            {props.taskList.length > 0 && props.isLoading && props.hasMore && (
              <div class='task-list-loading'>
                <span class='bklog-loading-mark' role='status' aria-label={t('加载中')} />
              </div>
            )}
          </div>
        </div>
      );
    };
  },
});
