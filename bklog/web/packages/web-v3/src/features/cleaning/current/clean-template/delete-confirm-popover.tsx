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

import { defineComponent } from 'vue';

import BklogPopover from '@/shared/ui/bklog-popover/index';
import BklogConfirmPopover from '@/shared/ui/confirm-popover';
import useLocale from '@/shared/composables/use-locale';

interface PopoverRef {
  hide: () => void;
}

export default defineComponent({
  name: 'CleanTemplateDeleteConfirmPopover',
  props: {
    templateName: {
      type: String,
      required: true,
    },
  },
  emits: ['confirm'],
  setup(props, { emit, slots }) {
    const { t } = useLocale();
    let popoverRef: PopoverRef | null = null;

    const handleCancel = () => {
      popoverRef?.hide();
    };

    const handleConfirm = () => {
      handleCancel();
      emit('confirm');
    };

    const renderContent = () => (
      <BklogConfirmPopover
        theme='danger'
        title={t('确定删除该清洗模板？')}
        nameLabel={t('模板名称：')}
        name={props.templateName}
        description={t('删除模板后，原来关联的采集项，将实例化为手动配置的清洗规则。')}
        confirmText={t('删除')}
        cancelText={t('取消')}
        onConfirm={handleConfirm}
        onCancel={handleCancel}
      />
    );

    return () => (
      <BklogPopover
        ref={(popover: any) => {
          popoverRef = popover as PopoverRef | null;
        }}
        trigger='click'
        options={
          {
            appendTo: document.body,
            hideOnClick: false,
            interactive: true,
            maxWidth: 'none',
            placement: 'bottom-end',
            theme: 'bklog-light',
            arrow: false,
          } as any
        }
        content={renderContent}
      >
        {slots.default?.()}
      </BklogPopover>
    );
  },
});
