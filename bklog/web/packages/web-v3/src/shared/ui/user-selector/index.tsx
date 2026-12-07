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
import { computed, defineComponent, h, ref, toRaw, watch } from 'vue';

import useLocale from '@/shared/composables/use-locale';

import BkUserSelector from '@blueking/bk-user-selector/vue3';
import { configureNativeSdkComponent } from '@/platform/compat/native-sdk-vue';
import { resolveUserWebApiRoot } from '@/features/retrieval/core/user-api-root';
configureNativeSdkComponent(BkUserSelector);

import './index.scss';

export default defineComponent({
  name: 'ValidateUserSelector',
  components: {
    BkUserSelector,
  },
  props: {
    // 输入值
    value: {
      type: Array<string>,
      default: () => [],
    },
    // 占位符
    placeholder: {
      type: String,
      default: '',
    },
    // API 地址
    api: {
      type: String,
      default: '',
    },
    // 是否禁用
    disabled: {
      type: Boolean,
      default: false,
    },
    multiple: {
      type: Boolean,
      default: true,
    },
    customStyle: {
      type: String,
      default: 'width: 400px',
    },
    onChange: { type: Function },
  },
  emits: ['change', 'update'],

  setup(props, { emit }) {
    const { t } = useLocale();
    const store = useApplicationStore();

    const localValue = ref<string[]>([]);
    const isError = ref(false); // 是否显示错误状态

    const tenantId = computed(() => store.userMeta.bk_tenant_id);
    const enableMultiTenantMode = computed(() => !!tenantId.value);

    const apiBaseUrl = computed(() => {
      if (!enableMultiTenantMode.value) {
        return window.BK_LOGIN_URL;
      }

      return resolveUserWebApiRoot({
        nodeEnv: process.env.NODE_ENV,
        bkUserWebApiUrl: window.BK_USER_WEB_API_URL,
        bkPaasApiHost: window.BK_PAAS_API_HOST,
        pageProtocol: window.location.protocol,
      });
    });

    watch(
      () => props.value,
      () => {
        localValue.value = structuredClone(toRaw(props.value));
      },
      {
        immediate: true,
        deep: true,
      },
    );

    // 处理选择变化
    const handleChange = (val: string[]) => {
      const realVal = val.filter(item => item !== undefined);
      localValue.value = realVal;
      isError.value = !realVal.length;
      emit('change', realVal);
      emit('update', realVal);
    };

    // 失焦时校验
    const handleBlur = () => {
      isError.value = !props.value.length;
    };

    return () =>
      h('div', { class: 'validate-user-selector' }, [
        h(BkUserSelector, {
          style: props.customStyle,
          class: isError.value ? 'is-error' : '',
          apiBaseUrl: apiBaseUrl.value,
          disabled: props.disabled,
          emptyText: t('无匹配人员'),
          enableMultiTenantMode: enableMultiTenantMode.value,
          modelValue: localValue.value,
          multiple: props.multiple,
          placeholder: props.placeholder,
          tenantId: tenantId.value || '',
          onBlur: handleBlur,
          'onUpdate:modelValue': handleChange,
        }),
      ]);
  },
});
