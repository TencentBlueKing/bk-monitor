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

import {
  Alert as TAlert,
  Button as TButton,
  Dialog as TDialog,
  Option as TOption,
  Select as TSelect,
} from 'tdesign-vue-next';
import { computed, defineComponent, ref, watch } from 'vue';
import type { Props as TippyProps } from 'tippy.js';
import useLocale from '@/shared/composables/use-locale';
import BklogPopover from '@/shared/ui/bklog-popover';
import {
  namespaceDataSourceUrl,
  namespaceLabel,
  useNamespaceAuthorization,
} from '../../hook/use-namespace-authorization';
import './data-processing-dialog.scss';

export default defineComponent({
  name: 'DataProcessingDialog',
  props: {
    visible: { type: Boolean, default: false },
    collectorConfigId: { type: [Number, String], default: '' },
  },
  emits: ['close'],
  setup(props, { emit }) {
    const { t } = useLocale();
    const state = useNamespaceAuthorization();
    const confirmRef = ref<{ show: () => void; hide: () => void } | null>(null);
    const targetUrl = ref('');
    const selectedLabel = computed(() =>
      state.selectedNamespace.value ? namespaceLabel(state.selectedNamespace.value) : '',
    );
    const syncDescription = computed(() =>
      t('该日志数据源将自动同步至 BKBase 指定空间「{space}」。', { space: selectedLabel.value }),
    );
    const syncHint = () => t('您可以针对这部分数据进行清洗配置等操作，不会影响该采集。是否确认？');
    const canConfirm = computed(
      () => !!state.selectedNamespace.value && !state.loading.value && !state.submitting.value,
    );
    const confirmText = computed(() => {
      if (state.submitting.value) return t('授权中');
      return targetUrl.value ? t('前往') : t('确定');
    });

    const close = () => {
      if (state.submitting.value) return;
      confirmRef.value?.hide();
      emit('close');
    };

    watch(
      () => [props.visible, props.collectorConfigId],
      () => {
        confirmRef.value?.hide();
        targetUrl.value = '';
        if (props.visible) void state.load(props.collectorConfigId);
        else state.reset();
      },
      { immediate: true },
    );

    const confirmAuthorization = async () => {
      if (!canConfirm.value) return;
      confirmRef.value?.hide();
      const data = await state.authorize();
      if (!data) return;
      targetUrl.value = namespaceDataSourceUrl(window.BKBASE_V4_URL, data);
    };

    const handleConfirm = () => {
      if (!canConfirm.value) return;
      if (targetUrl.value) {
        window.open(targetUrl.value, '_blank', 'noopener,noreferrer');
        close();
        return;
      }
      confirmRef.value?.show();
    };

    const renderConfirmation = () => (
      <div
        class='namespace-confirm'
        data-test-id='namespace-confirm'
      >
        <div class='namespace-confirm-content'>
          <div class='namespace-confirm-icon'>
            <i class='bk-icon icon-info-circle' />
          </div>
          <div class='namespace-confirm-copy'>
            <div class='namespace-confirm-title'>{t('确认同步')}</div>
            <div class='namespace-confirm-description'>
              {syncDescription.value}
              {syncHint()}
            </div>
          </div>
        </div>
        <div class='namespace-confirm-actions'>
          <TButton
            theme='primary'
            size='small'
            loading={state.submitting.value}
            onClick={confirmAuthorization}
            data-test-id='namespace-submit'
          >
            {t('确认')}
          </TButton>
          <TButton
            variant='outline'
            theme='default'
            size='small'
            disabled={state.submitting.value}
            onClick={() => confirmRef.value?.hide()}
          >
            {t('取消')}
          </TButton>
        </div>
      </div>
    );

    return () => (
      <TDialog
        visible={props.visible}
        width={480}
        attach='body'
        dialogClassName='data-processing-dialog'
        header={t('数据加工')}
        closeOnOverlayClick={false}
        closeBtn={!state.submitting.value}
        closeOnEscKeydown={!state.submitting.value}
        onClose={close}
        footer={() => (
          <div class='namespace-dialog-actions'>
            <BklogPopover
              ref={confirmRef}
              trigger='manual'
              content={renderConfirmation}
              options={
                {
                  placement: 'bottom-start',
                  theme: 'light namespace-confirm-popover',
                  interactive: true,
                  arrow: true,
                  appendTo: document.body,
                  hideOnClick: false,
                  maxWidth: 320,
                } as unknown as TippyProps
              }
            >
              <TButton
                theme='primary'
                disabled={!canConfirm.value}
                onClick={handleConfirm}
                data-test-id='namespace-confirm-trigger'
              >
                {confirmText.value}
              </TButton>
            </BklogPopover>
            <TButton
              variant='outline'
              theme='default'
              disabled={state.submitting.value}
              onClick={close}
            >
              {t('取消')}
            </TButton>
          </div>
        )}
      >
        <div class='namespace-dialog-content'>
          <TAlert
            class='namespace-alert'
            theme='info'
            message={t('选择数据平台空间后，该日志数据自动同步至数据平台对应空间')}
          />
          <div class='namespace-form'>
            <div class='namespace-form-label'>
              {t('数据平台空间')}
              <span class='required'>*</span>
            </div>
            <TSelect
              value={state.selectedName.value}
              loading={state.loading.value}
              disabled={state.submitting.value}
              filterable
              clearable={false}
              popupProps={{ overlayClassName: 'namespace-select-dropdown' }}
              class='namespace-select'
              onChange={(val: unknown) => {
                const name = String(val ?? '');
                confirmRef.value?.hide();
                if (name !== state.selectedName.value) targetUrl.value = '';
                state.selectedName.value = name;
              }}
            >
              {state.namespaces.value.map(item => (
                <TOption
                  key={item.name}
                  value={item.name}
                  label={item.alias ? `${item.alias}（${item.name}）` : item.name}
                >
                  <div class='namespace-option-heading'>
                    <span class='namespace-option-alias'>{namespaceLabel(item)}</span>
                    {item.is_authorized && <span class='namespace-tag authorized'>{t('已授权')}</span>}
                  </div>
                  <div class='namespace-option-name'>{item.name}</div>
                </TOption>
              ))}
            </TSelect>
            {state.selectedNamespace.value && (
              <div class='namespace-description'>
                <div>{syncDescription.value}</div>
                <div>{syncHint()}</div>
              </div>
            )}
          </div>
        </div>
      </TDialog>
    );
  },
});
