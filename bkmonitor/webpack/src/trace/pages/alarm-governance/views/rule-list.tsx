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
import RuleTable, { type RowOperation } from '../components/rule-table';
import SearchInput from '../components/search-input';
import { selectPopoverOptions, selectSlots } from '../components/select-options';
import { useGovernanceStore } from '../store/governance';
import { newRule } from '../transform';
import { matchesRule, modeNames, modes } from '../utils/rules';

import type { Workflow } from '../hooks/use-workflow';
import type { Rule } from '../typings';

export default defineComponent({
  name: 'GovernanceRuleList',
  props: { flow: { type: Object as PropType<Workflow>, required: true } },
  setup(props) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const selected = shallowRef<string[]>([]);
    const group = computed(() => store.groupMap.get(store.filter.group));
    const rows = computed(() => {
      const { group: id, search, mode, status } = store.filter;
      const keyword = search.trim().toLowerCase();
      return store.data.rules.filter(rule => {
        if ((id && rule.groupId !== id) || (mode && !rule[mode]) || (status && rule.enabled !== (status === 'on')))
          return false;
        return matchesRule(rule, store.groupMap.get(rule.groupId)?.name, keyword, store);
      });
    });
    const checked = computed(() => {
      const keys = new Set(selected.value);
      return store.data.rules.filter(row => keys.has(row.key) && store.editable(store.groupMap.get(row.groupId)));
    });
    const hiddenSelections = computed(() => {
      const visible = new Set(rows.value.map(row => row.key));
      return checked.value.filter(row => !visible.has(row.key)).length;
    });
    const hasEditable = computed(() =>
      group.value ? store.editable(group.value) : store.data.groups.some(item => store.editable(item))
    );
    function filter(value: Partial<typeof store.filter>) {
      store.filter = { ...store.filter, ...value };
      // 左侧切换分组用于跨组选取。改变搜索条件时清空选择，避免把已过滤的规则一起改掉。
      if (!('group' in value)) selected.value = [];
    }
    watch([() => props.flow.revision.value, () => store.data], () => {
      selected.value = [];
    });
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
    const busy = store.refreshing || flow.busy.value;
    return (
      <div class='ag-list-layout'>
        <GroupSidebar
          flow={flow}
          onSelect={id => this.filter({ group: id })}
        />
        <main class='ag-card ag-rule-list'>
          <div class='ag-list-title'>
            <h2 v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}>
              {this.group?.name ?? t('全部规则组')}
            </h2>
            <span class='ag-chip'>{store.loading ? '--' : this.rows.length}</span>
            {busy && !store.loading && <span class='ag-hint'>{t('加载中…')}</span>}
          </div>
          <div class='ag-toolbar'>
            <div class='ag-buttons'>
              <Button
                disabled={busy || !this.hasEditable}
                theme='primary'
                onClick={() => flow.openEditor(newRule(this.group?.id))}
              >
                <i
                  class='ag-svg ag-add'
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
                  <span class='ag-hint'>{t('已选 {n} 条', { n: this.checked.length })}</span>
                  {!!this.hiddenSelections && (
                    <span class='ag-warn'>{t('含其他组 {n} 条', { n: this.hiddenSelections })}</span>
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
                placeholder={t('搜索规则组名称等其他关键词')}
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
