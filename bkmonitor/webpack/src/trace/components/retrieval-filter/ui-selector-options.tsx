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

import { computed, defineComponent, nextTick, onUnmounted, shallowRef, useTemplateRef, watch } from 'vue';

import { promiseTimeout, useDebounceFn, useEventListener } from '@vueuse/core';
import { Button, Checkbox, Input, Radio, Select } from 'bkui-vue';
import { random } from 'monitor-common/utils';
import { detectOperatingSystem } from 'monitor-common/utils/navigator';
import OverflowTips from 'trace/directive/overflow-tips';
import { useI18n } from 'vue-i18n';

import EmptyStatus from '../empty-status/empty-status';
import CascadeSelector from './cascade-selector';
import ScopeInput from './scope-input';
import {
  type IFilterField,
  type IFilterItem,
  type IGetValueFnParams,
  type INormalWhere,
  type IValue,
  type TGetValueFn,
  ECondition,
  EFieldType,
  EMethod,
  SCOPE_INPUT_TYPE,
  UI_SELECTOR_OPTIONS_EMITS,
  UI_SELECTOR_OPTIONS_PROPS,
} from './typing';
import {
  DEFAULT_GROUP_RELATION,
  fieldTypeMap,
  getCascadeValueSplit,
  GROUP_RELATION_KEY,
  isNumeric,
  NOT_VALUE_METHODS,
  setCascadeValueSplit,
  WILDCARD_KEY,
} from './utils';
import ValueTagSelector from './value-tag-selector';

import './ui-selector-options.scss';

export default defineComponent({
  name: 'UiSelectorOptions',
  props: UI_SELECTOR_OPTIONS_PROPS,
  emits: UI_SELECTOR_OPTIONS_EMITS,
  directive: {
    OverflowTips,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const elRef = useTemplateRef<HTMLDivElement>('el');
    /** 字段搜索框模板引用（fieldSearchAutoFocus 打开时用于自动聚焦） */
    const searchInputRef = useTemplateRef<{ focus: () => void }>('searchInput');
    const valueSelectorRef = useTemplateRef<InstanceType<typeof ValueTagSelector>>('valueSelector');
    const allInputRef = useTemplateRef<HTMLDivElement>('allInput');
    const numberInputRef = useTemplateRef<{ focus: () => void }>('numberInput');
    const searchValue = shallowRef('');
    const searchLocalFields = shallowRef<IFilterField[]>([]);
    const cursorIndex = shallowRef(0);
    const checkedItem = shallowRef<IFilterField>(null);
    const queryString = shallowRef('');
    const method = shallowRef('');
    const values = shallowRef([]);
    const rightRefreshKey = shallowRef(random(8));
    const rightFocus = shallowRef(false);
    const cacheCheckedName = shallowRef('');
    const isMacSystem = shallowRef(false);

    const wildcardItem = computed(() =>
      checkedItem.value?.methods
        ?.find(item => item.value === method.value)
        ?.options?.find(item => item.name === WILDCARD_KEY)
    );
    const groupRelationItem = computed(() =>
      checkedItem.value?.methods
        ?.find(item => item.value === method.value)
        ?.options?.find(item => item.name === GROUP_RELATION_KEY)
    );
    const isWildcard = shallowRef(wildcardItem.value?.default || false);
    const groupRelation = shallowRef(groupRelationItem.value?.default || DEFAULT_GROUP_RELATION);
    /* 范围输入（耗时 / 字节量）字段的数据：{ key, method, value } */
    const scopeInputValue = shallowRef({
      key: '',
      method: '',
      value: [],
    });
    /** 数字输入框绑定值（numberInput 类型字段使用原生数字输入，而非 tag 选择） */
    const numberInputValue = shallowRef<number>(null);
    /** 级联选择器绑定值 */
    const cascadeSelectorValue = shallowRef<string[][]>([]);
    /* 是否为数字类型 */
    const isTypeInteger = computed(() => checkedItem.value?.type === EFieldType.integer);
    /* 是否输入了非数字 */
    const isIntegerError = computed(() => (isTypeInteger.value ? values.value.some(v => !isNumeric(v.id)) : false));
    const valueSelectorFieldInfo = computed(() => {
      return {
        field: checkedItem.value?.name,
        alias: checkedItem.value?.alias,
        isEnableOptions: !!checkedItem.value?.isEnableOptions,
        methods:
          checkedItem.value?.methods?.map(item => ({
            id: item.value,
            name: item.alias,
            placeholder: item?.placeholder || '',
            wildcardOperator: item?.wildcardValue || '',
          })) || [],
        type: checkedItem.value?.type,
      };
    });
    const placeholderStr = computed(() => {
      return checkedItem.value?.methods?.find(item => item.value === method.value)?.placeholder || '';
    });
    /* 当前字段是否为范围输入（耗时 / 字节量） */
    const isScopeInputKey = computed(() => {
      return [EFieldType.duration, EFieldType.bytesScope].includes(checkedItem.value?.type);
    });
    /** 范围输入的子类型，决定 ScopeInput 内部渲染耗时还是字节量输入，其余字段兜底为耗时 */
    const scopeInputType = computed(() => {
      if (checkedItem.value?.type === EFieldType.duration) {
        return SCOPE_INPUT_TYPE.duration;
      }
      if (checkedItem.value?.type === EFieldType.bytesScope) {
        return SCOPE_INPUT_TYPE.bytes;
      }
      return SCOPE_INPUT_TYPE.duration;
    });
    const noValueMethods = computed(() => (props.noValueOfMethods.length ? props.noValueOfMethods : NOT_VALUE_METHODS));
    /* 是否选择了无需检索值的操作符 */
    const notValueOfMethod = computed(() => {
      return noValueMethods.value.includes(method.value);
    });
    /* 是否选择了全文检索或者同类型的输入形式 */
    const isTextarea = computed(() => {
      return checkedItem.value?.name === '*' || [EFieldType.all, EFieldType.text].includes(checkedItem.value?.type);
    });
    /** 是否为全文检索（key 为 `*`）；清空、字数限制等仅对全文项生效 */
    const isFullText = computed(() => checkedItem.value?.name === '*');
    /* 是否为 textWithMethods 类型（文本输入框，带有方法选择） */
    const isTextareaWithMethods = computed(() => {
      return checkedItem.value?.type === EFieldType.textWithMethods;
    });
    /** 是否为 numberInput 数字输入框类型（直接输入数值，不走候选项列表） */
    const isNumberInput = computed(() => {
      return checkedItem.value?.type === EFieldType.numberInput;
    });
    /** 是否为级联选择器类型（业务拓扑等树形字段） */
    const isCascade = computed(() => {
      return checkedItem.value?.type === EFieldType.cascade;
    });

    const enterSelectionDebounce = useDebounceFn((isFocus = false) => {
      enterSelection(isFocus);
    }, 500);
    const handleSearchChangeDebounce = useDebounceFn(() => {
      handleSearchChange();
    }, 300);

    let cleanup = () => {};

    watch(
      () => props.fields,
      () => {
        handleSearchChange();
      },
      { immediate: true }
    );
    watch(
      () => props.show,
      val => {
        if (!val) {
          initData();
        }
        if (val) {
          init();
          if (props.value) {
            const id = props.value.key.id;
            let index = -1;
            for (const item of props.fields) {
              index += 1;
              if (item.name === id) {
                const checkedItem = structuredClone(item);
                handleCheck(
                  checkedItem,
                  props.value.method.id,
                  props.value.value,
                  {
                    isWildcard: !!props.value?.options?.is_wildcard,
                    groupRelation: props.value?.options?.group_relation,
                  },
                  true
                );
                setTimeout(() => {
                  updateSelection(index);
                }, 300);

                break;
              }
            }
          } else {
            /* 无回填值时统一预选第一个字段，保证左侧高亮与右侧操作区一致渲染 */
            if (props.fields?.[0]) {
              handleCheck(
                props.fields[0],
                '',
                [],
                {
                  isWildcard: false,
                  groupRelation: '',
                },
                /* 聚焦主输入框唤起时焦点保持不动；其余入口沿用聚焦检索值输入框的默认行为 */
                !props.suppressSearchFieldFocus && !props.fieldSearchAutoFocus
              );
            }
            if (props.fieldSearchAutoFocus && !props.suppressSearchFieldFocus) {
              /* 点击「添加条件」唤起：额外聚焦字段搜索框 */
              const initialSelection = checkedItem.value;
              // 需要等待popover 动画执行完毕 300ms
              setTimeout(() => {
                if (!props.show || checkedItem.value !== initialSelection || elRef.value?.matches(':focus-within')) return;
                searchInputRef.value?.focus();
              }, 300);
            }
          }
        } else {
          cleanup?.();
        }
      },
      { immediate: true }
    );

    onUnmounted(() => {
      cleanup?.();
    });

    function init() {
      isMacSystem.value = detectOperatingSystem() === 'macOS';
      cleanup = useEventListener(window, 'keydown', handleKeydownEvent);
    }

    function initData() {
      searchValue.value = '';
      cursorIndex.value = 0;
      checkedItem.value = null;
      queryString.value = '';
      method.value = '';
      values.value = [];
      isWildcard.value = false;
      groupRelation.value = DEFAULT_GROUP_RELATION;
      rightFocus.value = false;
      numberInputValue.value = null;
      cascadeSelectorValue.value = [];
      cacheCheckedName.value = '';
      scopeInputValue.value = {
        key: '',
        method: 'between',
        value: [],
      };
      handleSearchChange();
    }

    function handleCheck(
      item: IFilterField,
      methodP = '',
      value = [],
      options = {
        isWildcard: false,
        groupRelation: '',
      },
      isFocus = false
    ) {
      checkedItem.value = JSON.parse(JSON.stringify(item));
      values.value = value || [];
      if (isNumberInput.value && values.value.length) {
        numberInputValue.value = isNumeric(values.value?.[0]?.id) ? values.value[0].id : null;
      }
      if (isCascade.value && values.value.length) {
        cascadeSelectorValue.value = values.value.map(item => getCascadeValueSplit(item.id));
      }
      /* 范围输入字段特殊处理 */
      if (isScopeInputKey.value) {
        // method.value = 'between';
        scopeInputValue.value = {
          key: item.name,
          method: methodP || 'between',
          value: (value || []).map(item => item.id),
        };
      } else {
        method.value = methodP || item?.methods?.[0]?.value || '';
      }
      isWildcard.value = options?.isWildcard || false;
      groupRelation.value = options?.groupRelation || DEFAULT_GROUP_RELATION;
      const index = searchLocalFields.value.findIndex(f => f.name === item.name) || 0;
      if (isTextarea.value || isTextareaWithMethods.value) {
        queryString.value = value[0]?.id || '';
      } else {
        if (cacheCheckedName.value !== item.name) {
          rightRefreshKey.value = random(8);
        }
        cacheCheckedName.value = item.name;
        if (isFocus) {
          nextTick(() => {
            valueSelectorRef.value?.focusFn?.();
            numberInputRef.value?.focus?.();
            rightFocus.value = true;
          });
        }
      }
      cursorIndex.value = index;
    }

    async function handleConfirm() {
      if (isScopeInputKey.value) {
        await promiseTimeout(300);
      } else {
        await promiseTimeout(50);
      }
      if (isTextarea.value && queryString.value) {
        const methodItem = checkedItem.value.methods[0];
        const value: IFilterItem = {
          key: { id: checkedItem.value?.name || '*', name: checkedItem.value?.alias || t('全文') },
          method: { id: methodItem?.value || EMethod.include, name: methodItem?.alias || t('包含') },
          value: [{ id: queryString.value, name: queryString.value }],
          condition: { id: ECondition.and, name: 'AND' },
        };
        emit('confirm', value);
        return;
      }
      if (
        noValueMethods.value.includes(method.value) ||
        values.value.length ||
        (isScopeInputKey.value && scopeInputValue.value.value.length) ||
        (isNumberInput.value && isNumeric(numberInputValue.value)) ||
        (isCascade.value && cascadeSelectorValue.value.length) ||
        (isTextareaWithMethods.value && queryString.value)
      ) {
        const methodName = checkedItem.value.methods.find(item => item.value === method.value)?.alias;
        const opt = {};
        if (isWildcard.value) {
          opt[WILDCARD_KEY] = true;
        }
        if (groupRelation.value) {
          opt[GROUP_RELATION_KEY] = groupRelation.value;
        }
        const value: IFilterItem = {
          key: { id: checkedItem.value.name, name: checkedItem.value.alias },
          method: { id: method.value, name: methodName || '=' },
          value: values.value,
          condition: { id: ECondition.and, name: 'AND' },
          options: opt,
        };
        /* 范围输入字段特殊处理 */
        if (isScopeInputKey.value) {
          if (scopeInputValue.value.value.length) {
            /* 操作符展示名取 alias，取不到时回退为操作符值本身 */
            const methodName = checkedItem.value.methods.find(
              item => item.value === scopeInputValue.value.method
            )?.alias;
            value.method = {
              id: scopeInputValue.value.method as EMethod,
              name: methodName || scopeInputValue.value.method,
            };
            value.value = scopeInputValue.value.value.map(item => ({ id: item, name: item }));
            emit('confirm', value);
          }
          return;
        }
        if (isNumberInput.value) {
          value.value = [{ id: numberInputValue.value, name: numberInputValue.value }];
          emit('confirm', value);
          return;
        }
        if (isCascade.value) {
          value.value = cascadeSelectorValue.value.map(item => {
            return {
              id: setCascadeValueSplit(item),
              // 级联值 name 统一使用 setCascadeValueSplit 编码，与回填/展示逻辑保持一致（原实现为 item.join('/')）
              name: setCascadeValueSplit(item),
            };
          });
          emit('confirm', value);
          return;
        }
        if (isTextareaWithMethods.value) {
          value.value = [{ id: queryString.value, name: queryString.value }];
          emit('confirm', value);
          return;
        }
        emit('confirm', value);
      } else {
        emit('confirm', null);
      }
    }
    function handleCancel() {
      emit('cancel');
    }
    function handleValueChange(v: IValue[]) {
      values.value = v;
    }
    /** 范围输入变更回调，v 为 { key, method, value } */
    function handlescopeInputValueChange(v) {
      scopeInputValue.value = v;
    }
    function handleNumberInputChange(v: number) {
      numberInputValue.value = v;
    }
    function handleCascadeSelectorChange(v: string[][]) {
      cascadeSelectorValue.value = v;
    }

    function handleKeydownEvent(event: KeyboardEvent) {
      if (event.isComposing) return;
      if (event.key === 'Escape') {
        event.preventDefault();
        handleCancel();
      } else if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        event.preventDefault();
        if (!isIntegerError.value) {
          handleConfirm();
        }
        return;
      }
      if (rightFocus.value) {
        return;
      }
      switch (event.key) {
        case 'ArrowUp': {
          // 按下上箭头键
          event.preventDefault();
          cursorIndex.value -= 1;
          if (cursorIndex.value < 0) {
            cursorIndex.value = searchLocalFields.value.length - 1;
          }
          updateSelection(cursorIndex.value);
          // enterSelectionDebounce();
          break;
        }

        case 'ArrowDown': {
          event.preventDefault();
          cursorIndex.value += 1;
          if (cursorIndex.value > searchLocalFields.value.length) {
            cursorIndex.value = 0;
          }
          updateSelection(cursorIndex.value);
          // enterSelectionDebounce();
          break;
        }
        case 'Enter': {
          event.preventDefault();
          enterSelectionDebounce(true);
          break;
        }
      }
    }
    function isElementVisible(element: HTMLElement, container: HTMLElement) {
      const elementRect = element?.getBoundingClientRect();
      const containerRect = container?.getBoundingClientRect();
      if (elementRect && containerRect) {
        return elementRect.top >= containerRect.top && elementRect.bottom <= containerRect.bottom;
      }
      return true;
    }
    function updateSelection(index: number) {
      nextTick(() => {
        const listEl = elRef.value?.querySelector('.component-top-left .options-wrap');
        const el = listEl?.children?.[index];
        if (el) {
          if (!isElementVisible(el as HTMLElement, listEl as HTMLElement)) {
            el.scrollIntoView(false);
          }
        }
      });
    }
    // 业务扩展的字段与内置选项走同一条选择路径，无需关闭面板再回填。
    function selectField(name: string) {
      const field = props.fields.find(item => item.name === name);
      if (!field) return;
      searchValue.value = '';
      handleSearchChange();
      handleCheck(field, '', [], defaultOptions(), true);
      updateSelection(cursorIndex.value);
    }
    function enterSelection(isFocus = false) {
      const item = searchLocalFields.value[cursorIndex.value];
      if (item) {
        if (item.name === '*') {
          if (!props.keyword) allInputRef.value?.focus();
        } else {
          queryString.value = '';
          handleCheck(item, '', [], defaultOptions(), isFocus);
        }
      }
    }
    function handleSearchChange() {
      /** 过滤结果变化后光标落回首项：与 initData 的初始值一致，回车可直接选中第一条命中项 */
      cursorIndex.value = 0;
      if (!searchValue.value) {
        searchLocalFields.value = props.fields.slice();
      } else {
        searchLocalFields.value = props.fields.filter(item => {
          if (!searchValue.value) {
            return true;
          }
          if (item.alias.toLocaleLowerCase().includes(searchValue.value.toLocaleLowerCase())) {
            return true;
          }
          if (item.name.toLocaleLowerCase().includes(searchValue.value.toLocaleLowerCase())) {
            return true;
          }
          return false;
        });
      }
    }
    function handleValueSelectorBlur() {
      rightFocus.value = false;
    }
    function handleSelectorFocus() {
      rightFocus.value = true;
    }
    /**
     * 获取通配符操作符
     * @param {boolean} isSearch - 是否为搜索模式
     * @returns {string} 返回通配符操作符
     * @description 根据搜索模式获取对应的通配符操作符:
     * - 非搜索模式: 返回 method.value 或默认值 'equal'
     * - 搜索模式: 从 valueSelectorFieldInfo 中匹配对应方法的 wildcardOperator,
     *   如未找到则返回第一个方法的 wildcardOperator 或默认值 'equal'
     */
    function getWildcardOperator(isSearch = false) {
      let operator = '';
      if (!isSearch) {
        operator = method.value || 'equal';
        return operator;
      }
      for (const m of valueSelectorFieldInfo.value.methods) {
        if (method.value === m.id) {
          operator = m?.wildcardOperator;
          break;
        }
      }
      if (!operator) {
        operator = valueSelectorFieldInfo.value.methods?.[0]?.wildcardOperator || 'equal';
      }
      return operator;
    }
    /**
     * 代理获取值的函数，用于处理搜索查询和数据过滤
     * @param {Object} params - 查询参数对象
     * @param {string} params.search - 搜索关键词
     * @param {number} params.limit - 限制返回结果数量
     * @param {string} params.field - 查询字段名
     * @returns {Promise<any>} 返回一个Promise，解析为查询结果数据
     *                         如果查询失败，返回空结果 {count: 0, list: []}
     */
    function getValueFnProxy(params: IGetValueFnParams): any | TGetValueFn {
      return new Promise((resolve, _reject) => {
        props
          .getValueFn({
            where: params.search
              ? [
                  {
                    key: params.field,
                    method: getWildcardOperator(!!params.search),
                    value: [params.search],
                    condition: ECondition.and,
                    options: {
                      is_wildcard: true,
                    },
                  },
                ]
              : [],
            fields: [params.field],
            limit: params.limit,
            isInit__: params?.isInit__ || false,
          })
          .then(data => {
            resolve(data);
          })
          .catch(() => {
            resolve({
              count: 0,
              list: [],
            });
          });
      });
    }

    function defaultOptions() {
      return structuredClone({
        isWildcard: wildcardItem.value?.default || false,
        groupRelation: groupRelationItem.value?.default || DEFAULT_GROUP_RELATION,
      }) as any;
    }

    function handleClearSearch() {
      searchValue.value = '';
      handleSearchChange();
    }

    /** 清空全文检索的输入内容 */
    function handleClearFullText() {
      queryString.value = '';
    }

    function handleMethodChange(value) {
      if (noValueMethods.value.includes(value)) {
        values.value = [];
        groupRelation.value = groupRelationItem.value?.default || DEFAULT_GROUP_RELATION;
        isWildcard.value = wildcardItem.value?.default || false;
      }
    }

    /** 文本输入框键盘事件：Ctrl/Cmd + Enter 触发确认 */
    function handleTextAreaKeydown(_v, event: KeyboardEvent) {
      if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) {
        handleConfirm();
      }
    }

    return {
      checkedItem,
      queryString,
      method,
      wildcardItem,
      groupRelationItem,
      isWildcard,
      groupRelation,
      rightRefreshKey,
      valueSelectorFieldInfo,
      values,
      searchValue,
      isIntegerError,
      searchLocalFields,
      cursorIndex,
      isMacSystem,
      isNumberInput,
      placeholderStr,
      scopeInputValue,
      notValueOfMethod,
      isScopeInputKey,
      isTextarea,
      isTextareaWithMethods,
      isFullText,
      numberInputValue,
      cascadeSelectorValue,
      isCascade,
      scopeInputType,
      getValueFnProxy,
      handleValueChange,
      handlescopeInputValueChange,
      handleValueSelectorBlur,
      handleSelectorFocus,
      handleSearchChangeDebounce,
      selectField,
      handleCheck,
      handleConfirm,
      handleCancel,
      defaultOptions,
      handleClearSearch,
      handleClearFullText,
      handleMethodChange,
      handleNumberInputChange,
      handleCascadeSelectorChange,
      handleTextAreaKeydown,
      t,
    };
  },
  render() {
    const rightRender = () => {
      if (this.isTextarea) {
        return [
          <div
            key={'all'}
            class='form-item'
          >
            <div class='form-item-label mt-16'>
              <span class='left'>{this.t('检索内容')}</span>
              {this.isFullText && (
                <span class='right'>
                  <Button
                    class='clear-full-text-btn'
                    disabled={!this.queryString}
                    text
                    onClick={this.handleClearFullText}
                  >
                    {this.t('清空')}
                  </Button>
                </span>
              )}
            </div>
            <div class='form-item-content mt-8'>
              <Input
                ref={'allInput'}
                v-model={this.queryString}
                maxlength={this.isFullText ? this.fullTextMaxlength : undefined}
                placeholder={this.t('请输入')}
                rows={15}
                showWordLimit={this.isFullText && !!this.fullTextMaxlength}
                type={'textarea'}
                onKeydown={this.handleTextAreaKeydown}
              />
            </div>
          </div>,
        ];
      }
      return this.checkedItem
        ? [
            !this.isScopeInputKey && (
              <div
                key={'method'}
                class='form-item mt-34'
              >
                <div class='form-item-label'>{this.t('条件')}</div>
                <div class='form-item-content mt-6'>
                  <Select
                    ext-cls={'method-select'}
                    v-model={this.method}
                    popoverOptions={{
                      boundary: 'parent',
                    }}
                    clearable={false}
                    onChange={this.handleMethodChange}
                  >
                    {this.checkedItem.methods.map(item => (
                      <Select.Option
                        id={item.value}
                        key={item.value}
                        name={item.alias}
                      />
                    ))}
                  </Select>
                </div>
              </div>
            ),
            !this.notValueOfMethod && (
              <>
                <div
                  key={'value'}
                  class={['form-item', this.isScopeInputKey ? 'mt-34' : 'mt-16']}
                >
                  <div class='form-item-label'>
                    <span class='left'>{this.t('检索值')}</span>
                    {!!this.wildcardItem && (
                      <span class='right'>
                        <Checkbox
                          v-model={this.isWildcard}
                          // onChange={this.handleIsWildcardChange}
                        >
                          {this.wildcardItem?.label || '使用通配符'}
                        </Checkbox>
                      </span>
                    )}
                  </div>
                  <div class='form-item-content mt-6'>
                    {(() => {
                      if (this.isScopeInputKey) {
                        return (
                          <ScopeInput
                            key={this.rightRefreshKey}
                            fieldInfo={
                              {
                                field: this.checkedItem.name,
                                alias: this.checkedItem.alias,
                                unit: this.checkedItem?.unit || '',
                              } as any
                            }
                            styleType={'form'}
                            type={this.scopeInputType}
                            value={this.scopeInputValue as INormalWhere}
                            onChange={this.handlescopeInputValueChange}
                          />
                        );
                      }
                      if (this.isNumberInput) {
                        return (
                          <Input
                            key={this.rightRefreshKey}
                            ref='numberInput'
                            modelValue={this.numberInputValue}
                            type={'number'}
                            onBlur={this.handleValueSelectorBlur}
                            onFocus={this.handleSelectorFocus}
                            onKeydown={this.handleTextAreaKeydown}
                            onUpdate:modelValue={this.handleNumberInputChange}
                          />
                        );
                      }
                      if (this.isCascade) {
                        return (
                          <CascadeSelector
                            fieldInfo={this.valueSelectorFieldInfo}
                            getValueFn={this.getValueFnProxy}
                            modelValue={this.cascadeSelectorValue}
                            onToggle={v => {
                              if (v) {
                                this.handleSelectorFocus();
                              } else {
                                this.handleValueSelectorBlur();
                              }
                            }}
                            onUpdate:modelValue={this.handleCascadeSelectorChange}
                          />
                        );
                      }
                      if (this.isTextareaWithMethods) {
                        return (
                          <Input
                            ref={'allInput'}
                            v-model={this.queryString}
                            placeholder={this.t('请输入')}
                            rows={5}
                            type={'textarea'}
                            onBlur={this.handleValueSelectorBlur}
                            onFocus={this.handleSelectorFocus}
                            onKeydown={this.handleTextAreaKeydown}
                          />
                        );
                      }
                      return (
                        <ValueTagSelector
                          key={this.rightRefreshKey}
                          ref='valueSelector'
                          fieldInfo={this.valueSelectorFieldInfo}
                          getValueFn={this.getValueFnProxy}
                          limit={this.limit}
                          loadDelay={this.loadDelay}
                          /* 按当前选中的操作符给出对应的输入提示（如「等于」与「包含」提示不同） */
                          placeholder={this.placeholderStr || ''}
                          value={this.values}
                          autoFocus
                          onChange={this.handleValueChange}
                          onSelectorBlur={this.handleValueSelectorBlur}
                          onSelectorFocus={this.handleSelectorFocus}
                        />
                      );
                    })()}
                  </div>
                  {this.isIntegerError ? <div class='error-msg'>{this.t('仅支持输入数值类型')}</div> : undefined}
                </div>
                {!!this.groupRelationItem && (
                  <div
                    key='group_relation'
                    class='form-item mt-16'
                  >
                    <div class='form-item-label'>{this.groupRelationItem?.label || '组件关系'}</div>
                    <div class='form-item-content mt-6'>
                      <Radio.Group v-model={this.groupRelation}>
                        {this.groupRelationItem?.children?.map(g => (
                          <Radio
                            key={g.value}
                            label={g.value}
                          />
                        ))}
                      </Radio.Group>
                    </div>
                  </div>
                )}
              </>
            ),
          ]
        : undefined;
    };
    return (
      <div
        ref='el'
        class='vue3_retrieval-filter__ui-selector-options-component'
      >
        <div class='component-top'>
          <div class='component-top-left'>
            <div class='search-wrap'>
              <Input
                ref='searchInput'
                v-model={this.searchValue}
                behavior='simplicity'
                clearable={true}
                placeholder={this.t('请输入 关键字')}
                stopPropagation={false}
                onClear={this.handleSearchChangeDebounce}
                onInput={this.handleSearchChangeDebounce}
              >
                {{
                  prefix: () => <span class='icon-monitor icon-mc-search' />,
                }}
              </Input>
            </div>
            <div class='options-wrap'>
              {this.searchLocalFields.length ? (
                this.searchLocalFields.map((item, index) => {
                  // const { title, subtitle } = getTitleAndSubtitle(item.alias);
                  const title = item.alias;
                  const subtitleStr = item.name;
                  return (
                    <div
                      key={item.name}
                      class={[
                        'option',
                        { checked: this.checkedItem?.name === item.name },
                        { cursor: index === this.cursorIndex },
                      ]}
                      onClick={() => {
                        this.handleCheck(item, '', [], this.defaultOptions(), true);
                      }}
                    >
                      <span
                        style={{
                          background: fieldTypeMap[item.type]?.bgColor || fieldTypeMap.other.bgColor,
                          color: fieldTypeMap[item.type]?.color || fieldTypeMap.other.color,
                        }}
                        class='option-icon'
                      >
                        {item.name === '*' ? (
                          <span class='option-icon-xing'>*</span>
                        ) : (
                          <span
                            class={[fieldTypeMap[item.type]?.icon || fieldTypeMap.other.icon, 'option-icon-icon']}
                          />
                        )}
                      </span>
                      <span
                        class='option-name-title'
                        v-overflow-tips
                      >
                        {title}
                      </span>
                      {!!subtitleStr && item.name !== '*' && subtitleStr !== title && (
                        <span
                          class='option-name-subtitle'
                          v-overflow-tips
                        >
                          （{subtitleStr}）
                        </span>
                      )}
                    </div>
                  );
                })
              ) : (
                <EmptyStatus
                  type={this.searchValue ? 'search-empty' : 'empty'}
                  onOperation={this.handleClearSearch}
                />
              )}
            </div>
            {this.$slots.fieldFooter?.({ selectField: this.selectField })}
          </div>
          <div class='component-top-right'>{rightRender()}</div>
        </div>
        <div class='component-bottom'>
          <span class='desc-item'>
            <span class='desc-item-icon mr-2'>
              <span class='icon-monitor icon-mc-arrow-down up' />
            </span>
            <span class='desc-item-icon'>
              <span class='icon-monitor icon-mc-arrow-down' />
            </span>
            <span class='desc-item-name'>{this.t('移动光标')}</span>
          </span>
          <span class='desc-item'>
            <span class='desc-item-box'>Enter</span>
            <span class='desc-item-name'>{this.t('选中')}</span>
          </span>
          <span class='desc-item'>
            <span class='desc-item-box'>Esc</span>
            <span class='desc-item-name'>{this.t('收起查询')}</span>
          </span>
          <span class='desc-item'>
            <span class='desc-item-box'>{`${this.isMacSystem ? 'Cmd' : 'Ctrl'}+Enter`}</span>
            <span class='desc-item-name'>{this.t('提交查询')}</span>
          </span>
          <div class='operate-btns'>
            <Button
              class='mr-8'
              disabled={this.isIntegerError}
              theme='primary'
              onClick={() => {
                this.handleConfirm();
              }}
            >
              {`${this.t('确定')} ${this.isMacSystem ? 'Cmd' : 'Ctrl'} + Enter`}
            </Button>
            <Button onClick={() => this.handleCancel()}>{`${this.t('取消')}`}</Button>
          </div>
        </div>
      </div>
    );
  },
});
