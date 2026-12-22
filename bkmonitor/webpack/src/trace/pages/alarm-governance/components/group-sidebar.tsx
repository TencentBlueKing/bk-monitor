/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import ActionMenu from './action-menu';
import PriorityBadge from './priority-badge';
import SearchInput from './search-input';
import EmptyStatus from '@/components/empty-status/empty-status';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { RuleGroup, Workflow } from '../typings';

import './group-sidebar.scss';

/** 本地存储中侧栏折叠状态的键名 */
const storageKey = 'bk-monitor-alarm-governance-collapsed';
/**
 * 读取本地存储中的侧栏折叠状态
 * @description 仅存储值为 '1' 时视为折叠；访问存储失败时回退为展开状态
 * @returns {boolean} 是否处于折叠状态
 */
function isCollapsed() {
  try {
    return localStorage.getItem(storageKey) === '1';
  } catch {
    return false;
  }
}

export default defineComponent({
  name: 'GovernanceGroupSidebar',
  props: {
    /** 页面工作流对象，必传；用于判断忙碌状态、页面导航与删除规则组 */
    flow: { type: Object as PropType<Workflow>, required: true },
  },
  emits: {
    /** 选中的规则组标识，0 表示全部规则组 */
    select: (_id: number) => true,
  },
  setup() {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 告警治理状态仓库，提供规则组、规则、筛选与权限信息 */
    const store = useGovernanceStore();
    /** 自定义规则组的搜索关键词 */
    const keyword = shallowRef('');
    /** 侧栏折叠状态，初值取自本地存储 */
    const collapsed = shallowRef(isCollapsed());
    /** 默认规则组，接口未提供默认组标识时不存在 */
    const defaults = computed(() => store.data.groups.find(group => group.isDefault));
    /** 按关键词过滤的自定义规则组列表，不含默认组；名称匹配不区分大小写 */
    const groups = computed(() =>
      store.data.groups.filter(
        group => !group.isDefault && group.name.toLowerCase().includes(keyword.value.trim().toLowerCase())
      )
    );
    /** 按规则组标识统计的组内规则总数，不受右侧列表筛选影响 */
    const counts = computed(() => {
      // 侧栏展示组内规则总数，右侧的关键词、处理方式及状态筛选只影响列表结果。
      const map = new Map<number, number>();
      for (const rule of store.data.rules) map.set(rule.groupId, (map.get(rule.groupId) ?? 0) + 1);
      return map;
    });
    /**
     * 切换侧栏折叠状态并尝试持久化
     * @description 存储写入失败时忽略异常，仅保留当次页面的折叠状态
     */
    function toggle() {
      collapsed.value = !collapsed.value;
      try {
        localStorage.setItem(storageKey, collapsed.value ? '1' : '0');
      } catch {
        // 受限存储环境下仅保留当次页面状态。
      }
    }
    return { t, store, keyword, collapsed, groups, defaults, counts, toggle };
  },
  render() {
    const { t, flow, store, defaults, counts } = this;
    /**
     * 渲染单个自定义规则组行
     * @description 可编辑且流程空闲时额外渲染编辑与删除操作菜单
     * @param {RuleGroup} group - 待渲染的自定义规则组
     * @returns {VNode} 规则组行节点
     */
    const renderGroup = (group: RuleGroup) => {
      /** 当前组是否可编辑且流程空闲，决定是否展示组级操作菜单 */
      const editable = store.editable(group) && !flow.busy.value;
      return (
        <div
          key={group.id}
          class={['ag-side-row', { selected: store.filter.group === group.id }]}
        >
          <button
            class='ag-side-item'
            type='button'
            onClick={() => this.$emit('select', group.id)}
          >
            <PriorityBadge value={group.priority} />
            <span
              class='ag-side-group-name'
              v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
            >
              {group.name}
            </span>
            <span class='ag-count'>{counts.get(group.id) ?? 0}</span>
          </button>
          {editable && (
            <ActionMenu
              class='ag-group-menu'
              items={[
                {
                  label: t('编辑'),
                  icon: 'icon-mc-edit',
                  select: () => flow.navigate('alarm-governance-edit', group.id),
                },
                { label: t('删除'), icon: 'icon-mc-delete-line', select: () => flow.removeGroup(group) },
              ]}
              placement='bottom-end'
            >
              {{
                default: ({ expanded, toggle }) => (
                  <button
                    v-tippy={{ content: t('更多操作'), theme: 'dark', onShow: () => !expanded }}
                    aria-expanded={expanded}
                    aria-label={t('更多操作')}
                    type='button'
                    onClick={toggle}
                  >
                    <i class='icon-monitor icon-mc-more ag-side-more-icon' />
                  </button>
                ),
              }}
            </ActionMenu>
          )}
        </div>
      );
    };
    return (
      <aside class={['ag-side', { 'is-collapsed': this.collapsed }]}>
        {!this.collapsed && (
          <>
            <span
              class='ag-side-title'
              aria-level={3}
              role='heading'
            >
              {t('规则组')}
            </span>
            <button
              class={['ag-side-item', { selected: !store.filter.group }]}
              type='button'
              onClick={() => this.$emit('select', 0)}
            >
              <i
                class='icon-monitor icon-all ag-side-all-icon'
                aria-hidden='true'
              />
              {t('全部规则组')}
              <span class='ag-count'>{store.loading ? '--' : store.data.rules.length}</span>
            </button>
            <div v-tippy={{ content: t('当前接口未提供默认规则组标识'), theme: 'dark', onShow: () => !defaults }}>
              <button
                class={['ag-side-item', { selected: store.filter.group === defaults?.id }]}
                disabled={!defaults}
                type='button'
                onClick={() => this.$emit('select', defaults.id)}
              >
                <i
                  class='icon-monitor icon-FileFold-Open ag-side-folder-icon'
                  aria-hidden='true'
                />
                {t('默认规则组')}
                <span class='ag-count'>{defaults ? (counts.get(defaults.id) ?? 0) : '--'}</span>
              </button>
            </div>
            <div class='ag-side-tools'>
              <span
                class='ag-side-add-tip'
                v-tippy={{ content: t('新建规则组'), theme: 'dark', trigger: 'mouseenter focusin' }}
              >
                <Button
                  aria-label={t('新建规则组')}
                  disabled={!store.access.manage || !store.supportsR2 || flow.busy.value}
                  theme='primary'
                  onClick={() => flow.navigate('alarm-governance-add')}
                >
                  <i
                    class='icon-monitor icon-mc-add ag-side-add-icon'
                    aria-hidden='true'
                  />
                </Button>
              </span>
              <SearchInput
                placeholder={t('搜索自定义规则组')}
                value={this.keyword}
                onChange={v => {
                  this.keyword = v;
                }}
              />
            </div>
            <div class='ag-side-heading'>
              <span>{t('优先级')}</span>
              <span>{t('规则组名')}</span>
              <span class='ag-count'>{t('规则数')}</span>
            </div>
            <div class='ag-side-list'>
              {store.loading ? (
                Array.from({ length: 6 }, (_, i) => (
                  <TraceCellSkeleton
                    key={i}
                    field='name'
                    index={i}
                  />
                ))
              ) : this.groups.length ? (
                this.groups.map(renderGroup)
              ) : (
                <EmptyStatus
                  showOperation={false}
                  type={this.keyword ? 'search-empty' : 'empty'}
                />
              )}
            </div>
          </>
        )}
        <button
          class='ag-collapse'
          v-tippy={{ content: this.collapsed ? t('展开规则组') : t('收起规则组'), theme: 'dark', placement: 'right' }}
          aria-expanded={!this.collapsed}
          aria-label={this.collapsed ? t('展开规则组') : t('收起规则组')}
          type='button'
          onClick={this.toggle}
        >
          <i class={['icon-monitor', this.collapsed ? 'icon-arrow-right' : 'icon-arrow-left']} />
        </button>
      </aside>
    );
  },
});
