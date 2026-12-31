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
import { type PropType, defineComponent } from 'vue';

import { Select } from 'bkui-vue';

import {
  type RemindReceiver,
  type RemindReceiverOption,
  useIssueRemindReceivers,
} from '../composables/use-issue-remind-receivers';

import './issue-remind-receivers-field.scss';

/** 超时通知提醒人模块句柄 */
export interface IssueRemindReceiversFieldHandle {
  reset: () => void;
}

interface SelectInstance {
  hidePopover?: () => void;
}

interface SelectTagItem {
  label?: number | string;
  value?: string;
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
    /** Select 组件实例 */
    let selectorRef: null | SelectInstance = null;

    /** 记录 Select 组件实例 */
    function setSelectorRef(el: unknown) {
      selectorRef = (el as null | SelectInstance) ?? null;
    }

    /** 渲染自定义人员/通知组标签 */
    function renderTag(item: SelectTagItem) {
      const key = item.value === null || item.value === undefined ? '' : String(item.value);
      const receiver = reminders.getReceiverByKey(key);
      const type = receiver?.type || (key.startsWith('group:') ? 'group' : 'user');
      const name = receiver ? reminders.getReceiverName(receiver) : item.label ?? key;
      return (
        <span class='issue-remind-receivers-field__tag'>
          <i
            class={[
              'icon-monitor',
              type === 'group' ? 'icon-mc-user-group' : 'icon-mc-user-one',
              'issue-remind-receivers-field__tag-icon',
            ]}
          />
          <span class='issue-remind-receivers-field__tag-name'>{name}</span>
        </span>
      );
    }

    /** 渲染提醒人候选项 */
    function renderOption(option: RemindReceiverOption) {
      const selected = reminders.isSelected(option);
      return (
        <Select.Option
          id={option.key}
          key={option.key}
          name={option.name}
        >
          <span class={['issue-remind-receivers-field__option', { 'is-selected': selected }]}>
            <span class='issue-remind-receivers-field__option-name'>{option.name}</span>
            {selected ? (
              <i class='icon-monitor icon-mc-check-small issue-remind-receivers-field__option-check' />
            ) : undefined}
          </span>
        </Select.Option>
      );
    }

    /** 重置下拉搜索与展开状态 */
    function reset() {
      selectorRef?.hidePopover?.();
      reminders.reset();
    }

    return {
      ...reminders,
      setSelectorRef,
      renderTag,
      renderOption,
      reset,
    };
  },
  render() {
    return (
      <div class='issue-remind-receivers-field'>
        <div class='issue-remind-receivers-field__label'>{this.t('超时通知提醒人')}</div>
        <Select
          ref={this.setSelectorRef}
          class='issue-remind-receivers-field__select'
          v-slots={{
            default: () => this.options.map(option => this.renderOption(option)),
            tagRender: (item: SelectTagItem) => this.renderTag(item),
          }}
          popoverOptions={{
            extCls: 'issue-remind-receivers-field-popover',
            width: 400,
          }}
          autoHeight={true}
          clearable={false}
          filterable={true}
          filterOption={() => true}
          loading={this.isLoading}
          modelValue={this.selectedKeyList}
          multiple={true}
          multipleMode='tag'
          noDataText={this.noDataText}
          placeholder={this.t('请选择通知接收人，可多选')}
          scrollHeight={192}
          scrollLoading={this.loadingMoreUsers}
          searchPlaceholder=''
          showSelectedIcon={false}
          onScroll-end={this.loadMoreUsers}
          onSearch-change={this.handleSearchChange}
          onToggle={this.handleToggle}
          onUpdate:modelValue={this.handleSelectedKeysChange}
        />
      </div>
    );
  },
});
