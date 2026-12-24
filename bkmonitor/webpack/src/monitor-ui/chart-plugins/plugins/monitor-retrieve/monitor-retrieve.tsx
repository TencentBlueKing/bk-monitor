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
import Vue from 'vue';
import * as MonitorLogPackage from '@blueking/monitor-apm-log/main';

import { Component, Inject, InjectReactive } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import {
  i18n,
  initGlobalComponents,
  initMonitorState,
  initWindowState,
  MonitorApmLog as Log,
  logStore,
} from '@blueking/monitor-apm-log/main';
import dayjs from 'dayjs';
import { serviceLogInfo, serviceRelationList } from 'monitor-api/modules/apm_log';
import { handleTransformToTimestamp } from 'monitor-pc/components/time-range/utils';

import ApmTraceSlider from '../apm-trace-slider';

// New log packages own a Vue3 runtime behind the existing mount protocol.
// Older published packages continue using the host's Vue2 constructor.
const LogApplication = (MonitorLogPackage as unknown as { Vue2?: typeof Vue }).Vue2 || Vue;

import type { IViewOptions } from '../../typings';
import type { TimeRangeType } from 'monitor-pc/components/time-range/time-range';

import './monitor-retrieve.scss';
import '@blueking/monitor-apm-log/css/main.css';

export const APM_LOG_ROUTER_QUERY_KEYS = ['search_mode', 'addition', 'keyword', 'indexId', 'unionList'];
@Component
export default class MonitorRetrieve extends tsc<void> {
  @InjectReactive('timeRange') readonly timeRange!: TimeRangeType;
  @InjectReactive('timezone') readonly timezone: string;
  // 是否立即刷新
  @InjectReactive('refreshImmediate') readonly refreshImmediate: string;
  // 视图变量
  @InjectReactive('viewOptions') readonly viewOptions!: IViewOptions;
  // 当前使用的业务id
  @InjectReactive('bkBizId') readonly bkBizId: number | string;
  @Inject({ from: 'handleChartDataZoom', default: () => null }) readonly handleChartDataZoom: (value: any) => void;

  isInit = false;
  empty = true;
  loading = true;
  bklogContentDom: HTMLElement | null = null;
  bklogContentScrollTop = 0;
  showQuickJump = true;
  /** 打开 Trace 详情侧滑 */
  slideDetail: null | { appName: string; bizId?: number; traceId: string } = null;
  /** APM 日志 Vue 实例本地引用，避免被嵌套 monitor-trace-log 覆盖 window.mainComponent 后丢失 */
  apmLogInstance: any = null;
  private unwatchLogProps?: () => void;
  currentIndexSetInfo = {
    bizId: 0,
    indexSetId: 0,
  };

  get isCurrentIndexSetChanged() {
    return this.currentIndexSetInfo.bizId !== 0 && this.currentIndexSetInfo.indexSetId !== 0;
  }

  async created() {
    initWindowState();
    this.init();
  }
  beforeDestroy() {
    this.unwatchLogProps?.();
    if (!this.empty) {
      logStore.commit('resetState');
      const instance = this.apmLogInstance;
      this.apmLogInstance = null;
      // 嵌套 KeepAlive 的 trace-log 卸载时可能已误毁 window.mainComponent
      if (instance && !instance._isDestroyed) {
        instance.$destroy();
      }
      if (window.mainComponent === instance || window.mainComponent?._isDestroyed) {
        window.mainComponent = null;
      }
    }

    this.bklogContentDom?.removeEventListener('scroll', this.handleBklogContentScroll);
  }

  handleRelatedTraceClick(data: { appName: string; bkBizId: number; traceId: string }) {
    if (!data?.traceId) {
      return;
    }

    this.slideDetail = {
      appName: data.appName,
      bizId: data.bkBizId,
      traceId: data.traceId,
    };
  }

  handleSliderClose() {
    this.slideDetail = null;
    // Trace 侧滑里的 monitor-trace-log 会改写 window.mainComponent，关闭后还原给外层 APM 日志
    this.restoreApmLogWindowState();
  }

  /** 恢复 APM 日志包依赖的 window 全局标记与 mainComponent */
  restoreApmLogWindowState() {
    initWindowState();
    if (this.apmLogInstance && !this.apmLogInstance._isDestroyed) {
      window.mainComponent = this.apmLogInstance;
    }
  }

  // 处理索引集变化，跨业务的时候需要根据实际的业务id来跳转
  handleIndexSetChange(bizId: number, indexSetId: number) {
    this.currentIndexSetInfo = {
      bizId,
      indexSetId,
    };
  }

  async init() {
    this.loading = true;
    const data = await this.getServiceLogInfo();
    this.loading = false;
    if (data) {
      this.empty = false;
      const spaceUid =
        window.space_list.find(item => +item.bk_biz_id === +window.bk_biz_id)?.space_uid || window.bk_biz_id;
      window.space_uid = `${spaceUid}`;
      initMonitorState({
        bkBizId: window.bk_biz_id,
        spaceUid,
      });
      initGlobalComponents();
      this.apmLogInstance = new LogApplication({
        store: logStore,
        router: this.$router,
        i18n,
        render: h =>
          h(Log, {
            props: {
              appName: this.viewOptions.filters.app_name,
              serviceName: this.viewOptions.filters.service_name,
              indexSetApi: this.indexSetApi,
              timeRange: this.timeRange,
              timezone: this.timezone,
              refreshImmediate: this.refreshImmediate,
              handleChartDataZoom: this.handleChartDataZoom,
              handleRelatedTraceClick: this.handleRelatedTraceClick,
              handleIndexSetChange: this.handleIndexSetChange,
            },
          }),
      });
      this.unwatchLogProps?.();
      if (LogApplication !== Vue) {
        // Reactivity cannot be shared between the host's Vue2 and embedded Vue3.
        this.unwatchLogProps = this.$watch(
          () => [this.timeRange, this.timezone, this.refreshImmediate, this.viewOptions.filters.app_name,
            this.viewOptions.filters.service_name, this.$route.query, this.$route.params],
          () => this.apmLogInstance?.$forceUpdate(),
          { deep: true }
        );
      }
      window.mainComponent = this.apmLogInstance;
      await this.$nextTick();
      this.apmLogInstance.$mount(this.$el.querySelector('#main'));
      this.bklogContentDom = (await this.handleGetBklogContent()) as HTMLElement;
      this.bklogContentDom?.addEventListener('scroll', this.handleBklogContentScroll);
    } else {
      this.empty = true;
    }
  }

  async indexSetApi() {
    const { app_name, service_name } = this.viewOptions.filters;
    const [startTime, endTime] = handleTransformToTimestamp(this.timeRange);
    const data = await serviceRelationList({
      app_name,
      service_name,
      start_time: startTime,
      end_time: endTime,
    }).catch(() => []);
    return data;
  }

  async getServiceLogInfo() {
    const [startTime, endTime] = handleTransformToTimestamp(this.timeRange);
    const data = await serviceLogInfo({
      app_name: this.viewOptions.filters.app_name,
      service_name: this.viewOptions.filters.service_name,
      start_time: startTime,
      end_time: endTime,
    })
      .then(data => {
        return !!data;
      })
      .catch(() => {
        return false;
      });
    return data;
  }

  /**
   * @desc 关联日志
   */
  handleRelated() {
    const url = `${window.bk_log_search_url}#/manage/log-collection/collection-item?bizId=${
      this.bkBizId || window.bk_biz_id
    }`;
    window.open(url);
  }

  toUnixMilliseconds(value: unknown) {
    if (value === undefined || value === null || value === '') return '';
    const s = String(value).trim();
    if (/^\d+$/.test(s)) {
      const n = Number(s);
      return String(n).padEnd(13, '0');
    }
    const d = dayjs(s);
    return d.isValid() ? String(d.valueOf()) : s;
  }

  handleQuickJump(type: 'config' | 'log') {
    if (type === 'config') {
      const appName = this.$route.query['filter-app_name'];
      const serviceName = this.$route.query['filter-service_name'];
      const url = location.href.replace(
        location.hash,
        `#/apm/service-config?app_name=${appName}&service_name=${serviceName}`
      );
      window.open(url, '_blank');
    } else {
      const { from, to, indexId, unionList, start_time, end_time, addition, search_mode, keyword } = this.$route.query;
      const startMs = this.toUnixMilliseconds(start_time || from);
      const endMs = this.toUnixMilliseconds(end_time || to);
      let url = '';
      if (unionList) {
        url = `${window.bk_log_search_url}#/retrieve?bizId=${window.bk_biz_id}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}&unionList=${unionList}`;
      } else {
        const validIndexId = this.isCurrentIndexSetChanged ? this.currentIndexSetInfo.indexSetId : indexId;
        const validBizId = this.isCurrentIndexSetChanged ? this.currentIndexSetInfo.bizId : window.bk_biz_id;
        url = `${window.bk_log_search_url}#/retrieve/${validIndexId}?bizId=${validBizId}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}`;
      }
      window.open(url, '_blank');
    }
  }

  async handleGetBklogContent() {
    let timer = null;
    let target = null;
    return new Promise(resolve => {
      timer = setInterval(() => {
        target = document.querySelector('.v3-bklog-content');
        if (target) {
          clearInterval(timer);
          resolve(target);
        }
      }, 1000);
    });
  }

  handleBklogContentScroll() {
    this.bklogContentScrollTop = this.bklogContentDom?.scrollTop || 0;
    this.showQuickJump = this.bklogContentScrollTop <= 14;
  }

  render() {
    return (
      <div class='monitor-retrieve'>
        {this.showQuickJump && (
          <div
            style={{ top: `${14 - this.bklogContentScrollTop}px` }}
            class='quick-jump-container'
          >
            <bk-button
              class='quick-jump'
              size='small'
              theme='primary'
              outline
              text
              onClick={() => this.handleQuickJump('config')}
            >
              {this.$t('关联配置')}
              <i class='icon-monitor icon-fenxiang' />
            </bk-button>
            <bk-button
              class='quick-jump'
              size='small'
              theme='primary'
              outline
              text
              onClick={() => this.handleQuickJump('log')}
            >
              {this.$t('更多日志')}
              <i class='icon-monitor icon-fenxiang' />
            </bk-button>
          </div>
        )}
        {this.empty ? (
          <div class='apm-empty-log'>
            {this.loading ? (
              window.i18n.t('加载中...')
            ) : (
              <bk-exception type='building'>
                <span>{this.$t('暂无关联日志')}</span>
                <div class='text-wrap'>
                  <pre class='text-row'>
                    {this.$t(
                      '关联日志方法：\n1. 开启应用的日志上报开关，开启后会自动关联对应的索引集\n2. 在服务配置 - 关联日志出关联对应索引集\n3. 在 Span 中增加 IP 地址，将会自动关联此主机对应的采集项'
                    )}
                  </pre>
                  <bk-button
                    theme='primary'
                    onClick={() => this.handleRelated()}
                  >
                    {this.$t('日志采集')}
                  </bk-button>
                </div>
              </bk-exception>
            )}
          </div>
        ) : (
          <div id='main' />
        )}
        <ApmTraceSlider
          slideDetail={this.slideDetail}
          onSliderClose={this.handleSliderClose}
        />
      </div>
    );
  }
}
