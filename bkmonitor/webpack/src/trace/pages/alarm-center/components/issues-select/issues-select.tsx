/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { type PropType, computed, defineComponent, onScopeDispose, shallowRef, watch } from 'vue';

import { Select } from 'bkui-vue';
import dayjs from 'dayjs';
import { debounce } from 'lodash';
import { useI18n } from 'vue-i18n';

import { issueSearch } from 'monitor-api/modules/issue';
import { getReceiver } from 'monitor-api/modules/notice_group';

import userGroupIcon from '@/static/img/issues/user-group.svg';

import { ISSUES_STATUS_MAP, IssueStatusEnum } from '../../alarm-issues/constant';

import type { IssueItem, IssueSearchParams, IssueSearchResponse } from '../../alarm-issues/typing';
import type { CommonCondition } from '../../typings';

import './issues-select.scss';

/** 每页加载数量 */
const PAGE_SIZE = 20;

/** 超时通知提醒人项 */
export interface IssueRemindReceiver {
  /** 提醒人类型：用户 / 用户组 */
  type: 'group' | 'user';
  /** 提醒人 ID（用户组为数字 ID） */
  id: number | string;
  /** 提醒人展示名称，后端返回时优先使用 */
  display_name?: string;
}

/** 选择模块使用的 Issue 列表项（在 IssueItem 基础上补充跟进相关字段） */
export interface IssueSelectItem extends IssueItem {
  /** 预期解决时间（Unix 秒），null 表示未设置 */
  expected_resolve_time?: null | number;
  /** 是否已逾期 */
  is_overdue?: boolean;
  /** 超时通知提醒人 */
  remind_receivers?: IssueRemindReceiver[];
}

export default defineComponent({
  name: 'IssuesSelect',
  props: {
    /** 选中的 Issue ID */
    modelValue: {
      type: String,
      default: '',
    },
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 已关联的 Issue ID 列表，命中项置灰不可选 */
    relatedIssueIds: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 是否禁用 */
    disabled: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    'update:modelValue': (_val: string) => typeof _val === 'string',
    change: (_val: IssueSelectItem | null) => _val === null || typeof _val === 'object',
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 候选 Issue 列表 */
    const list = shallowRef<IssueSelectItem[]>([]);
    /** 首次加载 / 搜索加载态 */
    const loading = shallowRef(false);
    /** 滚动加载态 */
    const scrollLoading = shallowRef(false);
    /** 是否还有更多数据 */
    const hasMore = shallowRef(true);
    /** 当前页码 */
    const page = shallowRef(1);
    /** 当前搜索关键词 */
    const keyword = shallowRef('');
    /** 读取失败提示（读失败需如实提示，不得静默渲染为无数据） */
    const loadError = shallowRef('');
    /** 校验错误提示 */
    const errMsg = shallowRef('');
    /** 下拉面板是否展开 */
    const isToggle = shallowRef(false);
    /** 当前选中的 Issue */
    const selected = shallowRef<IssueSelectItem | null>(null);
    /** 已加载 Issue 映射表，用于回显选中项与回传完整对象 */
    const issueMap = new Map<string, IssueSelectItem>();
    /** 用户组名称映射表，用于提醒人名称兜底 */
    const groupNameMap = shallowRef(new Map<string, string>());
    /** 用户组名称是否已请求 */
    const groupLoaded = shallowRef(false);
    /** 请求序号，用于丢弃过期响应 */
    let requestId = 0;

    /** 已关联 Issue ID 集合 */
    const relatedIdSet = computed(() => new Set(props.relatedIssueIds.map(id => String(id))));

    /** 无数据时的展示文案 */
    const noDataText = computed(() => {
      if (loading.value) return t('加载中...');
      if (loadError.value) return loadError.value;
      return t('无数据');
    });

    /** 选中项状态文案 */
    const selectedStatusText = computed(() => {
      const item = selected.value;
      if (!item) return '';
      return getStatusText(item);
    });

    /** 选中项负责人列表 */
    const assigneeList = computed(() => selected.value?.assignee || []);

    /** 选中项预期解决时间文案 */
    const expectedResolveTimeText = computed(() => {
      const timestamp = selected.value?.expected_resolve_time;
      if (!timestamp) return t('未设置');
      return dayjs.tz(timestamp * 1000, window.timezone).format('YYYY-MM-DD HH:mm ZZ');
    });

    /** 选中项是否已超时：仅未解决 / 待审核状态展示，已解决与已归档不展示 */
    const isOverdue = computed(() => {
      const item = selected.value;
      if (!item?.is_overdue) return false;
      return item.status !== IssueStatusEnum.RESOLVED && item.status !== IssueStatusEnum.ARCHIVED;
    });

    /** 选中项超时通知提醒人展示列表 */
    const remindReceiverList = computed(() => {
      return (selected.value?.remind_receivers || []).map(item => ({
        key: `${item.type}-${item.id}`,
        type: item.type,
        name:
          item.display_name ||
          (item.type === 'group' ? groupNameMap.value.get(String(item.id)) : '') ||
          String(item.id),
      }));
    });

    /** 选中项提示文案：已解决 / 已归档不重开，其余仅关联 */
    const tipText = computed(() => {
      const status = selected.value?.status;
      if (!status) return '';
      if (status === IssueStatusEnum.RESOLVED || status === IssueStatusEnum.ARCHIVED) {
        return t('关联后不会重新打开此 Issue。');
      }
      return t('仅关联告警，保留 Issue 原有配置。');
    });

    /**
     * @description 获取 Issue 状态展示文案
     * @param {IssueSelectItem} item - Issue 列表项
     * @returns {string} 状态文案
     */
    function getStatusText(item: IssueSelectItem) {
      return item.status_display || ISSUES_STATUS_MAP[item.status]?.alias || '--';
    }

    /**
     * @description 判断 Issue 是否已关联当前告警
     * @param {IssueSelectItem} item - Issue 列表项
     * @returns {boolean} 是否已关联
     */
    function isRelated(item: IssueSelectItem) {
      return relatedIdSet.value.has(String(item.id));
    }

    /**
     * @description 加载用户组名称，用于提醒人名称兜底；失败时降级展示 ID
     * @returns {void}
     */
    function loadReceiverGroup() {
      if (groupLoaded.value) return;
      groupLoaded.value = true;
      getReceiver()
        .then((data: Array<{ id: string; children?: Array<Record<string, unknown>> }>) => {
          const children = data?.find(item => item.id === 'group')?.children || [];
          const map = new Map<string, string>();
          for (const item of children) {
            const name = (item.display_name || item.name) as string;
            map.set(String(item.id), name || String(item.id));
          }
          groupNameMap.value = map;
        })
        .catch(() => {
          // 允许下次展开时重试
          groupLoaded.value = false;
        });
    }

    /**
     * @description 查询候选 Issue 列表
     * @param {boolean} isLoadMore - 是否滚动加载更多
     * @returns {Promise<void>} 无返回值
     */
    async function fetchList(isLoadMore = false) {
      if (!props.bizId) return;
      if (isLoadMore) {
        if (loading.value || scrollLoading.value || !hasMore.value) return;
        scrollLoading.value = true;
        page.value += 1;
      } else {
        loading.value = true;
        list.value = [];
        page.value = 1;
        loadError.value = '';
      }

      const current = ++requestId;
      try {
        const conditions: CommonCondition[] = keyword.value
          ? [{ key: 'name', method: 'include', value: [keyword.value] }]
          : [];
        const res = await issueSearch<Partial<IssueSearchParams>, IssueSearchResponse>(
          {
            bk_biz_ids: [Number(props.bizId)],
            conditions,
            page: page.value,
            page_size: PAGE_SIZE,
            show_aggs: false,
            show_dsl: false,
            show_trend: false,
          },
          { needMessage: false }
        );
        if (current !== requestId) return;
        const issues = (res?.issues || []) as IssueSelectItem[];
        for (const item of issues) {
          issueMap.set(String(item.id), item);
        }
        list.value = isLoadMore ? [...list.value, ...issues] : issues;
        // 本页无数据时不再继续加载，避免后端 total 与返回条数不一致时重复触底请求
        hasMore.value = list.value.length < (res?.total ?? issues.length) && issues.length > 0;
      } catch {
        if (current !== requestId) return;
        loadError.value = t('加载失败');
        if (isLoadMore) page.value -= 1;
      } finally {
        if (current === requestId) {
          loading.value = false;
          scrollLoading.value = false;
        }
      }
    }

    /**
     * @description 搜索关键词变化，仅在下拉面板展开时请求
     * @param {string} val - 搜索关键词
     * @returns {void}
     */
    function handleSearch(val: string) {
      keyword.value = val;
      if (isToggle.value) {
        fetchList(false);
      }
    }

    /** 搜索输入防抖处理（300ms），避免频繁触发接口请求 */
    const handleSearchDebounce = debounce(handleSearch, 300);

    /**
     * @description 下拉面板展开 / 收起
     * @param {boolean} val - 是否展开
     * @returns {void}
     */
    function handleToggle(val: boolean) {
      isToggle.value = val;
      if (val) {
        errMsg.value = '';
        fetchList(false);
        loadReceiverGroup();
      } else {
        // 收起时取消防抖并清空关键词，避免重新展开仍按上次搜索词请求
        handleSearchDebounce.cancel();
        keyword.value = '';
      }
    }

    /**
     * @description 滚动到底部加载更多
     * @returns {void}
     */
    function handleScrollEnd() {
      fetchList(true);
    }

    /**
     * @description 选中项变化，回传 Issue ID 与完整对象
     * @param {string} val - 选中的 Issue ID
     * @returns {void}
     */
    function handleChange(val: string) {
      const id = val ? String(val) : '';
      const item = id ? issueMap.get(id) || null : null;
      selected.value = item;
      errMsg.value = '';
      emit('update:modelValue', id);
      emit('change', item);
    }

    /**
     * @description 校验是否已选择 Issue
     * @returns {boolean} 是否校验通过
     */
    function validate() {
      errMsg.value = props.modelValue ? '' : t('请选择 Issue');
      return !errMsg.value;
    }

    // 外部受控值变化时同步选中项
    watch(
      () => props.modelValue,
      val => {
        const id = val ? String(val) : '';
        if (!id) {
          selected.value = null;
          return;
        }
        if (selected.value && String(selected.value.id) === id) return;
        selected.value = issueMap.get(id) || null;
      },
      { immediate: true }
    );

    // 业务切换时重置候选数据与选中项
    watch(
      () => props.bizId,
      () => {
        requestId += 1;
        issueMap.clear();
        list.value = [];
        selected.value = null;
        hasMore.value = true;
        page.value = 1;
        keyword.value = '';
        loadError.value = '';
        loading.value = false;
        scrollLoading.value = false;
        errMsg.value = '';
        // 同步通知父组件清空，避免受控值与内部状态、validate() 结果不一致
        if (props.modelValue) {
          emit('update:modelValue', '');
          emit('change', null);
        }
      }
    );

    onScopeDispose(() => {
      requestId += 1;
      handleSearchDebounce.cancel();
    });

    return {
      t,
      list,
      loading,
      scrollLoading,
      errMsg,
      selected,
      noDataText,
      selectedStatusText,
      assigneeList,
      expectedResolveTimeText,
      isOverdue,
      remindReceiverList,
      tipText,
      getStatusText,
      isRelated,
      handleToggle,
      handleScrollEnd,
      handleSearchDebounce,
      handleChange,
      validate,
    };
  },
  render() {
    return (
      <div class='issues-select'>
        <div class='issues-select-title'>
          <span class='issues-select-title-text'>{this.t('选择 Issue')}</span>
        </div>
        <div class={['issues-select-content', { 'is-error': this.errMsg }]}>
          <Select
            class='issues-select-selector'
            popoverOptions={{
              extCls: 'issues-select-popover',
            }}
            modelValue={this.modelValue}
            filterable
            filterOption={() => true}
            loading={this.loading}
            scrollLoading={this.scrollLoading}
            noDataText={this.noDataText}
            placeholder={this.t('请选择 Issue')}
            disabled={this.disabled}
            onToggle={this.handleToggle}
            onScroll-end={this.handleScrollEnd}
            onSearch-change={this.handleSearchDebounce}
            onUpdate:modelValue={this.handleChange}
          >
            {this.list.map(item => {
              const related = this.isRelated(item);
              return (
                <Select.Option
                  id={String(item.id)}
                  key={String(item.id)}
                  name={item.name}
                  disabled={related}
                >
                  <span class={['issues-select-option', { 'is-related': related }]}>
                    <span
                      class='issues-select-option-name'
                      title={item.name}
                    >
                      {item.name}
                    </span>
                    <span class='issues-select-option-status'>
                      · {related ? this.t('已关联') : this.getStatusText(item)}
                    </span>
                  </span>
                </Select.Option>
              );
            })}
          </Select>
          {this.errMsg ? <span class='issues-select-error'>{this.errMsg}</span> : undefined}
        </div>
        {this.selected ? (
          <div class='issues-select-detail'>
            <div class='issues-select-detail-item'>
              <span class='issues-select-detail-label'>{this.t('状态')}</span>
              <span class='issues-select-detail-value'>{this.selectedStatusText}</span>
            </div>
            <div class='issues-select-detail-item'>
              <span class='issues-select-detail-label'>{this.t('负责人')}</span>
              <span
                class='issues-select-detail-value'
                title={this.assigneeList.join('、')}
              >
                {this.assigneeList.length
                  ? this.assigneeList.map(name => (
                      <span
                        class='issues-select-tag'
                        key={name}
                      >
                        <span class='issues-select-tag-icon'>
                          <img
                            src={userGroupIcon}
                            width={20}
                            height={20}
                            alt=''
                          />
                        </span>
                        {name}
                      </span>
                    ))
                  : this.t('未指派')}
              </span>
            </div>
            <div class='issues-select-detail-item'>
              <span class='issues-select-detail-label'>{this.t('预期解决时间')}</span>
              <span class='issues-select-detail-value'>
                {this.expectedResolveTimeText}
                {this.isOverdue ? <span class='issues-select-overdue'>{this.t('已超时')}</span> : undefined}
              </span>
            </div>
            <div class='issues-select-detail-item'>
              <span class='issues-select-detail-label'>{this.t('超时通知提醒人')}</span>
              <span
                class='issues-select-detail-value'
                title={this.remindReceiverList.map(item => item.name).join('、')}
              >
                {this.remindReceiverList.length
                  ? this.remindReceiverList.map(item => (
                      <span
                        class='issues-select-tag'
                        key={item.key}
                      >
                        <span class='issues-select-tag-icon'>
                          <img
                            src={userGroupIcon}
                            width={20}
                            height={20}
                            alt=''
                          />
                        </span>
                        {item.name}
                      </span>
                    ))
                  : this.t('未设置')}
              </span>
            </div>
          </div>
        ) : undefined}
        {this.selected ? <div class='issues-select-tip'>{this.tipText}</div> : undefined}
      </div>
    );
  },
});
