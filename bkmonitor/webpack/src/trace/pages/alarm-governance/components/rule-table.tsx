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

import './rule-table.scss';

/**
 * 表格行操作类型
 * @description 覆盖克隆、编辑、插入、删除、启停切换与撤销修改
 */
export type RowOperation = 'clone' | 'edit' | 'insert' | 'remove' | 'toggle' | 'undo';
/** 配置态行工具栏按钮定义，依次为操作类型、图标与提示文案键 */
const rowButtons: [RowOperation, string, string][] = [
  ['clone', 'mc-copy', '克隆规则'],
  ['insert', 'plus-line', '插入规则'],
  ['remove', 'minus-line', '删除规则'],
  ['undo', 'undo', '撤销修改'],
];

export default defineComponent({
  name: 'GovernanceRuleTable',
  props: {
    /** 待展示的规则行数据 */
    rows: { type: Array as PropType<Rule[]>, required: true },
    /** 当前选中的行标识（key）集合 */
    selected: { type: Array as PropType<string[]>, required: true },
    /** 是否处于配置编辑态，展示行内工具栏与内联编辑 */
    config: Boolean,
    /** 是否展示加载骨架 */
    loading: Boolean,
    /** 是否全局禁用行内交互 */
    disabled: Boolean,
    /** 是否只展示单个分组：隐藏所属规则组列并禁用排序 */
    singleGroup: Boolean,
    /** 当前结果是否来自筛选，决定空状态提示类型 */
    filtered: Boolean,
    /** 已标记删除的行标识集合 */
    removed: { type: Array as PropType<string[]>, default: () => [] },
    /** 可撤销修改的行标识集合 */
    undoable: { type: Array as PropType<string[]>, default: () => [] },
    /** 按行标识索引的单元格校验错误，键为行 key */
    rowErrors: Object as PropType<Map<string, RuleCellErrors>>,
    /** 空列表状态下的错误提示，存在时替代默认空状态 */
    emptyError: String,
  },
  emits: {
    /** 选中项变更事件，携带变更后的选中行标识集合 */
    select: (_keys: string[]) => true,
    /** 行操作事件，携带触发的操作类型与对应规则行 */
    operation: (_action: RowOperation, _row: Rule) => true,
    /** 行内字段更新事件，携带更新后的规则行 */
    update: (_row: Rule) => true,
    /** 请求编辑处理方式，携带待编辑的规则行 */
    actions: (_row: Rule) => true,
    /** 请求清空筛选条件 */
    clear: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 治理状态仓库，提供分组优先级与可编辑性判断 */
    const store = useGovernanceStore();
    /** 表格滚动容器引用，用于重置滚动与定位错误行 */
    const scrollBox = useTemplateRef<HTMLElement>('scrollBox');
    /** 当前分片渲染的起始行下标 */
    const offset = shallowRef(0);
    /** 当前渲染分片的结束下标（不含），初始为 50 */
    const limit = shallowRef(50);
    /** 需要高亮定位的目标行标识 */
    const target = shallowRef('');
    /** 当前表格排序条件，默认按规则组优先级降序 */
    const sort = shallowRef<TableSort>({ sortBy: 'groupId', descending: true });
    /** 排序后的行集合；配置态保留草稿顺序不变 */
    const sorted = computed(() => {
      // 配置页保留草稿顺序，插入和克隆才能落在当前行之后。列表排序仅改变展示顺序。
      if (props.config) return props.rows;
      const order = !Array.isArray(sort.value) && sort.value?.descending === false ? 1 : -1;
      return [...props.rows].sort(
        (a, b) =>
          order * ((store.groupMap.get(a.groupId)?.priority ?? 0) - (store.groupMap.get(b.groupId)?.priority ?? 0))
      );
    });
    /** 当前分片内实际渲染的行 */
    const visible = computed(() => sorted.value.slice(offset.value, limit.value));
    /**
     * 判断一行是否可被选中或编辑
     * @description 加载中、全局禁用或已标记删除时返回 false；非配置态下所属组不可编辑也返回 false
     * @param {Rule} row - 待判断的规则行
     * @returns {boolean} 是否可交互
     */
    const selectable = (row: Rule) =>
      !props.loading &&
      !props.disabled &&
      !props.removed.includes(row.key) &&
      (props.config || store.editable(store.groupMap.get(row.groupId)));
    /**
     * 处理表格单行勾选与表头全选
     * @description 按 info.type 增删选中项，表头全选覆盖当前排序结果；跳过不可选行并保留外部其他选中项
     * @param {(number | string)[]} _keys - 组件回传的选中键集合，实际以操作类型为准
     * @param {SelectOptions<Record<string, unknown>>} info - 选择信息，含操作类型 type 与当前行数据 currentRowData
     */
    function select(_keys: (number | string)[], info: SelectOptions<Record<string, unknown>>) {
      // 表格只挂载部分行。表头全选覆盖当前筛选结果，其他组已勾选的行继续保留。
      /** 基于外部选中项复制的可变集合，仅在本次操作中增减 */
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
    /**
     * 滚动接近底部 300px 时追加 50 行渲染分片
     * @param {Event} event - 滚动事件，用于读取容器滚动位置
     */
    function scroll(event: Event) {
      const el = event.target as HTMLElement;
      if (el.scrollHeight - el.scrollTop - el.clientHeight < 300 && limit.value < sorted.value.length)
        limit.value += 50;
    }
    // 在千条规则的组尾新增或校验失败时直接定位目标，避免为定位一次性渲染整组。
    /**
     * 将指定下标的行纳入渲染分片并定位
     * @description 下标为负时直接返回；必要时平移分片窗口，等待渲染后滚动到目标行或聚焦其错误提示
     * @param {number} index - 目标行在排序结果中的下标
     * @param {boolean} [focus] - 是否聚焦首个错误提示，默认仅滚动定位
     * @returns {Promise<void>} 定位与焦点处理完成
     */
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
    /**
     * 聚焦首个校验错误
     * @description 未指定行时在当前容器内查找；指定行时先定位再聚焦，行不存在时不操作
     * @param {string} [key] - 出错行标识；省略时在当前滚动容器内查找
     */
    function focusError(key?: string) {
      if (!key) return focusFirstError(scrollBox.value);
      return reveal(
        sorted.value.findIndex(row => row.key === key),
        true
      );
    }
    /** 响应行数据变化：列表态重置分片上限并回到顶部，配置态定位首条新增行或修正越界起点 */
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
    /**
     * 派发行操作事件
     * @param {RowOperation} action - 操作类型
     * @param {Rule} row - 操作对应的规则行
     */
    const onAction = (action: RowOperation, row: Rule) => this.$emit('operation', action, row);
    /**
     * 渲染行操作区
     * @description 配置态展示图标工具栏，否则展示编辑与删除确认入口
     * @param {Rule} row - 当前规则行
     * @returns {VNode} 行操作控件
     */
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
    /**
     * 渲染列标题
     * @param {string} key - 标题文案键
     * @returns {VNode} 配置态下带必填标记的标题节点
     */
    const title = (key: string) => <span class={{ 'ag-required': config }}>{t(key)}</span>;
    /** 表格列定义，按配置态与分组范围动态追加 */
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
    /** 加载态下的 6 行占位数据 */
    const skeleton = Array.from({ length: 6 }, (_, i) => ({ key: `loading-${i}` }));
    /** 当前分片内可见行标识集合，用于过滤选中项 */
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
