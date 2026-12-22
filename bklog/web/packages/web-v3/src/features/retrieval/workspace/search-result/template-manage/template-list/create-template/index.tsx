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
import { useApplicationStore } from '@/app/state/domains/application-store';
import { Button as TButton, Popup as TPopup } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { defineComponent, ref } from 'vue';

import useLocale from '@/shared/composables/use-locale';


import './index.scss';

export default defineComponent({
  emits: ["success"],

  name: 'CreateTemplate',
  setup(props, { slots, emit }) {
    const { t } = useLocale();
    const store = useApplicationStore();

    const popoverVisible = ref(false);
    const formRef = ref<any>(null);
    const confirmLoading = ref(false);
    const formData = ref({
      name: '',
    });

    const rules = {
      name: [
        {
          required: true,
          trigger: 'blur',
          validator: (value: string) => !!value,
          message: t('请输入模板名称'),
        },
      ],
    };

    const handleCancel = () => {
      handleVisibleChange(false);
    };

    const handleShow = () => {
      formRef.value?.clearValidate();
    };

    const handleHide = () => {
      formData.value.name = '';
    };

    const handleVisibleChange = (visible: boolean) => {
      if (popoverVisible.value === visible) return;
      popoverVisible.value = visible;
      if (visible) handleShow();
      else handleHide();
    };

    const createTemplate = () => {
      confirmLoading.value = true;
      ServicesInstance.logClustering.createTemplate({
          data: {
            space_uid: store.spaceUid,
            template_name: formData.value.name,
          },
        })
        .then(res => {
          if (res.code === 0) {
            emit('success', res.data.id);
            handleCancel();
          }
        })
        .catch(err => {
          console.error(err);
        })
        .finally(() => {
          confirmLoading.value = false;
        });
    };

    const handleConfirm = () => {
      assertValidForm(formRef.value)
        .then(() => {
          createTemplate();
        })
        .catch((e: unknown) => console.error(e));
    };

    return () => (
      <TPopup
        attach='body'
        placement='bottom'
        showArrow
        popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
        v-slots={{
          content: () => (
            <div>
              <div class='create-template-main'>
                <t-form required-mark-position='right'
                  class='setting-form'
                  ref={formRef}
                  {...{
                    ...{
                      data: formData.value,
                      rules,
                    },
                  }}
                  label-align='top'
                >
                  <t-form-item
                    label={t('模板名称')}
                    name='name'
                    required-mark
                  >
                    <t-input
                      value={formData.value.name}
                      onChange={(value: string) => (formData.value.name = value)}
                      placeholder=''
                    />
                  </t-form-item>
                </t-form>
                <div class='operate-btns'>
                  <TButton
                    theme='primary'
                    loading={confirmLoading.value}
                    size='small'
                    onClick={handleConfirm}
                  >
                    {t('确定')}
                  </TButton>
                  <TButton theme="default"
                    size='small'
                    onClick={handleCancel}
                  >
                    {t('取消')}
                  </TButton>
                </div>
              </div>
            </div>
          ),
        }}
        overlayInnerStyle={{ width: '320px' }}
        overlayClassName='create-template-popover'
        trigger='click'
        visible={popoverVisible.value}
        onVisibleChange={(visible, { trigger }) => {
          if (visible || trigger !== 'trigger-element-click') handleVisibleChange(visible);
        }}
      >
        <div>
          {slots.default ? (
            slots.default?.()
          ) : (
            <div class='add-template-btn'>
              <log-icon
                type='plus'
                class='add-icon'
              />
            </div>
          )}
        </div>
      </TPopup>
    );
  },
});
