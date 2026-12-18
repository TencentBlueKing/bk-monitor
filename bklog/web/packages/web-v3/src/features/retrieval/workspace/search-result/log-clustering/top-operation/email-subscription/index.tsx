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
import { ServicesInstance } from '@/platform/services';

import { computed, defineComponent, onMounted, ref } from 'vue';
import { Popup as TPopup } from 'tdesign-vue-next';

import { useRoute } from 'vue-router';
import { debounce } from 'throttle-debounce';

import useLocale from '@/shared/composables/use-locale';
import CreateSubscription from './create-subscription/index';

import './index.scss';

export default defineComponent({
  emits: ["showGlobalDialog"],

  name: 'EmailSubscription',
  components: {
    CreateSubscription,
  },
  props: {
    isClusterActive: {
      type: Boolean,
      default: false,
    },
    indexId: {
      type: String,
      require: true,
    },
  },
  setup(props) {
    const store = useApplicationStore();
    const route = useRoute();
    const { t } = useLocale();

    const isCurrentIndexSetIdCreateSubscription = ref(false);
    const isShowQuickCreateSubscriptionDrawer = ref(false);
    const subscriptionMenuVisible = ref(false);

    const bkBizId = computed(() => store.bkBizId);

    const goToMySubscription = () => {
      subscriptionMenuVisible.value = false;
      window.bus.$emit('showGlobalDialog');
    };

    /**
     * 检查当前 索引集 是否创建过订阅。
     */
    const checkReportIsExisted = () => {
      ServicesInstance.newReport.getExistReports({
          query: {
            scenario: 'clustering',
            bk_biz_id: bkBizId.value,
            index_set_id: window.__IS_MONITOR_COMPONENT__ ? route.query.indexId : route.params.indexId,
          },
        })
        .then(response => {
          isCurrentIndexSetIdCreateSubscription.value = !!response.data.length;
        })
        .catch(e => console.error(e));
    };

    const checkReportIsExistedDebounce = debounce(1000, checkReportIsExisted);

    onMounted(() => {
      if (!props.isClusterActive) {
        return;
      }

      checkReportIsExistedDebounce();
    });

    return () => (
      <div class='email-subscription-main'>
        {isCurrentIndexSetIdCreateSubscription.value ? (
          <TPopup
            attach='body'
            placement='bottom-right'
            popperOptions={{ strategy: 'fixed' }}
            visible={subscriptionMenuVisible.value}
            onVisibleChange={visible => (subscriptionMenuVisible.value = visible)}
            v-slots={{
              default: () => (
                <div>
                  <div class='email-subscription'>
                    <log-icon
                      type='email'
                      common
                      v-log-tooltip={t('已订阅当前页面')}
                      class={{ 'is-subscribed': isCurrentIndexSetIdCreateSubscription.value }}
                    />
                  </div>
                </div>
              ),
              content: () => (
                <div>
                  <div class='dropdown-list'>
                    <div
                      class='item'
                      onClick={() => {
                        subscriptionMenuVisible.value = false;
                        isShowQuickCreateSubscriptionDrawer.value = true;
                      }}
                    >
                      <log-icon
                        type='circle-add'
                        class='item-icon'
                      />
                      <span class='item-title'>{t('新建订阅')}</span>
                    </div>
                    <div
                      class='item'
                      onClick={goToMySubscription}
                    >
                      <log-icon
                        type='overview-table'
                        class='item-icon'
                      />
                      <span class='item-title'>{t('我的订阅')}</span>
                    </div>
                  </div>
                </div>
              ),
            }}
            trigger='click'
          />
        ) : (
          <div
            class='email-subscription'
            onClick={() => (isShowQuickCreateSubscriptionDrawer.value = true)}
          >
            <log-icon
              common
              type='email'
              v-log-tooltip={t('邮件订阅')}
            />
          </div>
        )}
        <create-subscription
          value={isShowQuickCreateSubscriptionDrawer.value}
          index-id={props.indexId}
          scenario='clustering'
          onChange={(value: boolean) => (isShowQuickCreateSubscriptionDrawer.value = value)}
        />
      </div>
    );
  },
});
