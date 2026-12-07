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

import { computed, defineComponent, onBeforeUnmount, ref, watch } from 'vue';
import useLocale from '@/hooks/use-locale';
import useStore from '@/hooks/use-store';
import $http from '@/api';
import type { ClusteringDisablePreview } from '@/services/retrieve';
import type { IResponseData } from '@/services/type';

import './index.scss';

const PREVIEW_TIMEOUT = 10000;

export default defineComponent({
  name: 'DisableClusterDialog',
  props: {
    value: {
      type: Boolean,
      default: false,
    },
    indexId: {
      type: String,
      required: true,
    },
  },
  setup(props, { emit }) {
    const { t } = useLocale();
    const store = useStore();

    const preview = ref<ClusteringDisablePreview | null>(null);
    const previewLoading = ref(false);
    const previewFailed = ref(false);
    const submitting = ref(false);
    let previewSeq = 0;
    let previewTimer: ReturnType<typeof setTimeout> | null = null;

    const indexSetName = computed(
      () =>
        store.state.indexItem.items?.find(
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
        const request = $http.request(
          'retrieve/previewCloseClusteringAccess',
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
      emit('input', false);
    };

    const handleConfirm = async () => {
      if (!preview.value || submitting.value) return;
      submitting.value = true;
      try {
        await $http.request('retrieve/closeClusteringAccess', { params: { index_set_id: props.indexId } });
        submitting.value = false;
        emit('input', false);
        emit('success');
      } catch (error) {
        // 错误原文由请求层统一 Toast；状态可能已被他人改变，交给页面按最新状态重新渲染
        console.warn(error);
        submitting.value = false;
        emit('failed');
      }
    };

    watch(
      () => props.value,
      visible => {
        if (visible) {
          void fetchPreview();
          return;
        }
        previewSeq += 1;
        clearPreviewTimer();
      },
      { immediate: true },
    );

    onBeforeUnmount(() => {
      previewSeq += 1;
      clearPreviewTimer();
    });

    const renderDeleteContent = () => {
      if (previewFailed.value) {
        return (
          <bk-alert type='error'>
            <div slot='title'>
              {t('待删除数量获取失败，请重新获取后再停用。')}
              <bk-button
                class='disable-preview-reload'
                size='small'
                text
                theme='primary'
                on-click={fetchPreview}
              >
                {t('重新获取')}
              </bk-button>
            </div>
          </bk-alert>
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
      <bk-dialog
        ext-cls='cluster-disable-dialog'
        width={480}
        value={props.value}
        header-position='left'
        mask-close={false}
        esc-close={!submitting.value}
        show-mask
        title={t('确认停用日志聚类？')}
        render-directive='if'
        on-value-change={(visible: boolean) => !visible && handleClose()}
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
          <bk-alert
            class='disable-warning'
            type='warning'
            title={t(
              '停用后页面回到未接入状态。再次接入时按默认配置从头学习，停用前的聚类规则、Pattern 和备注不再展示。',
            )}
          />
        </div>
        <div slot='footer'>
          <bk-button
            class='disable-confirm-btn'
            theme='danger'
            loading={submitting.value}
            disabled={!preview.value}
            on-click={handleConfirm}
          >
            {t('停用')}
          </bk-button>
          <bk-button
            disabled={submitting.value}
            on-click={handleClose}
          >
            {t('取消')}
          </bk-button>
        </div>
      </bk-dialog>
    );
  },
});
