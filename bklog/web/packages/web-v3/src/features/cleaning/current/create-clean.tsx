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
import { defineComponent, nextTick, onBeforeUnmount, onMounted, ref } from 'vue';

// import useLocale from '@/shared/composables/use-locale';
import { useRoute, useRouter } from 'vue-router';

import StepClean from '../../collection/current/components/create-operation/step3-clean';

import './create-clean.scss';

export default defineComponent({
  name: 'CreateClean',

  setup() {
    // const { t } = useLocale();
    const route = useRoute();
    const router = useRouter();
    const store = useApplicationStore();

    const rootRef = ref<HTMLElement | null>(null);
    const isFooterInline = ref(false);
    let resizeObserver: ResizeObserver | null = null;
    let mutationObserver: MutationObserver | null = null;
    let observedBox: Element | null = null;
    const footerGap = 32;
    const footerHeight = 48;
    const syncFooter = () => {
      const root = rootRef.value;
      if (!root || !resizeObserver) {
        return;
      }
      const box = root.querySelector('.classify-main-box');
      if (box && box !== observedBox) {
        if (observedBox) {
          resizeObserver.unobserve(observedBox);
        }
        resizeObserver.observe(box);
        observedBox = box;
      }
      if (!box) {
        isFooterInline.value = false;
        return;
      }
      isFooterInline.value = (box as HTMLElement).scrollHeight + footerGap + footerHeight <= root.clientHeight;
    };

    const goList = () => {
      const { backRoute, ...reset } = route.query;
      const routeName = 'log-clean-list';
      router.push({
        name: routeName,
        query: {
          ...reset,
          spaceUid: store.spaceUid,
        },
      });
    };

    onMounted(() => {
      resizeObserver = new ResizeObserver(() => {
        syncFooter();
      });
      if (rootRef.value) {
        resizeObserver.observe(rootRef.value);
        mutationObserver = new MutationObserver(() => {
          syncFooter();
        });
        mutationObserver.observe(rootRef.value, { childList: true, subtree: true });
      }
      nextTick(() => {
        syncFooter();
      });
    });
    onBeforeUnmount(() => {
      resizeObserver?.disconnect();
      mutationObserver?.disconnect();
      resizeObserver = null;
      mutationObserver = null;
      observedBox = null;
    });

    return () => {
      return (
        <div
          ref={rootRef}
          class={['v2-create-clean-main', { 'is-footer-inline': isFooterInline.value }]}
        >
          <StepClean
            isCleanField={true}
            onChangeSubmit={goList}
            onCancel={goList}
          />
        </div>
      );
    };
  },
});
