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
import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { defineComponent, onMounted, ref, computed } from 'vue';
import TextHighlight from '@/shared/ui/text-highlight';
import { renderCodeSampleSkeleton } from '@/shared/ui/loading/list-skeleton';

import { base64Encode } from '@/shared/lib/util';
import useLocale from '@/shared/composables/use-locale';




import './index.scss';

export default defineComponent({
  name: 'DebugTool',
  components: {
    TextHighlight,
  },
  props: {
    ruleList: {
      type: Array,
      default: () => [],
    },
    maxLogLength: {
      type: Number,
      default: 10_000,
    },
    collectorConfigId: {
      type: String,
      default: '',
    },
    indexSetId: {
      type: [String, Number],
      default: '',
    },
    isExternal: {
      type: Boolean,
      default: false,
    },
  },
  setup(props) {
    const { t } = useLocale();
    const store = useApplicationStore();

    const logOriginal = ref(''); // 日志源
    const debugRequest = ref(false); // 调试中
    const logOriginalRequest = ref(false); // 原始日志是否正在请求
    const effectOriginal = ref('');

    const cleanConfig = computed(() => store.indexSetFieldConfig.clean_config);

    const fillLogOriginal = (res: { data: string|any[]; }) => {
      if (res.data?.length) {
        const data = res.data[0];
        logOriginal.value = data.etl.data || '';
      }
    };

    // 获取原始日志内容
    const getLogOriginal = () => {
      const collectorConfigId = cleanConfig.value?.extra?.collector_config_id;
      if (props.isExternal && props.indexSetId) {
        logOriginalRequest.value = true;
        ServicesInstance.logClustering.sampleLog({
            params: {
              index_set_id: props.indexSetId,
            },
          })
          .then(fillLogOriginal)
          .catch(e => {
            console.error(e);
          })
          .finally(() => {
            logOriginalRequest.value = false;
          });
        return;
      }

      if (!(collectorConfigId || props.collectorConfigId)) {
        return;
      }

      logOriginalRequest.value = true;
      ServicesInstance.source.dataList({
          params: {
            collector_config_id: collectorConfigId || Number(props.collectorConfigId),
          },
        })
        .then(fillLogOriginal)
        .catch(e => {
          console.error(e);
        })
        .finally(() => {
          logOriginalRequest.value = false;
        });
    };

    const ruleArrToBase64 = (arr = []) => {
      try {
        const ruleNewList = arr.reduce((pre, cur) => {
          const key = Object.keys(cur)[0];
          const val = Object.values(cur)[0];
          const rulesStr = JSON.stringify(`${key}:${val}`);
          pre.push(rulesStr);
          return pre;
        }, []);
        const ruleArrStr = `[${ruleNewList.join(' ,')}]`;
        return base64Encode(ruleArrStr);
      } catch {
        return '';
      }
    };

    const handleClickDebug = () => {
      debugRequest.value = true;
      effectOriginal.value = '';
      const predefinedVariables = ruleArrToBase64(props.ruleList);
      const query = {
        input_data: logOriginal.value,
        predefined_varibles: predefinedVariables,
        max_log_length: props.maxLogLength,
      };
      ServicesInstance.logClustering.debug({ data: { ...query } })
        .then(res => {
          effectOriginal.value = res.data;
        })
        .finally(() => {
          debugRequest.value = false;
        });
    };

    const getHeightLightList = (str: string) => str.match(/#.*?#/g) || [];

    onMounted(() => {
      getLogOriginal();
    });

    return () => (
      <div class='debug-input-box'>
        <div class='debug-title'>{t('原始日志')}</div>
        <div v-loading={{ loading: logOriginalRequest.value, indicator: renderCodeSampleSkeleton }}>
          <t-textarea
            class='log-original-main'
            disabled={logOriginalRequest.value}
            placeholder=' '
            autosize={{ minRows: 4, maxRows: 4 }}
            value={logOriginal.value}
            onChange={(value: string) => (logOriginal.value = value)}
          />
        </div>

        <TButton
          class='debug-btn'
          disabled={!(logOriginal.value && props.ruleList.length)}
          loading={debugRequest.value}
          size='small'
          theme='primary'
          onClick={handleClickDebug}
        >
          <log-icon
            class='play-icon'
            type='bofang'
          />
        </TButton>
        <div class='debug-title'>{t('效果预览')}</div>
        <div
          class='effect-container'
          v-loading={{ loading: debugRequest.value, indicator: renderCodeSampleSkeleton }}
        >
          <text-highlight
            style='word-break: break-all'
            queries={getHeightLightList(effectOriginal.value)}
          >
            {effectOriginal.value}
          </text-highlight>
        </div>
      </div>
    );
  },
});
