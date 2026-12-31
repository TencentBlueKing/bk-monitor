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

import { Button, Checkbox, Input } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import DateTimePicker, { type DateTimePickerHandle } from '../../../../../components/date-time-picker/date-time-picker';
import DimensionSelectDialog from '../../../../../components/dimension-select-dialog/dimension-select-dialog';
import { formatDimension } from '../../../../../utils/dimension';
import { formatUnixTime, parseDateTimeToUnix } from '../../../../../utils/time';

import type { IDimension } from '../../../../../typings';
import type { FollowUpAlertDetail } from '../types';

import './issue-shield-field.scss';

/** 新建 Issue 快捷屏蔽表单状态 */
export interface IssueShieldFormState {
  /** 屏蔽原因 */
  description: string;
  /** 保留的维度 key 列表 */
  dimension_keys: string[];
  /** 是否开启处理期间屏蔽 */
  enabled: boolean;
  /** 屏蔽结束时间（Unix 秒），默认跟随 Issue 预期解决时间 */
  end_time: null | number;
  /** 用户是否手动调整过结束时间 */
  end_time_manual: boolean;
}

/** 屏蔽原因最大长度 */
export const SHIELD_DESCRIPTION_MAX_LENGTH = 100;

export interface IssueShieldFieldHandle {
  reset: () => void;
  validate: (stateOverride?: IssueShieldFormState) => boolean;
}

/** 创建默认屏蔽表单状态 */
export function createDefaultIssueShieldState(
  dimensions: IDimension[] = [],
  endTime: null | number = null,
  description = ''
): IssueShieldFormState {
  return {
    enabled: true,
    dimension_keys: dimensions.map(item => item.key),
    description,
    end_time: endTime,
    end_time_manual: false,
  };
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
    /** 选择维度信息弹窗显隐 */
    const dimensionDialogShow = shallowRef(false);
    /** 屏蔽内容是否展开，默认折叠 */
    const contentExpanded = shallowRef(false);
    /** 屏蔽结束时间校验错误 */
    const errorMessage = shallowRef('');
    /** 屏蔽结束时间选择器实例 */
    let endTimePickerRef: DateTimePickerHandle | null = null;

    /** 记录屏蔽结束时间选择器实例 */
    function setEndTimePickerRef(el: unknown) {
      endTimePickerRef = (el as DateTimePickerHandle | null) ?? null;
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
      return keys.reduce<IDimension[]>((result, key) => {
        const item = dimensionMap.get(String(key));
        if (item) result.push(item);
        return result;
      }, []);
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

    /** 屏蔽内容折叠/展开键盘操作 */
    function handleCollapseKeydown(event: KeyboardEvent) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        toggleContentExpanded();
      }
    }

    /** 屏蔽结束时间展示文案 */
    const formattedEndTime = computed(() => {
      if (!props.modelValue.end_time) return '--';
      return formatUnixTime(props.modelValue.end_time, 'YYYY-MM-DD HH:mm Z');
    });

    /** 屏蔽结束时间选择器绑定值 */
    const endTimePickerValue = computed(() => {
      if (!props.modelValue.end_time) return '';
      return formatUnixTime(props.modelValue.end_time, 'YYYY-MM-DD HH:mm');
    });

    // 父表单跟随预期解决时间或重置时清除校验错误
    watch(
      () => props.modelValue.end_time,
      () => {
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
    function handleDescriptionChange(value: unknown) {
      updateState({
        description: String(value ?? '').slice(0, SHIELD_DESCRIPTION_MAX_LENGTH),
      });
    }

    /** 打开屏蔽结束时间选择器 */
    function openEndTimePicker() {
      endTimePickerRef?.focus?.();
    }

    /** 屏蔽结束时间选择器键盘打开 */
    function handleEndTimeKeydown(event: KeyboardEvent) {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        openEndTimePicker();
      }
    }

    /** 点击日历确定：确认后才写回屏蔽结束时间 */
    function handleEndTimeConfirm(value: string) {
      const nextUnix = parseDateTimeToUnix(value);
      if (nextUnix === null) return;
      errorMessage.value = '';
      if (nextUnix !== props.modelValue.end_time) {
        updateState({
          end_time: nextUnix,
          end_time_manual: true,
        });
      }
    }

    /** 校验屏蔽结束时间 */
    function validate(stateOverride?: IssueShieldFormState) {
      const state = stateOverride ?? props.modelValue;
      if (!state?.enabled) {
        errorMessage.value = '';
        return true;
      }
      const endTime = state.end_time;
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
      errorMessage,
      maxDescriptionLength: SHIELD_DESCRIPTION_MAX_LENGTH,
      formatDimension,
      toggleContentExpanded,
      handleCollapseKeydown,
      handleEnabledChange,
      handleEditDimensions,
      handleDimensionShowChange,
      handleDimensionConfirm,
      handleDescriptionChange,
      openEndTimePicker,
      handleEndTimeKeydown,
      handleEndTimeConfirm,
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
              <span
                class='issue-shield-field__collapse'
                aria-expanded={this.contentExpanded}
                aria-label={this.contentExpanded ? this.t('收起屏蔽内容') : this.t('展开屏蔽内容')}
                role='button'
                tabindex={0}
                onClick={this.toggleContentExpanded}
                onKeydown={this.handleCollapseKeydown}
              >
                <i
                  class={[
                    'icon-monitor',
                    'icon-mc-arrow-down',
                    'issue-shield-field__collapse-icon',
                    { 'is-expanded': this.contentExpanded },
                  ]}
                />
              </span>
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
                      <Button
                        class='issue-shield-field__edit'
                        text={true}
                        theme='primary'
                        onClick={this.handleEditDimensions}
                      >
                        {this.t('编辑')}
                      </Button>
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
                    <Input
                      class='issue-shield-field__reason'
                      maxlength={this.maxDescriptionLength}
                      modelValue={this.modelValue.description}
                      rows={3}
                      type='textarea'
                      onUpdate:modelValue={this.handleDescriptionChange}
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
                  <i class='icon-monitor icon-mc-calendar-service issue-shield-field__endtime-icon' />
                  <span class='issue-shield-field__endtime-text'>{this.formattedEndTime}</span>
                </div>
                <div class='issue-shield-field__endtime-picker'>
                  <DateTimePicker
                    ref={this.setEndTimePickerRef}
                    modelValue={this.endTimePickerValue}
                    onConfirm={this.handleEndTimeConfirm}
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
