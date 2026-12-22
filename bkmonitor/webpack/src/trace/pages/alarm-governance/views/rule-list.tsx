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
import { type PropType, computed, defineComponent, shallowRef, watch } from 'vue';

import { Button, Select } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { BatchMenu } from '../components/batch-edit';
import GroupSidebar from '../components/group-sidebar';
import RuleTable from '../components/rule-table';
import SearchInput from '../components/search-input';
import { selectPopoverOptions, selectSlots } from '../components/select-options';
import { useGovernanceStore } from '../store/governance';
import { newRule } from '../transform';
import { matchesRule, modeNames, modes } from '../utils/rules';

import type { RowOperation, Rule, Workflow } from '../typings';

import './rule-list.scss';

export default defineComponent({
  name: 'GovernanceRuleList',
  props: {
    /** 编辑流程 hook 返回值，驱动抽屉、导航与提交 */
    flow: { type: Object as PropType<Workflow>, required: true },
  },
  setup(props) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 治理页面共享状态 store，提供数据源、权限、目录与筛选状态 */
    const store = useGovernanceStore();
    /** 当前勾选的规则 key 集合，可跨分组保留 */
    const selected = shallowRef<string[]>([]);
    /** 当前筛选的规则组，未指定分组时为空 */
    const group = computed(() => store.groupMap.get(store.filter.group));
    /** 按分组、处理方式、状态与关键词过滤后的规则行 */
    const rows = computed(() => {
      const { group: id, search, mode, status } = store.filter;
      const keyword = search.trim().toLowerCase();
      return store.data.rules.filter(rule => {
        if ((id && rule.groupId !== id) || (mode && !rule[mode]) || (status && rule.enabled !== (status === 'on')))
          return false;
        return matchesRule(rule, store.groupMap.get(rule.groupId)?.name, keyword, store);
      });
    });
    /** 已勾选且所属分组可编辑的规则行 */
    const checked = computed(() => {
      const keys = new Set(selected.value);
      return store.data.rules.filter(row => keys.has(row.key) && store.editable(store.groupMap.get(row.groupId)));
    });
    /** 已勾选但未出现在当前筛选结果中的规则条数 */
    const hiddenSelections = computed(() => {
      const visible = new Set(rows.value.map(row => row.key));
      return checked.value.filter(row => !visible.has(row.key)).length;
    });
    /** 当前分组或任一分组是否可编辑，决定新增入口可用性 */
    const hasEditable = computed(() =>
      group.value ? store.editable(group.value) : store.data.groups.some(item => store.editable(item))
    );
    /**
     * 局部更新筛选条件
     * @description 仅当入参不含 group 字段时清空勾选，避免误改被当前筛选隐藏的规则
     * @param {Partial<typeof store.filter>} value - 需要合并到 store.filter 的筛选字段
     */
    function filter(value: Partial<typeof store.filter>) {
      store.filter = { ...store.filter, ...value };
      // 左侧切换分组用于跨组选取。改变搜索、处理方式或状态时清空选择，避免把已过滤的规则一起改掉。
      if (!('group' in value)) selected.value = [];
    }
    /** 流程修订号或目录数据变化后清空勾选，避免保留已失效的行键 */
    watch([() => props.flow.revision.value, () => store.data], () => {
      selected.value = [];
    });
    /**
     * 处理表格行操作
     * @description 所属分组不可编辑时直接忽略；仅处理编辑、启停与删除，其余行操作类型不作响应
     * @param {RowOperation} action - 行操作类型
     * @param {Rule} row - 被操作的规则行
     */
    function operate(action: RowOperation, row: Rule) {
      if (!store.editable(store.groupMap.get(row.groupId))) return;
      if (action === 'edit') props.flow.openEditor(row);
      if (action === 'toggle' || action === 'remove') void props.flow.confirmRow(action, row);
    }
    return { t, store, group, rows, selected, checked, hiddenSelections, hasEditable, filter, operate };
  },
  render() {
    const { t, flow, store } = this;
    const { search, mode, status } = store.filter;
    /** 合并数据刷新与编辑流程的忙碌态，用于禁用交互 */
    const busy = store.refreshing || flow.busy.value;
    return (
      <div class='ag-list-layout'>
        <GroupSidebar
          flow={flow}
          onSelect={id => this.filter({ group: id })}
        />
        <main class='ag-rule-list'>
          <div class='ag-list-title'>
            <span
              class='ag-list-heading'
              v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
              aria-level={2}
              role='heading'
            >
              {this.group?.name ?? t('全部规则组')}
            </span>
            <span class='ag-list-count'>{store.loading ? '--' : this.rows.length}</span>
            {busy && !store.loading && <span class='ag-list-loading'>{t('加载中…')}</span>}
          </div>
          <div class='ag-list-toolbar'>
            <div class='ag-list-actions'>
              <Button
                class='ag-list-create-button'
                disabled={busy || !this.hasEditable}
                theme='primary'
                onClick={() => flow.openEditor(newRule(this.group?.id))}
              >
                <i
                  class='icon-monitor icon-mc-add ag-rule-add-icon'
                  aria-hidden='true'
                />
                {t('规则')}
              </Button>
              <BatchMenu
                disabled={busy || !this.checked.length}
                onSelect={field => flow.openBatch(field, this.checked)}
              />
              {!!this.checked.length && (
                <>
                  <span class='ag-list-selection-count'>{t('已选 {n} 条', { n: this.checked.length })}</span>
                  {!!this.hiddenSelections && (
                    <span class='ag-list-hidden-selection'>{t('含其他组 {n} 条', { n: this.hiddenSelections })}</span>
                  )}
                  <Button
                    disabled={busy}
                    theme='primary'
                    text
                    onClick={() => {
                      this.selected = [];
                    }}
                  >
                    {t('清空选择')}
                  </Button>
                </>
              )}
            </div>
            <div class='ag-filters'>
              <Select
                v-slots={selectSlots}
                clearable={false}
                modelValue={mode || 'all'}
                popoverOptions={selectPopoverOptions}
                onUpdate:modelValue={value => this.filter({ mode: value === 'all' ? '' : value })}
              >
                <Select.Option
                  id='all'
                  name={t('全部处理方式')}
                />
                {modes.map(key => (
                  <Select.Option
                    id={key}
                    key={key}
                    name={t(modeNames[key])}
                  />
                ))}
              </Select>
              <Select
                v-slots={selectSlots}
                clearable={false}
                modelValue={status || 'all'}
                popoverOptions={selectPopoverOptions}
                onUpdate:modelValue={value => this.filter({ status: value === 'all' ? '' : value })}
              >
                <Select.Option
                  id='all'
                  name={t('全部状态')}
                />
                <Select.Option
                  id='on'
                  name={t('开启')}
                />
                <Select.Option
                  id='off'
                  name={t('关闭')}
                />
              </Select>
              <SearchInput
                placeholder={t('搜索 规则组名称 等其他关键词')}
                value={search}
                onChange={value => this.filter({ search: value })}
              />
            </div>
          </div>
          {!store.loading && !store.data.groups.length && store.access.manage && (
            <Button
              class='ag-first-group'
              theme='primary'
              text
              onClick={() => flow.navigate('alarm-governance-add')}
            >
              {t('新建规则组')}
            </Button>
          )}
          <RuleTable
            disabled={busy}
            filtered={!!(search || status || mode)}
            loading={store.loading}
            rows={this.rows}
            selected={this.selected}
            singleGroup={!!this.group}
            onClear={() => this.filter({ mode: '', search: '', status: '' })}
            onOperation={this.operate}
            onSelect={keys => {
              this.selected = keys;
            }}
          />
        </main>
      </div>
    );
  },
});
