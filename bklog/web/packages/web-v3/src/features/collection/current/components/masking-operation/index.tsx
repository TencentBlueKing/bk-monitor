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
import { useCollectionStore } from '@/app/state/domains/collection-store';


import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { computed, defineComponent, onBeforeUnmount, onMounted, ref } from 'vue';


import { renderDrawerFormSkeleton } from '@/shared/ui/loading/drawer-skeleton';
import { Z_INDEX_LAYERS } from '@/shared/global/overlay/z-index-manager.js';
import MaskingField from '@/features/masking/components/masking-field';
import useLocale from '@/shared/composables/use-locale';
import { usePageChangeDetector } from '@/shared/composables/use-page-change-detector';
import { hasChangesSince } from '@/shared/lib/change-detector';

import { useRoute, useRouter } from "vue-router";

import './index.scss';

type IndexSetId = number | string;

interface IMaskingCollectData {
  index_set_id?: IndexSetId;
  [key: string]: unknown;
}

export default defineComponent({
  name: 'V2MaskingOperation',

  setup() {
    const { t } = useLocale();
    const route = useRoute();
    const router = useRouter();
    const store = useApplicationStore();
    const maskingFieldRef = ref<any>(null);
    const loading = ref(true);
    const submitLoading = ref(false);
    let disposed = false;
    onBeforeUnmount(() => { disposed = true; });
    const collectData = ref<IMaskingCollectData>({});
    // MaskingField 在 created 阶段请求数据且不监听 collectData，需等待真实 index_set_id 就绪后再挂载。
    const isCollectDataReady = ref(false);
    let baseline: ReturnType<MaskingField['getQueryConfigParams']> | undefined;
    usePageChangeDetector({
      hasChanges: () => {
        const field = maskingFieldRef.value;
        return submitLoading.value || !!field?.isShowRuleSideslider ||
          (baseline !== undefined && hasChangesSince(baseline, field.getQueryConfigParams()));
      },
    });

    const typeKey = computed(() => String(route.query.typeKey || ''));
    const isCollectMaskingRoute = computed(() => route.name === 'collectMasking');
    const useIndexSetParam = computed(() => {
      return !isCollectMaskingRoute.value || ['bkdata', 'es'].includes(typeKey.value);
    });
    const isCollectMasking = computed(() => {
      return isCollectMaskingRoute.value && !['bkdata', 'es', 'custom_report'].includes(typeKey.value);
    });
    const isHiddenSyncNum = computed(() => {
      return (
        ['bkdata-index-set-masking', 'es-index-set-masking'].includes(String(route.name)) ||
        ['bkdata', 'es'].includes(typeKey.value)
      );
    });

    const goBack = () => {
      const { backRoute, ...query } = route.query;
      if (backRoute) {
        router.push({
          name: String(backRoute),
          query: {
            ...query,
            spaceUid: store.spaceUid,
          },
        });
        return;
      }
      router.go(-1);
    };

    const setIndexSetData = () => {
      collectData.value = {
        index_set_id: route.params.indexSetId || route.params.collectorId,
      };
      isCollectDataReady.value = Boolean(collectData.value.index_set_id);
      loading.value = false;
    };

    const setCollectData = async () => {
      const collectorId = route.params.collectorId;
      if (!collectorId) {
        setIndexSetData();
        return;
      }

      loading.value = true;
      try {
        const res = await ServicesInstance.collect.details({
          params: { collector_config_id: collectorId },
        });
        if (disposed || !res?.data?.index_set_id) return;

        collectData.value = res.data;
        isCollectDataReady.value = true;
        useCollectionStore().setCurCollect(collectData.value);
      } catch (err) {
        console.log('获取采集配置详情失败:', err);
      } finally {
        loading.value = false;
      }
    };

    const initData = async () => {
      if (!store.isShowMaskingTemplate) {
        loading.value = false;
        router.replace({ name: 'retrieve' });
        return;
      }

      if (useIndexSetParam.value) {
        setIndexSetData();
        return;
      }

      await setCollectData();
    };

    const submitSelectRule = async (stepChange = false) => {
      if (loading.value || submitLoading.value || !isCollectDataReady.value || !baseline) return;

      const data = maskingFieldRef.value?.getQueryConfigParams?.();
      const isUpdate = maskingFieldRef.value?.isUpdate;
      if (!(data?.field_configs?.length || isUpdate)) {
        goBack();
        return;
      }

      let requestStr = isUpdate ? ServicesInstance.masking.updateDesensitizeConfig : ServicesInstance.masking.createDesensitizeConfig;
      if (!data.field_configs.length && isUpdate) {
        requestStr = ServicesInstance.masking.deleteDesensitizeConfig;
      }

      try {
        submitLoading.value = true;
        const res = await requestStr({
          params: { index_set_id: collectData.value?.index_set_id },
          data,
        });
        if (disposed || !res.result) return;
        baseline = data;
        if (stepChange) {
          submitLoading.value = false;
          TDesignMessage("success", { content: t('操作成功') });
          goBack();
        }
      } catch (err) {
        console.log('保存脱敏配置失败:', err);
      } finally {
        submitLoading.value = false;
      }
    };

    onMounted(initData);

    return () => (
      <div
        class='v2-masking-operation'
        v-loading={{
          loading: loading.value,
          indicator: renderDrawerFormSkeleton,
          zIndex: Z_INDEX_LAYERS.PAGE_TOP,
        }}
      >
        <div class='masking-field-box' inert={submitLoading.value}>
          {isCollectDataReady.value && (
            <MaskingField
              ref={maskingFieldRef}
              collectData={collectData.value}
              isHiddenSyncNum={isHiddenSyncNum.value}
              isIndexSetMasking={isCollectMasking.value}
              onInitEditComparedData={() => { baseline = maskingFieldRef.value.getQueryConfigParams(); }}
              onChangeData={() => submitSelectRule()}
            />
          )}
        </div>
        <div class='submit-content'>
          <TButton
            theme='primary'
            disabled={loading.value || submitLoading.value || !isCollectDataReady.value}
            loading={submitLoading.value}
            onClick={() => submitSelectRule(true)}
          >
            {t('应用')}
          </TButton>
          <TButton
            theme='default'
            disabled={submitLoading.value}
            onClick={goBack}
          >
            {t('取消')}
          </TButton>
        </div>
      </div>
    );
  },
});
