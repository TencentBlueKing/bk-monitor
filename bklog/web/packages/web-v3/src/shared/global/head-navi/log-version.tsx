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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { PropType, computed, defineComponent, onBeforeUnmount, ref, watch } from 'vue';


// 版本日志对话框（Composition API + TSX）
import { Dialog as TDialog } from 'tdesign-vue-next';
import { CloseIcon } from 'tdesign-icons-vue-next';

import { axiosInstance } from '@/platform/http/index';

import './log-version.scss';

interface VersionItem {
  title: string;
  date: string;
  detail?: string;
}

export default defineComponent({
  emits: ["update:dialog-show","update:dialogShow"],

  name: 'LogVersion',
  props: {
    dialogShow: {
      type: Boolean as PropType<boolean>,
      default: false,
    },
  },
  setup(props, { emit }) {
    const store = useApplicationStore();
    const t = (msg: string) => ((window as any).$t ? (window as any).$t(msg) : msg);

    // state
    const show = ref<boolean>(false);
    const current = ref<number>(0);
    const active = ref<number>(0);
    const logList = ref<VersionItem[]>([]);
    // 仅右侧详情 Loading，左侧 TAB 切换时不整层刷新
    const detailLoading = ref<boolean>(false);
    let detailRequestId = 0;

    const isExternal = computed<boolean>(() => store.isExternal);
    const spaceUid = computed<string>(() => store.spaceUid);

    // computed
    const currentLog = computed<VersionItem>(() => {
      const empty: VersionItem = { title: '', date: '', detail: '' };
      return logList.value[active.value] || empty;
    });

    // watch dialogShow -> open & preload list
    watch(
      () => props.dialogShow,
      async v => {
        show.value = !!v;
        if (v) {
          if (!logList.value.length) {
            logList.value = await getVersionLogsList();
          }
          if (logList.value.length) {
            await handleItemClick(active.value);
          }
        }
      },
      { immediate: true },
    );

    onBeforeUnmount(() => {
      show.value = false;
      emit('update:dialog-show', false);
    });

    function handleValueChange(v: boolean) {
      emit('update:dialog-show', v);
    }

    async function handleItemClick(v = 0) {
      active.value = v;
      const currentItem = logList.value[active.value];
      if (currentItem?.detail) {
        detailLoading.value = false;
        return;
      }
      if (!currentItem) {
        return;
      }
      const requestId = ++detailRequestId;
      detailLoading.value = true;
      try {
        const detail = await getVersionLogsDetail();
        if (requestId !== detailRequestId) {
          return;
        }
        if (logList.value[active.value]?.title === currentItem.title) {
          logList.value[active.value].detail = detail as string;
        }
      } finally {
        if (requestId === detailRequestId) {
          detailLoading.value = false;
        }
      }
    }

    async function getVersionLogsList(): Promise<VersionItem[]> {
      const params: any = {
        method: 'get',
        url: `${(window as any).SITE_URL}version_log/version_logs_list/`,
        baseURL: '/',
        originalResponse: false,
      };
      if (isExternal.value) {
        params.headers = { 'X-Bk-Space-Uid': spaceUid.value };
      }
      const response = await axiosInstance(params).catch(_ => {
        console.warn(_);
        return { data: [] } as any;
      });
      // 响应拦截器可能返回 response.data，需要检查数据结构
      const responseData = response?.data !== undefined ? response.data : response;
      const listData = responseData?.data || responseData || [];
      return (Array.isArray(listData) ? listData : []).map((item: any) => ({
        title: item[0] || item.title || '',
        date: item[1] || item.date || '',
        detail: '',
      }));
    }

    async function getVersionLogsDetail(): Promise<string> {
      const params: any = {
        method: 'get',
        url: `${(window as any).SITE_URL}version_log/version_log_detail/`,
        params: { log_version: currentLog.value.title },
        baseURL: '/',
        originalResponse: false,
      };
      if (isExternal.value) {
        params.headers = { 'X-Bk-Space-Uid': spaceUid.value };
      }
      const response = await axiosInstance(params).catch(_ => {
        console.warn(_);
        return { data: '' } as any;
      });
      // 响应拦截器可能返回 response.data，需要检查数据结构
      const responseData = response?.data !== undefined ? response.data : response;
      return responseData?.data || responseData || '';
    }

    return () => (
      <TDialog
        attach='body'
        width='1105'
        dialogClassName='bklog-log-version-dialog'
        header={false}
        footer={false}
        closeBtn={false}
        visible={show.value}
        onClose={() => handleValueChange(false)}
        onVisibleChange={(visible: boolean) => handleValueChange(visible)}
      >
        <div class='bklog-v3-version'>
          <button
            type='button'
            class='bklog-v3-version-close'
            aria-label={t('关闭')}
            onClick={() => handleValueChange(false)}
          >
            <CloseIcon size='20px' />
          </button>
          <div class='bklog-v3-version-left'>
            <ul class='left-list'>
              {logList.value.map((item, index) => (
                <li
                  key={index}
                  class={['left-list-item', { 'item-active': index === active.value }]}
                  onClick={() => {
                    void handleItemClick(index);
                  }}
                >
                  <span class='item-title'>{item.title}</span>
                  <span class='item-date'>{item.date}</span>
                  {index === current.value ? <span class='item-current'>{t('当前版本')}</span> : null}
                </li>
              ))}
            </ul>
          </div>
          <div class='bklog-v3-version-right'>
            {detailLoading.value ? (
              <div
                class='detail-skeleton'
                role='status'
                aria-label={t('加载中')}
              >
                {/* 仅骨架占位，不预填真实标题/更新时间，避免详情回填后高度跳动 */}
                <div class='detail-skeleton__title'>
                  <span class='detail-skeleton__bar detail-skeleton__bar--title' />
                </div>
                <div class='detail-skeleton__content'>
                  {[96, 88, 92, 74, 90, 82, 94, 68, 86, 78, 91, 70].map((width, index) => (
                    <span
                      key={index}
                      class={[
                        'detail-skeleton__bar',
                        'detail-skeleton__bar--line',
                        index % 4 === 0 ? 'detail-skeleton__bar--section' : null,
                      ]}
                      style={{ width: `${width}%` }}
                    />
                  ))}
                </div>
              </div>
            ) : (
              <div
                class='detail-container'
                innerHTML={
                  (window as any).$xss
                    ? (window as any).$xss(currentLog.value.detail)
                    : (currentLog.value.detail as string)
                }
              />
            )}
          </div>
        </div>
      </TDialog>
    );
  },
});
