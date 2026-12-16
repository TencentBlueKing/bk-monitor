/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { Alert as TAlert, Button as TButton, Dialog as TDialog } from 'tdesign-vue-next';
import { computed, defineComponent, onBeforeUnmount, ref, watch } from 'vue';

import { useApplicationStore } from '@/app/state/domains/application-store';
import type { ClusteringDisablePreview } from '@/features/retrieval/services/retrieve';
import { ServicesInstance } from '@/platform/services';
import type { IResponseData } from '@/platform/services/type';
import { allocateOverlayZIndex } from '@/shared/global/overlay';
import useLocale from '@/shared/composables/use-locale';

import './index.scss';

const PREVIEW_TIMEOUT = 10000;

export default defineComponent({
  name: 'DisableClusterDialog',
  props: {
    visible: { type: Boolean, default: false },
    indexId: { type: String, required: true },
  },
  emits: ['update:visible', 'success', 'failed'],
  setup(props, { emit }) {
    const { t } = useLocale();
    const store = useApplicationStore();
    const zIndex = ref(allocateOverlayZIndex('DIALOG'));
    const preview = ref<ClusteringDisablePreview | null>(null);
    const previewLoading = ref(false);
    const previewFailed = ref(false);
    const submitting = ref(false);
    let previewSeq = 0;
    let previewTimer: ReturnType<typeof setTimeout> | null = null;

    const indexSetName = computed(
      () =>
        store.indexItem.items?.find(
          (item: { index_set_id: number | string }) => String(item.index_set_id) === String(props.indexId),
        )?.index_set_name || props.indexId,
    );
    const deleteItems = computed(() => {
      const data = preview.value;
      return [
        { label: t('新类告警策略'), value: data && t('{0} 条', [data.new_cls_strategy_count]) },
        { label: t('数量突增告警策略'), value: data && t('{0} 条', [data.normal_strategy_count]) },
        { label: t('Pattern 告警策略'), value: data && t('{0} 条', [data.pattern_strategy_count]) },
        { label: t('邮件订阅'), value: data && t('{0} 个', [data.subscription_count]) },
      ];
    });

    const clearPreviewTimer = () => {
      if (previewTimer) {
        clearTimeout(previewTimer);
        previewTimer = null;
      }
    };
    const fetchPreview = async () => {
      previewSeq += 1;
      const seq = previewSeq;
      clearPreviewTimer();
      preview.value = null;
      previewFailed.value = false;
      previewLoading.value = true;
      const timeout = new Promise<never>((_resolve, reject) => {
        previewTimer = setTimeout(() => reject(new Error('timeout')), PREVIEW_TIMEOUT);
      });
      try {
        const request = ServicesInstance.retrieve.previewCloseClusteringAccess(
          { params: { index_set_id: props.indexId } },
          { catchIsShowMessage: false },
        ) as Promise<IResponseData<ClusteringDisablePreview>>;
        const res = await Promise.race([request, timeout]);
        if (seq !== previewSeq) return;
        preview.value = res.data;
      } catch (error) {
        if (seq !== previewSeq) return;
        console.warn(error);
        previewFailed.value = true;
      } finally {
        if (seq === previewSeq) {
          clearPreviewTimer();
          previewLoading.value = false;
        }
      }
    };
    const handleClose = () => {
      if (submitting.value) return;
      emit('update:visible', false);
    };
    const handleConfirm = async () => {
      if (!preview.value || submitting.value) return;
      submitting.value = true;
      try {
        await ServicesInstance.retrieve.closeClusteringAccess({ params: { index_set_id: props.indexId } });
        submitting.value = false;
        emit('update:visible', false);
        emit('success');
      } catch (error) {
        console.warn(error);
        submitting.value = false;
        emit('failed');
      }
    };

    watch(
      () => props.visible,
      visible => {
        if (visible) {
          zIndex.value = allocateOverlayZIndex('DIALOG');
          void fetchPreview();
          return;
        }
        previewSeq += 1;
        clearPreviewTimer();
      },
    );
    onBeforeUnmount(() => {
      previewSeq += 1;
      clearPreviewTimer();
    });

    const renderDeleteContent = () => {
      if (previewFailed.value) {
        return (
          <TAlert theme='error'>
            {t('待删除数量获取失败，请重新获取后再停用。')}
            <TButton class='disable-preview-reload' size='small' theme='primary' variant='text' onClick={fetchPreview}>
              {t('重新获取')}
            </TButton>
          </TAlert>
        );
      }
      return (
        <ul class='disable-preview-list'>
          {deleteItems.value.map(item => (
            <li key={item.label}>
              <span>{item.label}</span>
              {previewLoading.value || !item.value ? (
                <span class='disable-preview-skeleton'></span>
              ) : (
                <span class='disable-preview-count'>{item.value}</span>
              )}
            </li>
          ))}
        </ul>
      );
    };

    return () => (
      <TDialog
        visible={props.visible}
        width={480}
        attach='body'
        zIndex={zIndex.value}
        dialogClassName='cluster-disable-dialog'
        header={t('确认停用日志聚类？')}
        closeOnOverlayClick={false}
        closeOnEscKeydown={!submitting.value}
        closeBtn={!submitting.value}
        onClose={handleClose}
        footer={() => (
          <div>
            <TButton
              class='disable-confirm-btn'
              theme='danger'
              loading={submitting.value}
              disabled={!preview.value}
              onClick={handleConfirm}
            >
              {t('停用')}
            </TButton>
            <TButton theme='default' disabled={submitting.value} onClick={handleClose}>
              {t('取消')}
            </TButton>
          </div>
        )}
      >
        <div class='cluster-disable-dialog-content'>
          <div class='disable-index-set'>
            {t('索引集')}：{indexSetName.value}
          </div>
          <div class='disable-section'>
            <div class='disable-section-title'>{t('将删除（不可恢复）')}</div>
            {renderDeleteContent()}
          </div>
          <div class='disable-section'>
            <div class='disable-section-title'>{t('将保留')}</div>
            <div>{t('默认告警组、原始日志')}</div>
          </div>
          <TAlert
            class='disable-warning'
            theme='warning'
            message={t('停用后页面回到未接入状态。再次接入会拉起原来的聚类任务，沿用已有模型和 Pattern。')}
          />
        </div>
      </TDialog>
    );
  },
});
