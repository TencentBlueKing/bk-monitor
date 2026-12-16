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

import { assertValidForm } from '@/shared/ui/form/validate';
import { Button as TButton } from 'tdesign-vue-next';

import { defineComponent, ref } from 'vue';
import useLocale from '@/shared/composables/use-locale';
import { isValidOccupyName } from '../occupy-rules';

import './index.scss';

export default defineComponent({
  emits: ["submit","cancel"],

  name: 'OccupyInput',
  setup(_, { expose, emit }) {
    const { t } = useLocale();

    const occupyRef = ref(null);
    const occupyFormRef = ref<any>(null);
    const occupyData = ref({
      textInputStr: '',
    });

    const occupyRules = {
      textInputStr: [
        {
          validator: (value: string) => !!value,
          message: t('必填项'),
          trigger: 'blur',
        },
        {
          validator: (value: string) => isValidOccupyName(value),
          message: t('占位符仅支持字母、数字、下划线、连字符'),
          trigger: 'blur',
        },
      ],
    };

    const handleSubmitOccupy = () => {
      assertValidForm(occupyFormRef.value)
        .then(() => {
          emit('submit', occupyData.value.textInputStr);
        })
        .catch((e: unknown) => console.error('Validation failed:', e));
    };

    const handleCancelOccupy = () => {
      occupyData.value.textInputStr = '';
      emit('cancel');
    };

    expose({
      getRef: () => occupyRef.value,
      close: () => {
        occupyData.value.textInputStr = '';
        occupyFormRef.value.clearValidate();
      },
    });

    return () => (
      <div style='display: none'>
        <div
          ref={occupyRef}
          class='regex-occupy-popover'
        >
          <t-form required-mark-position='right'
            ref={occupyFormRef}
            label-align='top'
            {...{
              ...{
                data: occupyData.value,
                rules: occupyRules,
              },
            }}
          >
            <t-form-item
              label={t('占位符')}
              name='textInputStr'
              required-mark
            >
              <t-input
                value={occupyData.value.textInputStr}
                placeholder={t('请输入')}
                onChange={(value: string) => (occupyData.value.textInputStr = value.trim())}
                onEnter={handleSubmitOccupy}
              />
            </t-form-item>
            <div class='btn-box'>
              <TButton
                size='small'
                theme='primary'
                onClick={handleSubmitOccupy}
              >
                {t('确认提取')}
              </TButton>
              <TButton theme="default"
                size='small'
                onClick={handleCancelOccupy}
              >
                {t('取消')}
              </TButton>
            </div>
          </t-form>
        </div>
      </div>
    );
  },
});
