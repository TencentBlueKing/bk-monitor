/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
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
import { type PropType, defineComponent } from 'vue';

import { Button } from 'bkui-vue';
import { PROFILING_EXPLORE_PATH } from 'monitor-common/utils/profiling-url';
import { useI18n } from 'vue-i18n';

import ProfilingApmState from './components/profiling-apm-state';
import ProfilingApplication from './components/profiling-application';
import ProfilingApplicationTools from './components/profiling-application-tools';
import ProfilingEmptyState from './components/profiling-empty-state';
import { useProfilingApm } from './composables/use-profiling-apm';
import { getAppLink } from '@/utils/app-link';

import type { SelectionRange } from './types';
import type { ProfilingApplicationSnapshot, ProfilingExploreBridgeProps } from './types/apm';

import './profiling-explore.scss';

export default defineComponent({
  name: 'ProfilingExploreApm',
  props: {
    context: { type: Object as PropType<ProfilingExploreBridgeProps>, required: true },
  },
  emits: {
    queryChange: (_snapshot: ProfilingApplicationSnapshot) => true,
    timeRangeChange: (_range: SelectionRange) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const apm = useProfilingApm(props.context, snapshot => emit('queryChange', snapshot));
    function openExplore() {
      const snapshot = encodeURIComponent(JSON.stringify(apm.query.state.value));
      const url = getAppLink(`#${PROFILING_EXPLORE_PATH}?profiling=${snapshot}`, { withTimeRange: false });
      window.open(url, '_blank', 'noopener,noreferrer');
    }
    // Trace 链接已经携带 Span 对应的分析时间，不再以 APM 地址栏中的相对时间覆盖。
    function resolveTraceHref(query: Record<string, string>) {
      return getAppLink(`#/trace/home?${new URLSearchParams(query)}`, { withTimeRange: false });
    }
    return { ...apm, t, openExplore, resolveTraceHref };
  },
  render() {
    const q = this.query;
    return (
      <div class='profiling-explore is-apm-profiling'>
        <main class='profiling-main'>
          {this.status === 'ready' ? (
            <ProfilingApplication
              v-slots={{
                tools: () => (
                  <ProfilingApplicationTools
                    detail={q.detail.value}
                    state={q.state.value}
                    embedded
                    onModeChange={q.changeMode}
                  >
                    <Button
                      theme='primary'
                      text
                      onClick={this.openExplore}
                    >
                      {this.t('Profiling 检索')}
                      <i class='icon-monitor icon-fenxiang' aria-hidden='true' />
                    </Button>
                  </ProfilingApplicationTools>
                ),
                error: () => (
                  <ProfilingEmptyState
                    description={q.error.value}
                    icon='mc-alert'
                    title={this.t('暂时无法查询')}
                    tone='warning'
                  >
                    <Button
                      theme='primary'
                      onClick={q.loadService}
                    >
                      {this.t('重试')}
                    </Button>
                  </ProfilingEmptyState>
                ),
                empty: () => (
                  <ProfilingEmptyState
                    description={this.t('请调整时间范围或检索条件后重试')}
                    icon='trend'
                    title={this.t('当前服务暂无 Profiling 数据')}
                  >
                    <Button
                      theme='primary'
                      onClick={q.loadService}
                    >
                      {this.t('重试')}
                    </Button>
                  </ProfilingEmptyState>
                ),
              }}
              lockTimeRange={this.context.lockTimeRange}
              query={q}
              readonly={this.context.readonly}
              resolveTraceHref={this.resolveTraceHref}
              onZoom={range => this.$emit('timeRangeChange', range)}
            />
          ) : (
            <div class='profiling-application'>
              <ProfilingApmState
                key={this.status}
                bizId={this.context.bizId}
                enableError={this.enableError}
                enabling={this.enabling}
                info={this.serviceStatus}
                readonly={this.context.readonly}
                status={this.status}
                onEnable={this.enable}
                onRetry={this.checkStatus}
              />
            </div>
          )}
        </main>
      </div>
    );
  },
});
