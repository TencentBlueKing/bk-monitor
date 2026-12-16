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

import type { MatchFields } from '../services/source';
import type { Condition } from '../typings';

export default defineComponent({
  name: 'GovernanceRuleConditions',
  props: {
    value: { type: Array as PropType<Condition[]>, required: true },
    editable: Boolean,
  },
  emits: { change: (_value: Condition[]) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const anchor = useTemplateRef<HTMLElement>('selector');
    useInputIconTips(anchor);
    const trigger = usePopupTrigger(anchor, close);
    const editing = shallowRef<number>();
    const open = shallowRef(false);
    const custom = shallowRef('');
    const customField = shallowRef('');
    let picker: ReturnType<typeof useTippy>;
    let pendingUsers: ReturnType<NonNullable<typeof store.source.users>>;
    const searchError = shallowRef('');
    // 按行隔离策略维度。共享通用候选，仅在打开编辑时读取此行策略的补充维度。
    const dimensions = shallowRef<MatchFields>();
    const fields = computed(() => {
      const known = new Map(store.fieldMap);
      // 候选列表可能缺少旧规则的字段，也可能尚未加载策略维度，先用原始键保证可回显、可编辑。
      for (const key of [
        ...props.value.map(item => item.field),
        ...(dimensions.value?.valueMap.value.keys() || []),
        customField.value,
      ]) {
        if (key && !known.has(key)) known.set(key, toMatchField(key, key));
      }
      const dynamic = known.get('dynamic_group');
      if (dynamic)
        known.set('dynamic_group', { ...dynamic, methods: dynamic.methods.filter(method => method.value === 'eq') });
      return [...known.values()];
    });
    // 展示标签可使用别名，编辑时必须用原始字段键查候选。group_relation 只描述同一字段内多个值的关系。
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
    const selected = computed(() => props.value[editing.value] && asTag(props.value[editing.value]));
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
      const provider = dimensions.value?.valueMap.value.has(key) ? dimensions.value : store.fields;
      const result = (await provider?.getValueFn(params)) ?? { list: [], count: 0 };
      const list = result.list.map(item => ({ id: String(item.id), name: String(item.name ?? item.id) }));
      // 空字符串是可匹配的实际值。动态分组只能选择有效的分组 ID。
      if (!params.where?.length && key !== 'dynamic_group' && !list.some(item => item.id === '')) {
        list.push({ id: '', name: t('空字符串') });
      }
      return { list, count: result.count + list.length - result.list.length };
    };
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
    watch(
      () => props.editable,
      editable => {
        if (!editable) close();
      }
    );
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
    function remove(index: number) {
      close();
      emit('change', removeCondition(props.value, index));
    }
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
                class='ag-svg ag-add'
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
            >
              {this.searchError && (
                <div
                  class='ag-error'
                  role='alert'
                >
                  {this.searchError}
                </div>
              )}
              {this.store.fieldError && (
                <div class='ag-error'>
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
