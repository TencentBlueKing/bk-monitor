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

import type { Workflow } from '../hooks/use-workflow';
import type { RuleGroup } from '../typings';

const storageKey = 'bk-monitor-alarm-governance-collapsed';
function isCollapsed() {
  try {
    return localStorage.getItem(storageKey) === '1';
  } catch {
    return false;
  }
}

export default defineComponent({
  name: 'GovernanceGroupSidebar',
  props: { flow: { type: Object as PropType<Workflow>, required: true } },
  emits: { select: (_id: number) => true },
  setup() {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const keyword = shallowRef('');
    const collapsed = shallowRef(isCollapsed());
    const defaults = computed(() => store.data.groups.find(group => group.isDefault));
    const groups = computed(() =>
      store.data.groups.filter(
        group => !group.isDefault && group.name.toLowerCase().includes(keyword.value.trim().toLowerCase())
      )
    );
    const counts = computed(() => {
      // 侧栏展示组内规则总数，右侧的关键词、处理方式及状态筛选只影响列表结果。
      const map = new Map<number, number>();
      for (const rule of store.data.rules) map.set(rule.groupId, (map.get(rule.groupId) ?? 0) + 1);
      return map;
    });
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
    const renderGroup = (group: RuleGroup) => {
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
              class='ag-ellipsis'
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
                    <i class='icon-monitor icon-mc-more' />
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
            <h3>{t('规则组')}</h3>
            <button
              class={['ag-side-item', { selected: !store.filter.group }]}
              type='button'
              onClick={() => this.$emit('select', 0)}
            >
              <i class='ag-svg ag-all' />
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
                <i class='ag-svg ag-folder' />
                {t('默认规则组')}
                <span class='ag-count'>{defaults ? (counts.get(defaults.id) ?? 0) : '--'}</span>
              </button>
            </div>
            <div class='ag-side-tools'>
              <span
                class='ag-icon-tip'
                v-tippy={{ content: t('新建规则组'), theme: 'dark', trigger: 'mouseenter focusin' }}
              >
                <Button
                  aria-label={t('新建规则组')}
                  disabled={!store.access.manage || !store.supportsR2 || flow.busy.value}
                  theme='primary'
                  onClick={() => flow.navigate('alarm-governance-add')}
                >
                  <i
                    class='ag-svg ag-add'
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
