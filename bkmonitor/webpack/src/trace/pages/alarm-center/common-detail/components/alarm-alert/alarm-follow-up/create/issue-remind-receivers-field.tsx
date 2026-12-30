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
import { type PropType, defineComponent, nextTick, onBeforeUnmount, onMounted } from 'vue';

import { type RemindReceiver, type RemindReceiverOption, useIssueRemindReceivers } from '../composables/use-issue-remind-receivers';

import './issue-remind-receivers-field.scss';

/** 下拉箭头路径（与【关联已有 Issue】选择框箭头保持一致） */
const ARROW_ICON_PATH = 'M288 448L336 400 512 576 688 400 736 448 512 672z';

/** 超时通知提醒人模块句柄 */
export interface IssueRemindReceiversFieldHandle {
  reset: () => void;
}

export default defineComponent({
  name: 'IssueRemindReceiversField',
  props: {
    /** 已选提醒人列表 */
    modelValue: {
      type: Array as PropType<RemindReceiver[]>,
      default: () => [],
    },
  },
  emits: {
    'update:modelValue': (value: RemindReceiver[]) => Array.isArray(value),
  },
  setup(props, { emit }) {
    const reminders = useIssueRemindReceivers({
      value: () => props.modelValue || [],
      onChange: value => emit('update:modelValue', value),
    });
    let rootEl: HTMLElement | null = null;
    let searchInputEl: HTMLInputElement | null = null;

    /** 记录根节点用于点击外部关闭 */
    function setRootEl(el: unknown) {
      rootEl = (el as HTMLElement | null) ?? null;
    }

    /** 记录搜索输入框用于展开时聚焦 */
    function setSearchInputEl(el: unknown) {
      searchInputEl = (el as HTMLInputElement | null) ?? null;
    }

    /** 点击选择框切换下拉 */
    function handleSelectClick() {
      reminders.toggleDropdown();
      if (reminders.open.value) {
        nextTick(() => searchInputEl?.focus());
      }
    }

    /** 移除已选提醒人 */
    function handleRemoveReceiver(event: MouseEvent, index: number) {
      event.stopPropagation();
      reminders.removeReceiver(index);
    }

    /** 切换候选项选中态 */
    function handleToggleOption(option: RemindReceiverOption) {
      reminders.toggleReceiver(option);
      nextTick(() => searchInputEl?.focus());
    }

    /** 搜索框回车/ESC 处理 */
    function handleSearchKeydown(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        event.preventDefault();
        event.stopPropagation();
        reminders.closeDropdown();
      }
    }

    /** 点击外部关闭下拉 */
    function handleDocumentMousedown(event: MouseEvent) {
      if (!reminders.open.value) return;
      const target = event.target as Node | null;
      if (target && rootEl?.contains(target)) return;
      reminders.closeDropdown();
    }

    onMounted(() => {
      document.addEventListener('mousedown', handleDocumentMousedown);
    });

    onBeforeUnmount(() => {
      document.removeEventListener('mousedown', handleDocumentMousedown);
    });

    /** 重置下拉搜索与展开状态 */
    function reset() {
      reminders.reset();
    }

    /** 渲染候选项 */
    function renderOption(option: RemindReceiverOption) {
      const selected = reminders.isSelected(option);
      return (
        <div
          key={option.key}
          class={['issue-remind-receivers-field__option', { 'is-selected': selected }]}
          aria-selected={selected}
          role='option'
          onClick={() => handleToggleOption(option)}
        >
          <span class='issue-remind-receivers-field__option-name'>{option.name}</span>
          {selected ? <i class='icon-monitor icon-mc-check-small issue-remind-receivers-field__option-check' /> : undefined}
        </div>
      );
    }

    return {
      ...reminders,
      setRootEl,
      setSearchInputEl,
      handleSelectClick,
      handleRemoveReceiver,
      handleToggleOption,
      handleSearchKeydown,
      reset,
      renderOption,
    };
  },
  render() {
    const selected = this.modelValue || [];
    return (
      <div
        ref={this.setRootEl}
        class='issue-remind-receivers-field'
      >
        <div class='issue-remind-receivers-field__label'>{this.t('超时通知提醒人')}</div>
        <div
          class={['issue-remind-receivers-field__select', { 'is-open': this.open }]}
          aria-expanded={this.open}
          aria-haspopup='listbox'
          role='combobox'
          onClick={this.handleSelectClick}
        >
          <div class='issue-remind-receivers-field__tags'>
            {selected.map((receiver, index) => (
              <span
                key={this.getReceiverKey(receiver)}
                class='issue-remind-receivers-field__tag'
              >
                <i
                  class={[
                    'icon-monitor',
                    receiver.type === 'user' ? 'icon-mc-user-one' : 'icon-mc-user-group',
                    'issue-remind-receivers-field__tag-icon',
                  ]}
                />
                <span class='issue-remind-receivers-field__tag-name'>{this.getReceiverName(receiver)}</span>
                <i
                  class='icon-monitor icon-mc-close issue-remind-receivers-field__tag-close'
                  onClick={(event: MouseEvent) => this.handleRemoveReceiver(event, index)}
                />
              </span>
            ))}
            {selected.length === 0 ? (
              <span class='issue-remind-receivers-field__placeholder'>{this.t('请选择通知接收人，可多选')}</span>
            ) : undefined}
          </div>
          <span class={['issue-remind-receivers-field__arrow', { 'is-open': this.open }]}>
            <svg
              style={{
                width: '1em',
                height: '1em',
                verticalAlign: 'middle',
                fill: 'currentcolor',
                overflow: 'hidden',
              }}
              viewBox='0 0 1024 1024'
              xmlns='http://www.w3.org/2000/svg'
            >
              <path d={ARROW_ICON_PATH} />
            </svg>
          </span>
        </div>
        {this.open ? (
          <div
            class='issue-remind-receivers-field__dropdown'
            onClick={(event: MouseEvent) => event.stopPropagation()}
          >
            <div class='issue-remind-receivers-field__search'>
              <i class='icon-monitor icon-mc-search issue-remind-receivers-field__search-icon' />
              <input
                ref={this.setSearchInputEl}
                class='issue-remind-receivers-field__search-input'
                aria-label={this.t('搜索')}
                autocomplete='off'
                spellcheck={false}
                value={this.keyword}
                onInput={this.handleKeywordInput}
                onKeydown={this.handleSearchKeydown}
              />
            </div>
            <div
              class='issue-remind-receivers-field__options'
              role='listbox'
              onScroll={this.handleOptionsScroll}
            >
              {this.options.length ? (
                <>
                  {this.options.map(option => this.renderOption(option))}
                  {this.loadingMoreUsers ? (
                    <div class='issue-remind-receivers-field__status'>{this.t('加载中...')}</div>
                  ) : undefined}
                </>
              ) : (
                <div class='issue-remind-receivers-field__status'>
                  {this.isLoading ? this.t('加载中...') : this.t('无数据')}
                </div>
              )}
            </div>
          </div>
        ) : undefined}
      </div>
    );
  },
});
