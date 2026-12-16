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
import { Component, Inject, InjectReactive, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import dayjs from 'dayjs';
import { isEqual } from 'lodash';

import { PROFILING_QUERY_KEY } from './constants';

import type { TimeRangeType } from 'monitor-pc/components/time-range/time-range';
import type { IViewOptions } from 'monitor-ui/chart-plugins/typings';
import type {
  ProfilingApplicationSnapshot,
  ProfilingExploreBridgeProps,
  ProfilingExploreHandle,
  ProfilingExploreMountOptions,
} from 'trace/pages/profiling-explore/types/apm';

import './profiling.scss';
import '@blueking/apm-vue3-for-vue2/index.css';

function readSnapshot(value: unknown): ProfilingApplicationSnapshot | undefined {
  if (typeof value !== 'string' || !value) return;
  try {
    const snapshot = JSON.parse(value);
    if (snapshot && typeof snapshot === 'object' && !Array.isArray(snapshot)) return snapshot;
  } catch {
    // 旧链接或不完整的参数不阻断服务页，具体可恢复的条件由 Vue3 检索模块校验。
  }
}

@Component
export default class ApmProfilingExplore extends tsc<object> {
  @InjectReactive('viewOptions') readonly viewOptions: IViewOptions;
  @InjectReactive('dashboardId') readonly dashboardId: string;
  @InjectReactive('timeRange') readonly timeRange: TimeRangeType;
  @InjectReactive('timezone') readonly timezone: string;
  @InjectReactive('refreshInterval') readonly refreshInterval: number;
  @InjectReactive('refreshImmediate') readonly refreshImmediate: string;
  @InjectReactive('readonly') readonly isReadonly: boolean;
  @InjectReactive('customRouteQuery') readonly customRouteQuery: Record<string, string>;
  @Inject('handleTimeRangeChange') readonly handleTimeRangeChange: (range: TimeRangeType) => void;
  @Inject('handleCustomRouteQueryChange') readonly changeRouteQuery: (query: Record<string, string>) => void;

  private instance: ProfilingExploreHandle = null;
  private generation = 0;
  private failed = false;

  get context(): ProfilingExploreBridgeProps {
    const { app_name, service_name } = this.viewOptions?.filters || {};
    return {
      appName: String(app_name ?? ''),
      serviceName: String(service_name ?? ''),
      bizId: Number(this.$store.getters.bizId),
      timeRange: [this.timeRange[0], this.timeRange[1]],
      timezone: this.timezone,
      refreshInterval: Number(this.refreshInterval),
      refreshImmediate: this.refreshImmediate,
      lockTimeRange: !!window.__BK_WEWEB_DATA__?.lockTimeRange,
      readonly: this.isReadonly,
      exploreQuery: readSnapshot(this.$route.query[PROFILING_QUERY_KEY]),
    };
  }

  mounted() {
    this.mountExplore();
  }

  // 同名服务换应用时先变路由，随后 CommonPage 重建。旧实例不能按新链接重查或回填。
  get isCurrentService() {
    const query = this.$route.query;
    // 首次挂载时服务上下文可能尚未就绪，允许 Vue3 先展示骨架并等待后续 update。
    if (!this.context.appName || !this.context.serviceName) return true;
    return (
      (!query['filter-app_name'] || query['filter-app_name'] === this.context.appName) &&
      (!query['filter-service_name'] || query['filter-service_name'] === this.context.serviceName)
    );
  }

  @Watch('context')
  syncContext(next: ProfilingExploreBridgeProps, previous: ProfilingExploreBridgeProps) {
    if (this.isCurrentService && !isEqual(next, previous)) this.instance?.update(next);
  }

  async mountExplore() {
    this.failed = false;
    const generation = ++this.generation;
    const tab = this.dashboardId;
    const routeName = this.$route.name;
    // 切换页签时 CommonPage 会先更新 dashboardId，等待新面板期间旧面板可能继续发出事件。
    const active = () =>
      generation === this.generation &&
      tab === this.dashboardId &&
      routeName === this.$route.name &&
      this.isCurrentService;
    const hostI18n = window.i18n;
    try {
      const { mountProfilingExplore } = await import(
        /* webpackChunkName: "ApmProfilingExplore" */ '@blueking/apm-vue3-for-vue2/profiling'
      ).finally(() => {
        window.i18n = hostI18n;
      });
      if (!active()) return;
      this.instance = mountProfilingExplore(this.$refs.root as HTMLElement, {
        props: this.context,
        onEvent: (...args) => {
          const { dashboardId } = this.$route.query;
          if (active() && (!dashboardId || dashboardId === tab)) this.onEvent(...args);
        },
      });
    } catch {
      if (active()) this.failed = true;
    }
  }

  onEvent(...[event, value]: Parameters<ProfilingExploreMountOptions['onEvent']>) {
    if (event === 'queryChange') {
      const snapshot = JSON.stringify(value);
      // CommonPage 先更新 customRouteQuery，再异步 replace，避免同一次操作在回写完成前重复提交。
      const current = this.customRouteQuery?.[PROFILING_QUERY_KEY] ?? this.$route.query[PROFILING_QUERY_KEY];
      if (snapshot === current || isEqual(value, readSnapshot(current))) return;
      this.changeRouteQuery({ [PROFILING_QUERY_KEY]: snapshot });
      return;
    }
    if (this.context.lockTimeRange) return;
    const range = value.map(time => dayjs(time).tz(this.timezone).format('YYYY-MM-DD HH:mm:ssZZ')) as TimeRangeType;
    if (!isEqual(range, this.timeRange)) this.handleTimeRangeChange(range);
  }

  beforeDestroy() {
    this.generation++;
    this.instance?.unmount();
    this.instance = null;
  }

  render() {
    return (
      <div class='apm-service-profiling'>
        {window.graph_watermark && (
          <div
            class='profiling-watermark'
            v-watermark={{
              text: window.user_name || window.username,
              font: '12px Arial',
              textColor: 'rgba(0, 0, 0, 0.045)',
              width: 240,
              height: 160,
              rotate: -30,
              staggered: true,
            }}
            aria-hidden='true'
          />
        )}
        {this.failed && (
          <div
            class='profiling-load-error'
            role='alert'
          >
            {this.$t('加载失败')}
            <bk-button
              text
              onClick={this.mountExplore}
            >
              {this.$t('重试')}
            </bk-button>
          </div>
        )}
        <div
          ref='root'
          class='profiling-mount'
          v-show={!this.failed}
        />
      </div>
    );
  }
}
