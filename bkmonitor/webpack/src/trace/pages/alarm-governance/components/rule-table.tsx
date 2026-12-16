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
/** @jsxImportSource vue */
import { type PropType, computed, defineComponent, nextTick, shallowRef, useTemplateRef, watch } from 'vue';

import { type SelectOptions, type TableProps, type TableSort, PrimaryTable } from '@blueking/tdesign-ui';
import { Button, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import ActionCell from './action-cell';
import ActionSummary from './action-summary';
import PriorityBadge from './priority-badge';
import RuleConditions from './rule-conditions';
import RuleConfirm from './rule-confirm';
import ValidationField, { focusFirstError } from './validation-field';
import EmptyStatus from '@/components/empty-status/empty-status';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { Rule } from '../typings';
import type { RuleCellErrors } from '../utils/rules';

export type RowOperation = 'clone' | 'edit' | 'insert' | 'remove' | 'toggle' | 'undo';
const rowButtons: [RowOperation, string, string][] = [
  ['clone', 'mc-copy', '克隆规则'],
  ['insert', 'plus-line', '插入规则'],
  ['remove', 'minus-line', '删除规则'],
  ['undo', 'undo', '撤销修改'],
];

export default defineComponent({
  name: 'GovernanceRuleTable',
  props: {
    rows: { type: Array as PropType<Rule[]>, required: true },
    selected: { type: Array as PropType<string[]>, required: true },
    config: Boolean,
    loading: Boolean,
    disabled: Boolean,
    singleGroup: Boolean,
    filtered: Boolean,
    removed: { type: Array as PropType<string[]>, default: () => [] },
    undoable: { type: Array as PropType<string[]>, default: () => [] },
    rowErrors: Object as PropType<Map<string, RuleCellErrors>>,
    emptyError: String,
  },
  emits: {
    select: (_keys: string[]) => true,
    operation: (_action: RowOperation, _row: Rule) => true,
    update: (_row: Rule) => true,
    actions: (_row: Rule) => true,
    clear: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const scrollBox = useTemplateRef<HTMLElement>('scrollBox');
    const offset = shallowRef(0);
    const limit = shallowRef(50);
    const target = shallowRef('');
    const sort = shallowRef<TableSort>({ sortBy: 'groupId', descending: true });
    const sorted = computed(() => {
      // 配置页保留草稿顺序，插入和克隆才能落在当前行之后。列表排序仅改变展示顺序。
      if (props.config) return props.rows;
      const order = !Array.isArray(sort.value) && sort.value?.descending === false ? 1 : -1;
      return [...props.rows].sort(
        (a, b) =>
          order * ((store.groupMap.get(a.groupId)?.priority ?? 0) - (store.groupMap.get(b.groupId)?.priority ?? 0))
      );
    });
    const visible = computed(() => sorted.value.slice(offset.value, limit.value));
    const selectable = (row: Rule) =>
      !props.loading &&
      !props.disabled &&
      !props.removed.includes(row.key) &&
      (props.config || store.editable(store.groupMap.get(row.groupId)));
    function select(_keys: (number | string)[], info: SelectOptions<Record<string, unknown>>) {
      // 表格只挂载部分行。表头全选覆盖当前筛选结果，其他组已勾选的行继续保留。
      const selected = new Set(props.selected);
      const current = info.currentRowData as unknown as Rule;
      const range = current ? [current] : sorted.value;
      for (const row of range) {
        if (!selectable(row)) continue;
        if (info.type === 'check') selected.add(row.key);
        else selected.delete(row.key);
      }
      emit('select', [...selected]);
    }
    function scroll(event: Event) {
      const el = event.target as HTMLElement;
      if (el.scrollHeight - el.scrollTop - el.clientHeight < 300 && limit.value < sorted.value.length)
        limit.value += 50;
    }
    // 在千条规则的组尾新增或校验失败时直接定位目标，避免为定位一次性渲染整组。
    async function reveal(index: number, focus = false) {
      if (index < 0) return;
      if (index < offset.value || index >= limit.value) {
        offset.value = Math.max(0, index - 25);
        limit.value = offset.value + 50;
      }
      target.value = sorted.value[index].key;
      await nextTick();
      const row = scrollBox.value?.querySelector('.ag-target');
      if (focus) focusFirstError(row);
      else row?.scrollIntoView({ block: 'nearest' });
    }
    function focusError(key?: string) {
      if (!key) return focusFirstError(scrollBox.value);
      return reveal(
        sorted.value.findIndex(row => row.key === key),
        true
      );
    }
    watch(
      () => props.rows,
      (rows, old) => {
        if (!props.config) {
          limit.value = 50;
          if (scrollBox.value) scrollBox.value.scrollTop = 0;
        } else if (rows.length > old.length && old.length) {
          const keys = new Set(old.map(row => row.key));
          void reveal(rows.findIndex(row => !keys.has(row.key)));
        } else if (offset.value >= rows.length) {
          offset.value = Math.max(0, rows.length - 50);
        }
      }
    );
    return { t, store, sort, selectable, select, visible, scroll, limit, offset, target, focusError };
  },
  render() {
    const { config, store, t } = this;
    const onAction = (action: RowOperation, row: Rule) => this.$emit('operation', action, row);
    const renderActions = (row: Rule) => {
      if (config) {
        return (
          <div class='ag-row-tools'>
            {rowButtons.map(([op, icon, label]) => (
              <span
                key={op}
                class='ag-icon-tip'
                v-tippy={{ content: t(label), theme: 'dark', trigger: 'mouseenter focusin' }}
              >
                <button
                  disabled={
                    this.disabled || (op === 'undo' ? !this.undoable.includes(row.key) : this.removed.includes(row.key))
                  }
                  aria-label={t(label)}
                  type='button'
                  onClick={() => onAction(op, row)}
                >
                  <i class={`icon-monitor icon-${icon}`} />
                </button>
              </span>
            ))}
          </div>
        );
      }
      return (
        <div class='ag-row-links'>
          <Button
            disabled={!this.selectable(row) || row.unsupported}
            theme='primary'
            text
            onClick={() => onAction('edit', row)}
          >
            {t('编辑')}
          </Button>
          <RuleConfirm
            action='remove'
            disabled={!this.selectable(row)}
            row={row}
            onConfirm={() => onAction('remove', row)}
          />
        </div>
      );
    };
    const title = (key: string) => <span class={{ 'is-required': config }}>{t(key)}</span>;
    const columns: TableProps['columns'] = [
      {
        colKey: 'row-select',
        type: 'multiple',
        width: config ? 48 : 40,
        disabled: ({ row }) => !this.selectable(row as Rule),
      },
      {
        colKey: 'conditions',
        title: () => title('匹配规则'),
        width: config ? '34%' : '27%',
        minWidth: config ? 300 : 245,
        cell: (_, { row }) =>
          config ? (
            <ValidationField message={this.rowErrors?.get(row.key)?.conditions}>
              <RuleConditions
                editable={this.selectable(row as Rule)}
                value={row.conditions}
                onChange={conditions => this.$emit('update', { ...row, conditions } as Rule)}
              />
            </ValidationField>
          ) : (
            <RuleConditions value={row.conditions} />
          ),
      },
      {
        colKey: 'actions',
        title: () => title('处理方式'),
        minWidth: 365,
        cell: (_, { row }) =>
          config && this.selectable(row as Rule) ? (
            <ValidationField message={this.rowErrors?.get(row.key)?.actions}>
              <ActionCell
                rule={row as Rule}
                onEdit={value => this.$emit('actions', value)}
              />
            </ValidationField>
          ) : (
            <ActionSummary rule={row as Rule} />
          ),
      },
    ];
    if (!config && !this.singleGroup) {
      columns.push({
        colKey: 'groupId',
        title: t('所属规则组'),
        sorter: true,
        width: 152,
        cell: (_, { row }) => {
          const group = store.groupMap.get(row.groupId);
          return group ? (
            <div class='ag-group-name'>
              <PriorityBadge value={group.priority} />
              <span
                class='ag-ellipsis'
                v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
              >
                {group.name}
              </span>
            </div>
          ) : (
            '--'
          );
        },
      });
    }
    columns.push(
      {
        colKey: 'status',
        title: config ? t('是否启用') : t('状态'),
        width: config ? 85 : 65,
        cell: (_, { row }) => {
          const disabled = !this.selectable(row as Rule) || row.unsupported;
          const toggle = () => onAction('toggle', row as Rule);
          return config ? (
            <ValidationField
              class='ag-switch-field'
              message={this.rowErrors?.get(row.key)?.enabled}
            >
              <Switcher
                beforeChange={() => {
                  toggle();
                  return false;
                }}
                disabled={disabled}
                modelValue={row.enabled}
                theme='primary'
              />
            </ValidationField>
          ) : (
            <RuleConfirm
              action='toggle'
              disabled={disabled}
              row={row as Rule}
              onConfirm={toggle}
            />
          );
        },
      },
      {
        colKey: 'operations',
        title: t('操作'),
        width: config ? 168 : 100,
        cell: (_, { row }) => renderActions(row as Rule),
      }
    );
    const skeleton = Array.from({ length: 6 }, (_, i) => ({ key: `loading-${i}` }));
    const visible = new Set(this.visible.map(row => row.key));
    return (
      <div
        ref='scrollBox'
        class={['ag-table-scroll', { 'is-config': config }]}
        aria-busy={this.loading}
        onScroll={this.scroll}
      >
        {this.offset > 0 && (
          <Button
            theme='primary'
            text
            onClick={() => {
              this.offset = Math.max(0, this.offset - 50);
            }}
          >
            {t('加载前面的规则')}
          </Button>
        )}
        <PrimaryTable
          v-slots={{
            empty: () =>
              this.emptyError ? (
                <ValidationField message={this.emptyError}>
                  <EmptyStatus
                    textMap={{ empty: t('暂无规则') }}
                    type='empty'
                  />
                </ValidationField>
              ) : (
                <EmptyStatus
                  textMap={{ empty: t('暂无规则') }}
                  type={this.filtered ? 'search-empty' : 'empty'}
                  onOperation={() => this.$emit('clear')}
                />
              ),
          }}
          columns={
            this.loading
              ? columns.map(col => ({
                  colKey: col.colKey,
                  width: col.width,
                  title: col.title,
                  minWidth: col.minWidth,
                  cell: (_, { rowIndex }) => (
                    <TraceCellSkeleton
                      field={col.colKey}
                      index={rowIndex}
                    />
                  ),
                }))
              : columns
          }
          rowClassName={({ row }) =>
            [this.removed.includes(row.key) ? 'ag-removed' : '', this.target === row.key ? 'ag-target' : ''].join(' ')
          }
          bordered={config}
          data={this.loading ? skeleton : this.visible}
          hover={!this.loading}
          needCustomScroll={false}
          rowKey='key'
          selectedRowKeys={this.selected.filter(key => visible.has(key))}
          sort={config || this.singleGroup ? undefined : this.sort}
          onSelectChange={this.select}
          onSortChange={value => {
            this.sort = value;
          }}
        />
        {this.limit < this.rows.length && (
          <Button
            theme='primary'
            text
            onClick={() => {
              this.limit += 50;
            }}
          >
            {t('加载更多')}
          </Button>
        )}
      </div>
    );
  },
});
