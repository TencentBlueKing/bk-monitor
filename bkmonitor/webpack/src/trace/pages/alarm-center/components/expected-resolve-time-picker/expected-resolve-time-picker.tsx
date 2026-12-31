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
import { type PropType, defineComponent, nextTick, onMounted, shallowRef, watch } from 'vue';

import { Input } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import DateTimePicker, { type DateTimePickerHandle } from '../date-time-picker/date-time-picker';
import {
  type ExpectedResolveTimeMode,
  type ExpectedResolveTimeModeOption,
  useExpectedResolveTime,
} from './use-expected-resolve-time';

import './expected-resolve-time-picker.scss';

/** 预期解决时间选择器校验/重置句柄 */
export interface ExpectedResolveTimePickerHandle {
  getRequestKey: () => string;
  reset: () => void;
  validate: () => boolean;
}

export default defineComponent({
  name: 'ExpectedResolveTimePicker',
  props: {
    /** 预期解决时间（Unix 秒，v-model） */
    modelValue: {
      type: Number as PropType<null | number>,
      default: null,
    },
    /** 默认期限选项 */
    defaultMode: {
      type: String as PropType<ExpectedResolveTimeMode>,
      default: '1d',
    },
  },
  emits: {
    'update:modelValue': (value: null | number) => value === null || typeof value === 'number',
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const deadline = useExpectedResolveTime({
      defaultMode: props.defaultMode,
      onChange: value => emit('update:modelValue', value),
    });
    /** 自定义日历是否已挂载（点击自定义后挂载并打开，但未确认前不切换选中态） */
    const customPickerMounted = shallowRef(false);
    /** 自定义日期时间选择器实例 */
    let datePickerRef: DateTimePickerHandle | null = null;

    /** 记录日期时间选择器实例 */
    function setDatePickerRef(el: unknown) {
      datePickerRef = (el as DateTimePickerHandle | null) ?? null;
    }

    onMounted(() => {
      // 挂载后同步默认期限（默认 1 天对应的 Unix 秒），父表单可直接提交
      deadline.syncTimestamp(true);
    });

    // 父表单将 v-model 重置为 null 时，恢复默认 1 天状态
    watch(
      () => props.modelValue,
      value => {
        if (value === deadline.timestamp.value) return;
        if (value === null || value === undefined) {
          deadline.reset();
        }
      }
    );

    /** 校验当前期限 */
    function validate() {
      return deadline.validate();
    }

    /** 获取期限选择的语义标识（用于失败重试幂等键，不包含快捷时限自动重算的时间戳） */
    function getRequestKey() {
      return JSON.stringify({
        mode: deadline.mode.value,
        nextDayHour: deadline.mode.value === 'nextDay' ? deadline.nextDayHour.value : '',
        customDateTime: deadline.mode.value === 'custom' ? deadline.customDateTime.value : '',
      });
    }

    /** 读取次日小时原生输入值，避免数字输入框清空时被组件转成 0 */
    function handleNextDayHourInput(event: Event) {
      const target = event.target as HTMLInputElement | null;
      if (target?.tagName !== 'INPUT') return;
      deadline.handleNextDayHourChange(target.value);
    }

    /** 重置为默认状态 */
    function reset() {
      customPickerMounted.value = false;
      deadline.reset();
    }

    /** 选择期限选项；选择自定义时显示自定义行并打开日历，确认后再切换选中态 */
    function handleSelectMode(nextMode: ExpectedResolveTimeMode) {
      if (nextMode === 'custom') {
        customPickerMounted.value = true;
        nextTick(() => {
          datePickerRef?.focus?.();
        });
        return;
      }
      customPickerMounted.value = false;
      deadline.handleSelectMode(nextMode);
    }

    /** 日历中确认自定义时间后再高亮自定义选项 */
    function handleCustomDateTimeConfirm(value: string) {
      deadline.handleCustomDateTimeConfirm(value);
    }

    /** 自定义日历关闭时，未确认则收起自定义行并保留原选项 */
    function handleCustomPickerOpenChange(open: boolean) {
      if (open) return;
      window.setTimeout(() => {
        if (deadline.mode.value !== 'custom') {
          customPickerMounted.value = false;
        }
      }, 0);
    }

    /** 渲染期限选项 */
    function renderOption(option: ExpectedResolveTimeModeOption) {
      const isSelected = deadline.mode.value === option.value;
      return (
        <button
          key={option.value}
          class={['issue-deadline-field__option', { 'is-selected': isSelected }]}
          aria-checked={isSelected}
          role='radio'
          type='button'
          onClick={() => handleSelectMode(option.value)}
        >
          {option.label}
        </button>
      );
    }

    return {
      t,
      ...deadline,
      customPickerMounted,
      validate,
      getRequestKey,
      reset,
      setDatePickerRef,
      renderOption,
      handleNextDayHourInput,
      handleCustomDateTimeConfirm,
      handleCustomPickerOpenChange,
    };
  },
  render() {
    return (
      <div class='issue-deadline-field'>
        <div class='issue-deadline-field__label'>
          <span>{this.t('Issue预期解决时间')}</span>
          <span class='issue-deadline-field__required'>*</span>
        </div>
        <div
          class='issue-deadline-field__options'
          aria-label={this.t('Issue预期解决时间')}
          role='radiogroup'
        >
          {this.modeOptions.map(option => this.renderOption(option))}
        </div>
        {this.mode === 'nextDay' && !this.customPickerMounted ? (
          <div class='issue-deadline-field__extra'>
            <span>{this.t('至次日')}</span>
            <div
              class='issue-deadline-field__hour-input'
              onInput={this.handleNextDayHourInput}
            >
              <Input
                behavior='simplicity'
                max={23}
                min={0}
                modelValue={this.nextDayHour}
                placeholder='0~23'
                precision={0}
                showControl={false}
                stopPropagation={false}
                type='number'
              />
            </div>
            <span>{this.t('点')}</span>
          </div>
        ) : undefined}
        {this.mode === 'custom' || this.customPickerMounted ? (
          <div class='issue-deadline-field__extra'>
            <span>{this.t('自定义')}</span>
            <DateTimePicker
              ref={this.setDatePickerRef}
              behavior='simplicity'
              modelValue={this.customDateTime}
              pickerClass='issue-deadline-field__date-picker'
              placeholder={this.t('请选择日期时间')}
              onConfirm={this.handleCustomDateTimeConfirm}
              onOpenChange={this.handleCustomPickerOpenChange}
            />
          </div>
        ) : undefined}
        <div class='issue-deadline-field__hint'>{this.hintText}</div>
        {this.errorMessage ? (
          <div
            class='issue-deadline-field__error'
            role='alert'
          >
            {this.errorMessage}
          </div>
        ) : undefined}
      </div>
    );
  },
});
