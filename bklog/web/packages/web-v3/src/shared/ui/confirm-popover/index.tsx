/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { Button as TButton } from 'tdesign-vue-next';
import { computed, defineComponent, type PropType } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import './index.scss';

export type ConfirmPopoverTheme = 'danger' | 'warning' | 'info';

export default defineComponent({
  name: 'BklogConfirmPopover',
  props: {
    theme: {
      type: String as PropType<ConfirmPopoverTheme>,
      default: 'warning',
    },
    title: {
      type: String,
      required: true,
    },
    nameLabel: {
      type: String,
      default: '',
    },
    name: {
      type: String,
      default: '',
    },
    description: {
      type: String,
      default: '',
    },
    confirmText: {
      type: String,
      default: '',
    },
    cancelText: {
      type: String,
      default: '',
    },
    confirmLoading: {
      type: Boolean,
      default: false,
    },
    cancelDisabled: {
      type: Boolean,
      default: false,
    },
    confirmTestId: {
      type: String,
      default: '',
    },
  },
  emits: ['confirm', 'cancel'],
  setup(props, { emit, slots }) {
    const { t } = useLocale();

    const iconClass = computed(() => ({
      'bklog-confirm-popover__icon': true,
      [`is-${props.theme}`]: true,
    }));

    const iconName = computed(() => (props.theme === 'info' ? 'bklog-icon bklog-info-fill' : 'bklog-icon bklog-alert-2'));

    const hasName = computed(() => Boolean(props.nameLabel || props.name));
    const hasDescription = computed(() => Boolean(props.description || slots.default));

    const handleConfirm = () => {
      emit('confirm');
    };

    const handleCancel = () => {
      emit('cancel');
    };

    return () => (
      <div class='bklog-confirm-popover'>
        <div class='bklog-confirm-popover__body'>
          <div class={iconClass.value}>
            <i class={iconName.value} />
          </div>
          <div class='bklog-confirm-popover__main'>
            <div class='bklog-confirm-popover__title'>{props.title}</div>
            {(hasName.value || hasDescription.value) && (
              <div class='bklog-confirm-popover__content'>
                {hasName.value && (
                  <div class='bklog-confirm-popover__row'>
                    {props.nameLabel}
                    <span class='row-value'>{props.name}</span>
                  </div>
                )}
                {hasDescription.value && (
                  <div class='bklog-confirm-popover__desc'>{slots.default?.() || props.description}</div>
                )}
              </div>
            )}
          </div>
        </div>
        <div class='bklog-confirm-popover__footer'>
          <TButton
            theme='primary'
            size='small'
            loading={props.confirmLoading}
            data-test-id={props.confirmTestId || undefined}
            onClick={handleConfirm}
          >
            {props.confirmText || t('确定')}
          </TButton>
          <TButton
            theme='default'
            variant='outline'
            size='small'
            disabled={props.cancelDisabled}
            onClick={handleCancel}
          >
            {props.cancelText || t('取消')}
          </TButton>
        </div>
      </div>
    );
  },
});
