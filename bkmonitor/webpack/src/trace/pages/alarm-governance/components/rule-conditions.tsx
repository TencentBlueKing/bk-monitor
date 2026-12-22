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
import {
  type PropType,
  computed,
  defineComponent,
  nextTick,
  onBeforeUnmount,
  shallowRef,
  useTemplateRef,
  watch,
} from 'vue';

import { Button, Input } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { useTippy } from 'vue-tippy';

import { useInputIconTips } from '../hooks/use-input-icon-tips';
import { usePopupTrigger } from '../hooks/use-popup-trigger';
import { useGovernanceStore } from '../store/governance';
import { methodNames, removeCondition, replaceCondition } from '../utils/rules';
import KvTag from '@/components/retrieval-filter/kv-tag';
import { type IFilterItem, type IGetValueFnParams, ECondition } from '@/components/retrieval-filter/typing';
import UiSelectorOptions from '@/components/retrieval-filter/ui-selector-options';
import { toMatchField } from '@/hooks/use-match-rule-fields';

import type { Condition, MatchFields } from '../typings';

import './rule-conditions.scss';

export default defineComponent({
  name: 'GovernanceRuleConditions',
  props: {
    /** 当前规则的条件列表，必传 */
    value: { type: Array as PropType<Condition[]>, required: true },
    /** 是否允许编辑条件，false 时仅展示且不可删除、切换连接关系或添加 */
    editable: Boolean,
  },
  emits: {
    /** 变更后的条件列表 */
    change: (_value: Condition[]) => true,
  },
  setup(props, { emit }) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 告警治理状态仓库，提供字段映射、取值名称、字段数据源与错误状态 */
    const store = useGovernanceStore();
    /** 条件选择器内容容器的模板引用，隐藏渲染后由 tippy 浮层展示 */
    const anchor = useTemplateRef<HTMLElement>('selector');
    useInputIconTips(anchor);
    /** 浮层触发器，点击外部或按 Esc 时关闭编辑浮层 */
    const trigger = usePopupTrigger(anchor, close);
    /** 当前正在编辑的条件索引，等于条件总数表示新增，undefined 表示未编辑 */
    const editing = shallowRef<number>();
    /** 选择器浮层是否已展示，用于控制 UiSelectorOptions 的 show */
    const open = shallowRef(false);
    /** 自定义维度键的输入值 */
    const custom = shallowRef('');
    /** 已确认使用并同步到字段列表的自定义维度键 */
    const customField = shallowRef('');
    /** 当前编辑浮层对应的 tippy 实例，关闭时销毁 */
    let picker: ReturnType<typeof useTippy>;
    /** 最近一次人员检索请求，用于丢弃过期结果 */
    let pendingUsers: ReturnType<NonNullable<typeof store.source.users>>;
    /** 人员检索失败时的提示文案，空串表示无错误 */
    const searchError = shallowRef('');
    // 按行隔离策略维度。共享通用候选，仅在打开编辑时读取此行策略的补充维度。
    /** 当前编辑行的策略补充维度，存在策略条件时创建，关闭编辑时清空 */
    const dimensions = shallowRef<MatchFields>();
    /** 合并通用字段、旧规则字段、策略维度与自定义键后的候选字段列表 */
    const fields = computed(() => {
      /** 候选字段映射的副本，用于补齐缺失字段并调整字段能力，不改动仓库原始映射 */
      const known = new Map(store.fieldMap);
      // 候选列表可能缺少旧规则的字段，也可能尚未加载策略维度，先用原始键保证可回显、可编辑。
      for (const key of [
        ...props.value.map(item => item.field),
        ...(dimensions.value?.valueMap.value.keys() || []),
        customField.value,
      ]) {
        if (key && !known.has(key)) known.set(key, toMatchField(key, key));
      }
      /** 动态分组字段，需收敛为仅支持等值方法 */
      const dynamic = known.get('dynamic_group');
      if (dynamic)
        known.set('dynamic_group', { ...dynamic, methods: dynamic.methods.filter(method => method.value === 'eq') });
      return [...known.values()];
    });
    // 展示标签可使用别名，编辑时必须用原始字段键查候选。group_relation 只描述同一字段内多个值的关系。
    /**
     * 将规则条件转换为检索标签所需的数据结构
     * @description 展示态以字段别名作为标签键，编辑态使用原始字段键；issuperset 的组内关系为 AND，其余为 OR
     * @param {Condition} item - 单条规则条件
     * @param {boolean} [display] - 是否以字段别名作为标签键，默认 false 使用原始字段键
     * @returns {IFilterItem} 检索标签数据
     */
    const asTag = (item: Condition, display = false): IFilterItem => {
      const field = store.fieldMap.get(item.field);
      const name = field?.alias || item.field;
      const list = store.valueNames.get(item.field);
      const join = item.join === 'or' ? ECondition.or : ECondition.and;
      return {
        key: { id: display ? name : item.field, name },
        method: { id: item.method, name: methodNames[item.method] ?? item.method },
        condition: { id: join, name: join.toUpperCase() },
        value: item.values.map(id => ({ id, name: list?.get(id) ?? id })),
        options: { group_relation: item.method === 'issuperset' ? 'AND' : 'OR' },
      };
    };
    /** 当前编辑条件对应的检索标签值，用于选择器回填，未编辑时为 undefined */
    const selected = computed(() => props.value[editing.value] && asTag(props.value[editing.value]));
    /**
     * 为选择器提供指定字段的候选值
     * @description 人员字段带关键词时异步检索并合并显示名，失败仅最新请求记录错误；其余取策略维度或通用源，无过滤时补空字符串候选（动态分组除外）
     * @param {IGetValueFnParams} params - 检索参数，含字段列表、关键词过滤与条数限制
     * @returns {Promise<{ list: { id: string; name: string }[]; count: number }>} 候选值列表与总数
     */
    const candidates = async (params: IGetValueFnParams) => {
      const key = params.fields?.[0];
      const keyword = String(params.where?.[0]?.value?.[0] ?? '').trim();
      const source = store.source;
      searchError.value = '';
      // UiSelectorOptions 内的检索值输入已防抖 300ms。B10 返回显示名，规则只存账号。
      if (key === 'notice_users' && source?.users && keyword) {
        const request = source.users(keyword, params.limit || 20);
        pendingUsers = request;
        try {
          const result = await request;
          // 快速改写关键词时，让旧查询跟随最新请求，避免晚返回的结果覆盖当前候选。
          if (request !== pendingUsers) return pendingUsers ?? { list: [], count: 0 };
          if (source !== store.source) return { list: [], count: 0 };
          const names = new Map(store.fields.valueMap.value);
          const users = new Map(names.get(key)?.map(item => [String(item.id), item]));
          for (const item of result.list) users.set(item.id, item);
          names.set(key, [...users.values()]);
          store.fields.valueMap.value = names;
          return result;
        } catch {
          if (request === pendingUsers) searchError.value = t('人员搜索失败，请重试');
          return { list: [], count: 0 };
        }
      }
      pendingUsers = undefined;
      /** 候选值来源，策略补充维度命中时优先使用当前行维度 */
      const provider = dimensions.value?.valueMap.value.has(key) ? dimensions.value : store.fields;
      const result = (await provider?.getValueFn(params)) ?? { list: [], count: 0 };
      /** 统一为字符串标识与名称的候选值列表，名称缺失时回退为标识 */
      const list = result.list.map(item => ({ id: String(item.id), name: String(item.name ?? item.id) }));
      // 空字符串是可匹配的实际值。动态分组只能选择有效的分组 ID。
      if (!params.where?.length && key !== 'dynamic_group' && !list.some(item => item.id === '')) {
        list.push({ id: '', name: t('空字符串') });
      }
      return { list, count: result.count + list.length - result.list.length };
    };
    /**
     * 关闭条件编辑浮层并清理全部临时状态
     * @description 重置触发锚点、展示状态、编辑索引、自定义输入、检索请求、错误提示与策略维度，并销毁 tippy 实例
     */
    function close() {
      trigger.value = undefined;
      open.value = false;
      editing.value = undefined;
      customField.value = '';
      custom.value = '';
      pendingUsers = undefined;
      searchError.value = '';
      dimensions.value = undefined;
      const current = picker;
      picker = undefined;
      current?.destroy();
    }
    onBeforeUnmount(close);
    /** 切换为不可编辑时关闭编辑浮层，避免保留可操作面板 */
    watch(
      () => props.editable,
      editable => {
        if (!editable) close();
      }
    );
    /**
     * 点击条件标签或添加按钮时打开编辑浮层
     * @description 不可编辑时忽略；重复点击同一锚点时收起；存在策略条件时先触发该行补充维度加载再挂载浮层
     * @param {MouseEvent} event - 点击事件，用于取得浮层锚点
     * @param {number} index - 待编辑的条件索引，等于列表长度时表示新增条件
     * @returns {Promise<void>} 等待 DOM 更新后完成浮层创建
     */
    async function edit(event: MouseEvent, index: number) {
      if (!props.editable) return;
      const target = event.currentTarget as HTMLElement;
      const same = trigger.value === target;
      close();
      if (same) return;
      trigger.value = target;
      const strategies = props.value.filter(item => item.field === 'alert.strategy_id').flatMap(item => item.values);
      if (store.source && strategies.length) {
        dimensions.value = store.source.createFields();
        dimensions.value.fetchStrategyDimensions(strategies);
      }
      editing.value = index;
      await nextTick();
      if (trigger.value !== target) return;
      if (!anchor.value || !target?.isConnected) return close();
      picker = useTippy(target, {
        content: () => anchor.value,
        trigger: 'manual',
        placement: 'bottom-start',
        theme: 'light common-monitor padding-0',
        arrow: true,
        appendTo: document.body,
        zIndex: 4500,
        maxWidth: 720,
        interactive: true,
        hideOnClick: false,
      });
      picker.show();
      open.value = true;
    }
    /**
     * 使用输入的自定义维度键并进入取值步骤
     * @description 等待自定义键同步到字段列表后再调用选字段方法，成功后清空自定义输入
     * @param {(name: string) => void} selectField - 选择器提供的选字段方法
     * @returns {Promise<void>} 自定义键为空、浮层已关闭或自定义键已变更时提前结束
     */
    async function useCustom(selectField: (name: string) => void) {
      const key = custom.value.trim();
      if (!key) return;
      customField.value = key;
      // 选择器按键查找字段，需等自定义键同步到字段列表后再进入取值步骤。
      await nextTick();
      if (!open.value || customField.value !== key) return;
      selectField(key);
      custom.value = '';
    }
    /**
     * 确认选择器结果并写回条件列表
     * @description 未处于编辑状态时忽略；取消时仅关闭浮层，确认时沿用原连接符替换条件、派发 change 后关闭浮层
     * @param {IFilterItem | null} input - 选择器产出的标签数据，null 表示取消
     */
    function confirm(input: IFilterItem | null) {
      if (editing.value === undefined) return;
      if (!input) {
        close();
        return;
      }
      const rows = replaceCondition(props.value, editing.value, {
        field: input.key.id,
        method: input.method.id as Condition['method'],
        values: input.value.map(value => String(value.id)),
      });
      emit('change', rows);
      close();
    }
    /**
     * 删除指定条件并派发变更
     * @description 删除前关闭编辑浮层，避免残留索引指向失效条件；后继连接符由 removeCondition 修正
     * @param {number} index - 待删除条件的索引
     */
    function remove(index: number) {
      close();
      emit('change', removeCondition(props.value, index));
    }
    /**
     * 切换指定条件与上一条件的连接关系
     * @description 在 and 与 or 之间取反，以不可变方式复制条件列表后派发 change 事件
     * @param {number} index - 待切换条件的索引
     */
    function toggleJoin(index: number) {
      const rows = props.value.slice();
      rows[index] = { ...rows[index], join: rows[index].join === 'or' ? 'and' : 'or' };
      emit('change', rows);
    }
    return {
      store,
      t,
      editing,
      open,
      asTag,
      custom,
      selected,
      fields,
      candidates,
      searchError,
      edit,
      useCustom,
      close,
      confirm,
      remove,
      toggleJoin,
    };
  },
  render() {
    return (
      <div class={['ag-conditions', { 'is-editable': this.editable, 'is-open': this.editing !== undefined }]}>
        {this.value.map((item, i) => (
          <div
            key={`${item.field}-${i}`}
            class='ag-condition'
          >
            {i > 0 && (this.editable || item.join === 'or') && (
              <button
                class={['ag-join', { 'is-and': item.join !== 'or' }]}
                v-tippy={{ content: this.editable ? this.t('切换条件关系') : '', theme: 'dark' }}
                aria-label={this.t('切换条件关系')}
                disabled={!this.editable}
                type='button'
                onClick={() => this.toggleJoin(i)}
              >
                {item.join === 'or' ? 'OR' : 'AND'}
              </button>
            )}
            <KvTag
              fieldInfo={this.store.fieldMap.get(item.field)}
              hasTagDelete={this.editable}
              hasTagHidden={false}
              tooltipType='tippy'
              value={this.asTag(item, true)}
              onDelete={() => this.remove(i)}
              onUpdate={event => this.edit(event, i)}
            />
          </div>
        ))}
        {this.editable ? (
          <button
            class='ag-add-condition'
            aria-label={this.t('添加匹配条件')}
            type='button'
            onClick={event => this.edit(event, this.value.length)}
          >
            {this.value.length ? (
              <i
                class='icon-monitor icon-mc-add ag-condition-add-icon'
                v-tippy={{ content: this.t('添加匹配条件'), theme: 'dark' }}
              />
            ) : (
              this.t('请选择')
            )}
          </button>
        ) : !this.value.length ? (
          '--'
        ) : null}
        {this.editable && this.editing !== undefined && (
          <div style='display: none'>
            <div
              ref='selector'
              class='ag-condition-selector'
              aria-busy={this.store.fieldsLoading}
            >
              {this.store.fieldsLoading && <div role='status'>{this.t('加载中…')}</div>}
              {this.searchError && (
                <div
                  class='ag-condition-selector-error'
                  role='alert'
                >
                  {this.searchError}
                </div>
              )}
              {this.store.fieldError && (
                <div class='ag-condition-selector-error'>
                  {this.store.fieldError}{' '}
                  <Button
                    text
                    onClick={this.store.loadFields}
                  >
                    {this.t('重试')}
                  </Button>
                </div>
              )}
              <UiSelectorOptions
                v-slots={{
                  fieldFooter: ({ selectField }) => (
                    <div
                      class='ag-custom-key'
                      onKeydown={event => event.stopPropagation()}
                    >
                      <Input
                        modelValue={this.custom}
                        placeholder={this.t('自定义维度键')}
                        onEnter={(_, event: KeyboardEvent) => {
                          if (event.isComposing) return;
                          event.preventDefault();
                          this.useCustom(selectField);
                        }}
                        onUpdate:modelValue={value => {
                          this.custom = String(value);
                        }}
                      />
                      <Button
                        disabled={!this.custom.trim()}
                        onClick={() => this.useCustom(selectField)}
                      >
                        {this.t('使用此维度')}
                      </Button>
                    </div>
                  ),
                }}
                fields={this.fields}
                fieldSearchAutoFocus={true}
                getValueFn={this.candidates}
                limit={20}
                show={this.open}
                value={this.selected}
                onCancel={this.close}
                onConfirm={this.confirm}
              />
            </div>
          </div>
        )}
      </div>
    );
  },
});
