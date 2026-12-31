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
import { type PropType, defineComponent, getCurrentInstance, shallowRef, watch } from 'vue';

import { DatePicker } from 'bkui-vue';

import { isDateTimeDisabled, normalizePickerValue, parseDateTimeToUnix } from '../../utils/time';
import { usePickerNowButton } from './use-picker-now-button';

import './date-time-picker.scss';

const PICKER_POPPER_CLASS = 'alarm-center-date-time-picker-popper';

export interface DateTimePickerHandle {
  focus: () => void;
}

export default defineComponent({
  name: 'DateTimePicker',
  props: {
    /** 日期时间值（本地时区文本 YYYY-MM-DD HH:mm） */
    modelValue: {
      type: String,
      default: '',
    },
    /** 占位文案 */
    placeholder: {
      type: String,
      default: undefined,
    },
    /** 是否简洁模式 */
    behavior: {
      type: String as PropType<'' | 'simplicity'>,
      default: '',
    },
    /** DatePicker 自定义样式类 */
    pickerClass: {
      type: String,
      default: '',
    },
    /** 自定义禁用日期规则，不传时默认限制今天起 181 天内 */
    disabledDate: {
      type: Function as PropType<(value: Date | number) => boolean>,
      default: undefined,
    },
  },
  emits: {
    'update:modelValue': (value: string) => typeof value === 'string',
    confirm: (value: string) => typeof value === 'string',
    openChange: (open: boolean) => typeof open === 'boolean',
  },
  setup(props, { emit }) {
    const instanceUid = getCurrentInstance()?.uid ?? Math.random().toString(36).slice(2, 10);
    const uniquePopperClass = `${PICKER_POPPER_CLASS}-${instanceUid}`;
    const popperClass = `${PICKER_POPPER_CLASS} ${uniquePopperClass}`;
    usePickerNowButton(uniquePopperClass);
    /** 日历草稿值（点击确定后才向外提交） */
    const draft = shallowRef(props.modelValue || '');
    /** 日期选择器实例 */
    let pickerRef: null | { focus?: () => void } = null;
    /** 选择器是否处于展开状态 */
    let pickerOpen = false;
    /** 本次展开是否已点击确定 */
    let confirmed = false;

    /** 记录日期选择器实例 */
    function setPickerRef(el: unknown) {
      pickerRef = (el as null | { focus?: () => void }) ?? null;
    }

    /** 同步外部值到草稿 */
    function syncDraftFromProps() {
      draft.value = props.modelValue || '';
    }

    watch(
      () => props.modelValue,
      () => {
        syncDraftFromProps();
      }
    );

    /** 日历中选择时间：仅更新草稿 */
    function handleChange(value: unknown) {
      draft.value = normalizePickerValue(value);
    }

    /** 点击确定：确认后向外提交 */
    function handleConfirm() {
      const text = draft.value.trim();
      const nextUnix = parseDateTimeToUnix(text);
      if (nextUnix === null) return;
      confirmed = true;
      if (text !== (props.modelValue || '')) {
        emit('update:modelValue', text);
      }
      emit('confirm', text);
    }

    /** 日历展开/关闭：未点确定关闭时丢弃草稿并恢复原值 */
    function handleOpenChange(open: boolean) {
      emit('openChange', open);
      if (open) {
        pickerOpen = true;
        confirmed = false;
        syncDraftFromProps();
        return;
      }
      if (!pickerOpen) return;
      pickerOpen = false;
      window.setTimeout(() => {
        if (confirmed) {
          confirmed = false;
          return;
        }
        syncDraftFromProps();
      }, 0);
    }

    /** 判断日期是否禁用 */
    function handleDisabledDate(value: Date | number) {
      if (props.disabledDate) return props.disabledDate(value);
      return isDateTimeDisabled(value);
    }

    /** 打开日期选择面板 */
    function focus() {
      pickerRef?.focus?.();
    }

    return {
      draft,
      popperClass,
      setPickerRef,
      handleChange,
      handleConfirm,
      handleOpenChange,
      handleDisabledDate,
      focus,
    };
  },
  render() {
    return (
      <DatePicker
        ref={this.setPickerRef}
        class={this.pickerClass || undefined}
        appendToBody={true}
        behavior={this.behavior || undefined}
        clearable={false}
        disabledDate={this.handleDisabledDate}
        extPopoverCls={this.popperClass}
        format='yyyy-MM-dd HH:mm'
        modelValue={this.draft}
        placeholder={this.placeholder}
        placement='bottom-start'
        type='datetime'
        onChange={this.handleChange}
        onOpen-change={this.handleOpenChange}
        onPick-success={this.handleConfirm}
      />
    );
  },
});
