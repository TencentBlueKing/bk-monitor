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
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';


import { parsePermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import { ServicesInstance } from '@/platform/services';
import PermissionNotice from '@/shared/ui/common/permission-notice.vue';

import { defineComponent, onMounted, ref } from 'vue';



import { useRoute, useRouter } from "vue-router";

import './index.scss';
import { BK_LOG_STORAGE } from '@/app/state/store.type.ts';

export default defineComponent({
  setup() {
    const router = useRouter();
    const route = useRoute();
    const store = useApplicationStore();
    const errorMessage = ref('正在解析地址, 请稍候 ...');
    const permissionFailure = ref<PermissionFailure>();

    const linkId = route.params.linkId as string;

    if (!linkId) {
      router.push({ name: 'retrieve' });
      return;
    }

    const getLinkParams = () => {
      errorMessage.value = '正在解析地址, 请稍候 ...';
      permissionFailure.value = undefined;
      ServicesInstance.retrieve.getShareParams(
        { query: { token: linkId } },
        { catchIsShowMessage: false, permissionMode: 'local' },
      )
        .then(resp => {
          if (resp.result) {
            const data = resp.data.data;
            const { storage, indexItem, catchFieldCustomConfig } = data.store;
            store.updateStorage(storage);
            store.updateIndexItem(indexItem);
            store.SET_APP_STATE({
              bkBizId: storage[BK_LOG_STORAGE.BK_BIZ_ID],
              spaceUid: storage[BK_LOG_STORAGE.BK_SPACE_UID],
            });

            useRetrieveStore().updateCatchFieldCustomConfig(catchFieldCustomConfig);
            router.push({ ...data.route });
            return;
          }

          permissionFailure.value = parsePermissionFailure(resp);
          errorMessage.value = resp.message || '获取分享链接参数失败，请稍后重试！';
        })
        .catch(err => {
          permissionFailure.value = parsePermissionFailure(err);
          errorMessage.value = err?.message || err || '获取分享链接参数失败，请稍后重试！';
        });
    };

    onMounted(() => {
      getLinkParams();
    });

    return () => (
      <div class='analysis-animation-container'>
        {permissionFailure.value ? (
          <PermissionNotice failure={permissionFailure.value} onRetry={getLinkParams} />
        ) : <log-illustrated-exception
          style={{
            marginTop: '10%',
            position: 'absolute',
            left: '50%',
            transform: 'translateX(-50%)',
            top: '0',
          }}
          scene='part'
          type='search-empty'
        >
          {errorMessage.value}
        </log-illustrated-exception>}
      </div>
    );
  },
});
