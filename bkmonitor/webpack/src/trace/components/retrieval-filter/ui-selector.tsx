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

import { isEn } from '../../i18n/i18n';
import { defineComponent, onUnmounted, shallowRef, useTemplateRef, watch } from 'vue';

import { useEventListener } from '@vueuse/core';
import { useI18n } from 'vue-i18n';
import { useTippy } from 'vue-tippy';

import AutoWidthInput from './auto-width-input';
import KvTag from './kv-tag';
import { type IFilterItem, ECondition, EFieldType, EMethod, UI_SELECTOR_EMITS, UI_SELECTOR_PROPS } from './typing';
import UiSelectorOptions from './ui-selector-options';
import { getBytesDisplay, getDurationDisplay, isElementVisibleAndUnobstructed, triggerShallowRef } from './utils';

import type { TBytesBaseUnit } from './bytes-scope-input-utils';
import type { TDurationBaseUnit } from './duration-input-utils';

import './ui-selector.scss';
export default defineComponent({
  name: 'UiSelector',
  props: UI_SELECTOR_PROPS,
  emits: UI_SELECTOR_EMITS,
  setup(props, { emit }) {
    const { t } = useI18n();

    const elRef = useTemplateRef<HTMLDivElement>('el');
    const selectorRef = useTemplateRef<HTMLDivElement>('selector');

    const showSelector = shallowRef(false);
    const localValue = shallowRef<IFilterItem[]>([]);
    const popoverInstance = shallowRef(null);
    const updateActive = shallowRef(-1);
    const inputValue = shallowRef('');
    const inputFocus = shallowRef(false);
    /**
     * 面板是否禁止自动聚焦内部字段搜索框：聚焦主输入框唤起时为 true，点击「添加条件」时为 false。
     * 仅当调用方开启 fieldSearchAutoFocus（如 RUM）时才有此行为，避免其它依赖「默认预选第一个字段」的入口回归
     */
    const suppressSearchFieldFocus = shallowRef(false);
    let cleanup = () => {};

    init();
    watch(
      () => props.value,
      val => {
        const valueStr = JSON.stringify(val);
        const localValueStr = JSON.stringify(localValue.value);
        if (valueStr !== localValueStr) {
          localValue.value = structuredClone(props.value);
        }
      },
      { immediate: true }
    );
    watch(
      () => props.clearKey,
      () => {
        handleClear();
      }
    );

    function init() {
      if (props.hasShortcutKey) {
        cleanup = useEventListener(window, 'keydown', handleKeyDownSlash);
      }
    }

    onUnmounted(() => {
      cleanup?.();
    });

    async function handleShowSelect(event: MouseEvent) {
      if (popoverInstance.value) {
        destroyPopoverInstance();
        return;
      }
      popoverInstance.value = useTippy(event.target as any, {
        content: () => selectorRef.value,
        trigger: 'click',
        placement: 'bottom-start',
        theme: 'light common-monitor padding-0',
        arrow: true,
        appendTo: document.body,
        zIndex: props.zIndex,
        maxWidth: 720,
        offset: [0, 4],
        interactive: true,
        onHidden: () => {
          destroyPopoverInstance();
          cleanup = useEventListener(window, 'keydown', handleKeyDownSlash);
        },
      });
      popoverInstance.value?.show();
      showSelector.value = true;
    }

    function destroyPopoverInstance() {
      popoverInstance.value?.hide();
      popoverInstance.value?.destroy();
      popoverInstance.value = null;
      showSelector.value = false;
    }

    /**
     * 处理添加按钮点击事件
     * @param {MouseEvent} event - 鼠标事件对象
     * @description
     * 1. 阻止事件冒泡
     * 2. 重置激活状态为-1
     * 3. 创建自定义事件对象,将currentTarget作为target
     * 4. 显示选择器
     * 5. 隐藏输入框
     */
    function handleAdd(event: MouseEvent) {
      event.stopPropagation();
      updateActive.value = -1;
      suppressSearchFieldFocus.value = false;
      const customEvent = {
        ...event,
        target: event.currentTarget,
      };
      handleShowSelect(customEvent);
      hideInput();
    }

    /**
     * @description 清空
     */
    /**
     * 清空选择器的值并重置状态
     * @param {MouseEvent} event - 鼠标事件对象
     * @description
     * 1. 阻止事件冒泡
     * 2. 清空本地选中值
     * 3. 重置激活状态为-1
     * 4. 隐藏输入框
     * 5. 触发change事件回调
     */
    function handleClear(event?: MouseEvent) {
      event?.stopPropagation?.();
      localValue.value = [];
      updateActive.value = -1;
      hideInput();
      handleChange();
    }

    function hideInput() {
      inputFocus.value = false;
      inputValue.value = '';
    }

    function handleChange() {
      emit('change', localValue.value);
    }

    /**
     * 处理斜杠键按下事件
     * 当按下斜杠键且输入框为空且选择器未显示时,触发组件点击事件并执行清理
     * @param {KeyboardEvent} event 键盘事件对象
     */
    function handleKeyDownSlash(event) {
      if (
        event.key === '/' &&
        !inputValue.value &&
        !showSelector.value &&
        !['BK-WEWEB', 'INPUT'].includes(event.target?.tagName) &&
        isElementVisibleAndUnobstructed(elRef.value)
      ) {
        event.preventDefault();
        handleClickComponent();
        cleanup();
      }
    }

    /**
     * 处理组件点击事件
     * @param {MouseEvent} event - 鼠标事件对象
     * @description
     * 1. 阻止事件冒泡
     * 2. 重置更新激活状态为 -1
     * 3. 设置输入框焦点状态为 true
     * 4. 获取占位符元素并创建自定义事件
     * 5. 触发显示选择器的处理函数
     */
    function handleClickComponent(event?: MouseEvent) {
      if (props.readonly) {
        return;
      }
      event?.stopPropagation();
      updateActive.value = -1;
      inputFocus.value = true;
      suppressSearchFieldFocus.value = !!props.fieldSearchAutoFocus;
      const el = elRef.value.querySelector('.kv-placeholder');
      const customEvent = {
        ...event,
        target: el,
      };
      handleShowSelect(customEvent);
      // setTimeout(() => {
      //   inputFocus.value = true;
      // }, 300);
    }

    function handleCancel() {
      destroyPopoverInstance();
      hideInput();
    }
    /**
     * 处理确认选择的过滤项
     * @param {IFilterItem} value - 选中的过滤项值
     * @description
     * 1. 深拷贝当前本地值
     * 2. 如果存在更新索引,则替换对应位置的值,否则追加到末尾
     * 3. 更新本地值
     * 4. 销毁弹出层实例
     * 5. 隐藏输入框
     * 6. 触发变更回调
     */
    function handleConfirm(value: IFilterItem) {
      const localValueV = structuredClone(localValue.value);
      if (value) {
        if (updateActive.value > -1) {
          localValueV.splice(updateActive.value, 1, value);
        } else {
          localValueV.push(value);
        }
      }
      localValue.value = localValueV;
      destroyPopoverInstance();
      hideInput();
      handleChange();
    }

    function handleBlur() {
      inputFocus.value = false;
      if (!inputValue.value) {
        hideInput();
      }
    }
    function handleEnter() {
      if (inputValue.value) {
        const allItem = props.fields.find(item => item.type === EFieldType.all);
        const methodItem = allItem?.methods?.[0];
        /** 与面板内全文输入保持一致：调用方限制了字数上限时，主输入框回车也按同一上限截断 */
        const input = props.fullTextMaxlength ? inputValue.value.slice(0, props.fullTextMaxlength) : inputValue.value;
        localValue.value.push({
          key: {
            id: allItem?.name || '*',
            name: allItem?.alias || t('全文'),
          },
          value: [{ id: input, name: input }],
          method: { id: methodItem?.value || EMethod.include, name: methodItem?.alias || t('包含') },
          condition: { id: ECondition.and, name: 'AND' },
        });
        triggerShallowRef(localValue);
        inputValue.value = '';
        destroyPopoverInstance();
        // setTimeout(() => {
        //   handleClickComponent();
        // }, 50);
        handleChange();
      }
    }
    function handleInput(v: string) {
      inputValue.value = v;
    }
    function handleDeleteTag(index: number) {
      localValue.value.splice(index, 1);
      triggerShallowRef(localValue);
      handleChange();
      handleCancel();
    }
    function handleHideTag(index: number) {
      let hide = false;
      if (typeof localValue.value[index]?.hide === 'boolean') {
        hide = !localValue.value[index].hide;
      } else {
        hide = true;
      }
      localValue.value.splice(index, 1, {
        ...localValue.value[index],
        hide,
      });
      triggerShallowRef(localValue);
      handleChange();
    }
    function handleUpdateTag(event: MouseEvent, index: number) {
      if (props.readonly) {
        return;
      }
      event.stopPropagation();
      updateActive.value = index;
      const customEvent = {
        ...event,
        target: event.currentTarget,
      };
      handleShowSelect(customEvent);
      hideInput();
    }

    /** 耗时 / 字节量字段的已选值需按单位格式化展示，其余字段返回 undefined 走默认展示 */
    function getScopeValueDisplay(id: string, value: Array<number | string>, baseUnit?: string) {
      const type = props.fields.find(item => item.name === id)?.type;
      /** 原始值以字段自身的基础单位存储，不同字段单位可能不同（如 μs / ms、B / KiB），需按 baseUnit 换算后再展示 */
      if (type === EFieldType.bytesScope) {
        return getBytesDisplay(value, (baseUnit || 'B') as TBytesBaseUnit);
      }
      if (type === EFieldType.duration) {
        return getDurationDisplay(value, (baseUnit || 'μs') as TDurationBaseUnit);
      }
      return undefined;
    }

    return {
      inputValue,
      showSelector,
      localValue,
      updateActive,
      inputFocus,
      suppressSearchFieldFocus,
      handleBlur,
      handleEnter,
      handleInput,
      handleAdd,
      handleCancel,
      handleConfirm,
      handleDeleteTag,
      handleHideTag,
      handleUpdateTag,
      handleClickComponent,
      getScopeValueDisplay,
      t,
    };
  },
  render() {
    return (
      <div
        ref='el'
        class='vue3_retrieval-filter__ui-selector-component'
        onClick={this.handleClickComponent}
      >
        {!this.readonly && (
          <div onClick={this.handleAdd}>
            <div class='add-btn'>
              <span class='icon-monitor icon-mc-add' />
              <span class='add-text'>{this.t('添加条件')}</span>
            </div>
          </div>
        )}
        {this.localValue.map((item, index) => {
          const fieldInfo = this.fields.find(field => field.name === item.key.id) || null;
          const scopeValue = this.getScopeValueDisplay(
            item.key.id,
            item.value.map(item => item.id),
            fieldInfo?.unit
          );
          return (
            <KvTag
              key={`${index}_kv`}
              fieldInfo={fieldInfo}
              hasTagDelete={!this.readonly}
              hasTagHidden={this.readonly ? false : this.hasTagHidden}
              tagValueDisplayFormatter={this.tagValueDisplayFormatter}
              value={item}
              onDelete={() => this.handleDeleteTag(index)}
              onHide={() => this.handleHideTag(index)}
              onUpdate={event => this.handleUpdateTag(event, index)}
            >
              {{
                value: scopeValue ? () => <span class='value-name'>{scopeValue}</span> : undefined,
              }}
            </KvTag>
          );
        })}
        {this.hasShortcutKey && !this.readonly && (
          <div class={['kv-placeholder', { 'is-en': isEn }]}>
            <AutoWidthInput
              height={40}
              isFocus={this.inputFocus}
              placeholder={this.placeholder || `${this.t('快捷键 / ，可直接输入')}`}
              value={this.inputValue}
              onBlur={this.handleBlur}
              onEnter={this.handleEnter}
              onInput={this.handleInput}
            />
          </div>
        )}

        <div style='display: none;'>
          <div ref='selector'>
            <UiSelectorOptions
              fields={this.fields}
              fieldSearchAutoFocus={this.fieldSearchAutoFocus}
              suppressSearchFieldFocus={this.suppressSearchFieldFocus}
              fullTextMaxlength={this.fullTextMaxlength}
              getValueFn={this.getValueFn}
              keyword={this.inputValue}
              limit={this.limit}
              loadDelay={this.loadDelay}
              noValueOfMethods={this.noValueOfMethods}
              show={this.showSelector}
              value={this.localValue?.[this.updateActive]}
              onCancel={this.handleCancel}
              onConfirm={this.handleConfirm}
            />
          </div>
        </div>
      </div>
    );
  },
});
