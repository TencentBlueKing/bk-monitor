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
import { type PropType, computed, defineComponent, shallowRef, watch } from 'vue';

import { Checkbox, DatePicker } from 'bkui-vue';
import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import {
  type IssueShieldFormState,
  createDefaultIssueShieldState,
  SHIELD_DESCRIPTION_MAX_LENGTH,
} from '../composables/use-issue-shield';
import { usePickerNowButton } from '../composables/use-picker-now-button';
import DimensionSelectDialog from './dimension-select-dialog';

import type { IDimension } from '../../../../../typings';
import type { FollowUpAlertDetail } from '../types';

import './issue-date-picker.scss';
import './issue-shield-field.scss';

/** 日历图标路径（对齐 Figma 430:1849 日期图标） */
const CALENDAR_ICON_PATH =
  'M15.75 2.25H14.0625V3.375H15.1875V5.0625H2.8125V3.375H3.9375V2.25H2.25C1.93887 2.25 1.6875 2.50137 1.6875 2.8125V15.75C1.6875 16.0611 1.93887 16.3125 2.25 16.3125H15.75C16.0611 16.3125 16.3125 16.0611 16.3125 15.75V2.8125C16.3125 2.50137 16.0611 2.25 15.75 2.25ZM15.1875 6.1875V15.1875H2.8125V6.1875H15.1875ZM10.6875 8.4375H6.75V9.24852H9.53861V9.26375L7.04813 13.5H8.20066L10.6875 9.07751V8.4375ZM6.1875 1.6875V3.9375H5.0625V1.6875H6.1875ZM12.9375 1.6875V3.9375H11.8125V1.6875H12.9375ZM10.6875 2.25V3.375H7.3125V2.25H10.6875Z';

/** 折叠/展开箭头路径（对齐 Figma 437:2615 展开屏蔽内容图标） */
const COLLAPSE_ICON_PATH = 'M8 12L1.5 5.43792L2.92431 4L8 9.12417L13.0757 4L14.5 5.43792L8 12Z';

/** 屏蔽结束时间可选最大天数（沿用快捷屏蔽限制） */
const END_TIME_MAX_DAYS = 181;

export interface IssueShieldFieldHandle {
  reset: () => void;
  validate: () => boolean;
}

/** 格式化维度展示文案 */
function formatDimension(item: IDimension) {
  const key = item.display_key || item.key || '';
  const value = item.display_value ?? item.value ?? '';
  return `${key}（${value}）`;
}

/** 获取当前时区 */
function getTimezone(): string {
  const context = window as Window & { timezone?: string };
  return context.timezone || dayjs.tz.guess();
}

/** 规范化 DatePicker 返回值为展示字符串 */
function normalizePickerValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '';
  if (typeof value === 'string') return value;
  if (value instanceof Date) return dayjs(value).format('YYYY-MM-DD HH:mm');
  if (typeof value === 'number') return dayjs(value).format('YYYY-MM-DD HH:mm');
  if (Array.isArray(value)) return normalizePickerValue(value[0]);
  return '';
}

export default defineComponent({
  name: 'IssueShieldField',
  props: {
    /** 屏蔽表单状态 */
    modelValue: {
      type: Object as PropType<IssueShieldFormState>,
      default: () => createDefaultIssueShieldState(),
    },
    /** 当前告警详情（提供策略名称、维度与触发条件） */
    alertDetail: {
      type: Object as PropType<FollowUpAlertDetail | null>,
      default: null,
    },
  },
  emits: {
    'update:modelValue': (value: IssueShieldFormState) => typeof value === 'object' && value !== null,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    usePickerNowButton('issue-shield-picker-popper');
    /** 选择维度信息弹窗显隐 */
    const dimensionDialogShow = shallowRef(false);
    /** 屏蔽内容是否展开，默认折叠 */
    const contentExpanded = shallowRef(false);
    /** 屏蔽结束时间校验错误 */
    const errorMessage = shallowRef('');
    /** 屏蔽结束时间 DatePicker 实例 */
    let endTimePickerRef: null | { focus?: () => void } = null;
    /** 屏蔽结束时间选择器是否展开 */
    let endTimePickerOpen = false;
    /** 屏蔽结束时间是否已点击确定 */
    let endTimeConfirmed = false;

    /** 记录屏蔽结束时间选择器实例 */
    function setEndTimePickerRef(el: unknown) {
      endTimePickerRef = (el as null | { focus?: () => void }) ?? null;
    }

    /** 更新表单状态 */
    function updateState(patch: Partial<IssueShieldFormState>) {
      emit('update:modelValue', {
        ...props.modelValue,
        ...patch,
      });
    }

    /** 当前告警全部维度 */
    const dimensions = computed<IDimension[]>(() => {
      const list = props.alertDetail?.dimensions;
      return Array.isArray(list) ? list : [];
    });

    /** 策略名称 */
    const strategyName = computed(() => {
      return props.alertDetail?.strategy_name || props.alertDetail?.extra_info?.strategy?.name || '--';
    });

    /** 触发条件 */
    const triggerCondition = computed(() => props.alertDetail?.description || '--');

    /** 已选维度展示项（按 dimension_keys 顺序） */
    const selectedDimensions = computed<IDimension[]>(() => {
      const keys = props.modelValue.dimension_keys || [];
      const dimensionMap = new Map(dimensions.value.map(item => [String(item.key), item]));
      return keys
        .map(key => dimensionMap.get(String(key)))
        .filter((item): item is IDimension => Boolean(item));
    });

    /** 屏蔽原因字数 */
    const descriptionLength = computed(() => (props.modelValue.description || '').length);

    /** 折叠态维度摘要：最多展示前两个维度，超出展示「等」 */
    const summaryDimensions = computed(() => {
      const names = selectedDimensions.value.map(item => item.display_key || item.key).filter(Boolean);
      if (!names.length) return '--';
      if (names.length > 2) {
        return t('{names}等', { names: names.slice(0, 2).join('、') });
      }
      return names.join('、');
    });

    /** 折叠态屏蔽范围摘要 */
    const summaryText = computed(() => {
      return t('策略：{strategy}\u3000维度：{dimensions}', {
        strategy: strategyName.value,
        dimensions: summaryDimensions.value,
      });
    });

    /** 切换屏蔽内容折叠/展开 */
    function toggleContentExpanded() {
      contentExpanded.value = !contentExpanded.value;
    }

    /** 屏蔽结束时间展示文案 */
    const formattedEndTime = computed(() => {
      if (!props.modelValue.end_time) return '--';
      return dayjs.tz(props.modelValue.end_time * 1000, getTimezone()).format('YYYY-MM-DD HH:mm Z');
    });

    /** 屏蔽结束时间 DatePicker 绑定值 */
    const endTimePickerValue = computed(() => {
      if (!props.modelValue.end_time) return '';
      return dayjs.tz(props.modelValue.end_time * 1000, getTimezone()).format('YYYY-MM-DD HH:mm');
    });

    /** 屏蔽结束时间日历草稿值（点击确定后才写回表单） */
    const endTimeDraft = shallowRef(endTimePickerValue.value);

    // 父表单跟随预期解决时间或重置时同步草稿
    watch(
      () => props.modelValue.end_time,
      () => {
        endTimeDraft.value = endTimePickerValue.value;
        errorMessage.value = '';
      }
    );

    /** 切换是否开启屏蔽 */
    function handleEnabledChange(value: unknown) {
      errorMessage.value = '';
      updateState({ enabled: Boolean(value) });
    }

    /** 打开选择维度信息弹窗 */
    function handleEditDimensions() {
      dimensionDialogShow.value = true;
    }

    /** 选择维度弹窗显隐变化 */
    function handleDimensionShowChange(show: boolean) {
      dimensionDialogShow.value = show;
    }

    /** 确认维度选择 */
    function handleDimensionConfirm(selected: IDimension[]) {
      updateState({
        dimension_keys: selected.map(item => item.key),
      });
    }

    /** 屏蔽原因输入 */
    function handleDescriptionInput(event: Event) {
      const target = event.target as HTMLTextAreaElement | null;
      if (!target) return;
      updateState({
        description: target.value.slice(0, SHIELD_DESCRIPTION_MAX_LENGTH),
      });
    }

    /** 打开屏蔽结束时间选择器 */
    function openEndTimePicker() {
      if (!endTimePickerOpen) {
        endTimeDraft.value = endTimePickerValue.value;
      }
      endTimePickerRef?.focus?.();
    }

    /** 屏蔽结束时间选择器键盘打开 */
    function handleEndTimeKeydown(event: KeyboardEvent) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openEndTimePicker();
      }
    }

    /** 日历中选择屏蔽结束时间（仅更新草稿，不直接修改表单） */
    function handleEndTimeChange(value: unknown) {
      const text = normalizePickerValue(value);
      if (!text) return;
      endTimeDraft.value = text;
    }

    /** 点击日历确定：确认后才写回屏蔽结束时间 */
    function handleEndTimeConfirm() {
      const parsed = dayjs.tz(endTimeDraft.value, getTimezone());
      if (!parsed.isValid()) return;
      const nextUnix = parsed.unix();
      endTimeConfirmed = true;
      errorMessage.value = '';
      if (nextUnix !== props.modelValue.end_time) {
        updateState({
          end_time: nextUnix,
          end_time_manual: true,
        });
      }
    }

    /** 日历展开/关闭：未点确定关闭时丢弃草稿并恢复原值 */
    function handleEndTimeOpenChange(open: boolean) {
      if (open) {
        endTimePickerOpen = true;
        endTimeConfirmed = false;
        return;
      }
      if (!endTimePickerOpen) return;
      endTimePickerOpen = false;
      window.setTimeout(() => {
        if (endTimeConfirmed) {
          endTimeConfirmed = false;
          return;
        }
        endTimeDraft.value = endTimePickerValue.value;
      }, 0);
    }

    /** 结束时间禁用范围：今天起 181 天内 */
    function disabledDate(value: Date | number) {
      const today = dayjs().startOf('day');
      const target = dayjs(value);
      return target.isBefore(today) || target.isAfter(today.add(END_TIME_MAX_DAYS, 'day'));
    }

    /** 校验屏蔽结束时间 */
    function validate() {
      if (!props.modelValue?.enabled) {
        errorMessage.value = '';
        return true;
      }
      const endTime = props.modelValue.end_time;
      const now = Math.floor(Date.now() / 1000);
      if (!endTime || endTime <= now) {
        errorMessage.value = t('屏蔽结束时间需晚于当前时间');
        return false;
      }
      errorMessage.value = '';
      return true;
    }

    /** 重置弹窗状态 */
    function reset() {
      dimensionDialogShow.value = false;
      contentExpanded.value = false;
      endTimePickerOpen = false;
      endTimeConfirmed = false;
      endTimeDraft.value = endTimePickerValue.value;
      errorMessage.value = '';
    }

    return {
      t,
      dimensionDialogShow,
      contentExpanded,
      setEndTimePickerRef,
      dimensions,
      strategyName,
      triggerCondition,
      selectedDimensions,
      descriptionLength,
      summaryText,
      formattedEndTime,
      endTimePickerValue,
      endTimeDraft,
      errorMessage,
      maxDescriptionLength: SHIELD_DESCRIPTION_MAX_LENGTH,
      formatDimension,
      toggleContentExpanded,
      handleEnabledChange,
      handleEditDimensions,
      handleDimensionShowChange,
      handleDimensionConfirm,
      handleDescriptionInput,
      openEndTimePicker,
      handleEndTimeKeydown,
      handleEndTimeChange,
      handleEndTimeConfirm,
      handleEndTimeOpenChange,
      disabledDate,
      validate,
      reset,
    };
  },
  render() {
    const enabled = Boolean(this.modelValue?.enabled);
    return (
      <div class='issue-shield-field'>
        <div class='issue-shield-field__toggle'>
          <Checkbox
            modelValue={enabled}
            onUpdate:modelValue={this.handleEnabledChange}
          >
            {this.t('屏蔽处理期间产生的告警通知')}
          </Checkbox>
        </div>
        {enabled ? (
          <div class='issue-shield-field__details'>
            <div class='issue-shield-field__content-header'>
              <div class='issue-shield-field__label'>{this.t('屏蔽内容')}</div>
              <button
                class='issue-shield-field__collapse'
                aria-expanded={this.contentExpanded}
                aria-label={this.contentExpanded ? this.t('收起屏蔽内容') : this.t('展开屏蔽内容')}
                type='button'
                onClick={this.toggleContentExpanded}
              >
                <svg
                  width='16'
                  height='16'
                  class={['issue-shield-field__collapse-icon', { 'is-expanded': this.contentExpanded }]}
                  fill='none'
                  viewBox='0 0 16 16'
                  xmlns='http://www.w3.org/2000/svg'
                >
                  <path
                    d={COLLAPSE_ICON_PATH}
                    fill='#4d4f56'
                    {...{ 'fill-rule': 'evenodd', 'clip-rule': 'evenodd' }}
                  />
                </svg>
              </button>
            </div>
            {this.contentExpanded ? (
              <div class='issue-shield-field__expand-content'>
                <div class='issue-shield-field__card'>
                  <div class='issue-shield-field__card-row'>
                    <span class='issue-shield-field__card-label'>{`${this.t('策略名称')}：`}</span>
                    <span class='issue-shield-field__card-value'>{this.strategyName}</span>
                  </div>
                  <div class='issue-shield-field__dimension-row'>
                    <span class='issue-shield-field__card-label'>{`${this.t('维度屏蔽')}：`}</span>
                    <div class='issue-shield-field__dimension-content'>
                      {this.selectedDimensions.length ? (
                        <div class='issue-shield-field__dimension-tags'>
                          {this.selectedDimensions.map(item => (
                            <span
                              key={item.key}
                              class='issue-shield-field__dimension-tag'
                              title={this.formatDimension(item)}
                            >
                              {this.formatDimension(item)}
                            </span>
                          ))}
                        </div>
                      ) : undefined}
                      <button
                        class='issue-shield-field__edit'
                        type='button'
                        onClick={this.handleEditDimensions}
                      >
                        {this.t('编辑')}
                      </button>
                    </div>
                  </div>
                  <div class='issue-shield-field__card-row issue-shield-field__trigger-row'>
                    <span class='issue-shield-field__card-label'>{`${this.t('触发条件')}：`}</span>
                    <span class='issue-shield-field__card-value'>{this.triggerCondition}</span>
                  </div>
                </div>
                <div class='issue-shield-field__reason-section'>
                  <div class='issue-shield-field__label'>{this.t('屏蔽原因')}</div>
                  <div class='issue-shield-field__reason-wrap'>
                    <textarea
                      class='issue-shield-field__reason'
                      maxlength={this.maxDescriptionLength}
                      rows={3}
                      value={this.modelValue.description}
                      onInput={this.handleDescriptionInput}
                    />
                    <span class='issue-shield-field__reason-count'>
                      {`${this.descriptionLength}/${this.maxDescriptionLength}`}
                    </span>
                  </div>
                </div>
              </div>
            ) : (
              <div
                class='issue-shield-field__summary'
                title={this.summaryText}
              >
                {this.summaryText}
              </div>
            )}
            <div class='issue-shield-field__endtime-section'>
              <div class='issue-shield-field__endtime-label'>
                {this.t('屏蔽结束时间（默认跟随 Issue 解决时间，可单独调整）')}
              </div>
              <div class='issue-shield-field__endtime'>
                <div
                  class='issue-shield-field__endtime-display'
                  role='button'
                  tabindex={0}
                  onClick={this.openEndTimePicker}
                  onKeydown={this.handleEndTimeKeydown}
                >
                  <svg
                    width='18'
                    height='18'
                    class='issue-shield-field__endtime-icon'
                    fill='none'
                    viewBox='0 0 18 18'
                    xmlns='http://www.w3.org/2000/svg'
                  >
                    <path
                      d={CALENDAR_ICON_PATH}
                      fill='#c1cde5'
                      {...{ 'fill-rule': 'evenodd', 'clip-rule': 'evenodd' }}
                    />
                  </svg>
                  <span class='issue-shield-field__endtime-text'>{this.formattedEndTime}</span>
                </div>
                <div class='issue-shield-field__endtime-picker'>
                  <DatePicker
                    ref={this.setEndTimePickerRef}
                    appendToBody={true}
                    clearable={false}
                    disabledDate={this.disabledDate}
                    extPopoverCls='issue-shield-picker-popper'
                    format='yyyy-MM-dd HH:mm'
                    modelValue={this.endTimeDraft}
                    placement='bottom-start'
                    type='datetime'
                    onChange={this.handleEndTimeChange}
                    onOpen-change={this.handleEndTimeOpenChange}
                    onPick-success={this.handleEndTimeConfirm}
                  />
                </div>
              </div>
              {this.errorMessage ? (
                <div
                  class='issue-shield-field__error'
                  role='alert'
                >
                  {this.errorMessage}
                </div>
              ) : undefined}
            </div>
          </div>
        ) : undefined}
        <DimensionSelectDialog
          fields={this.dimensions}
          show={this.dimensionDialogShow}
          value={this.modelValue?.dimension_keys || []}
          onConfirm={this.handleDimensionConfirm}
          onUpdate:show={this.handleDimensionShowChange}
        />
      </div>
    );
  },
});
