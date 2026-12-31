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
import { type PropType, defineAsyncComponent, defineComponent, KeepAlive, shallowRef } from 'vue';

import { Exception, Tab } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { DetailLoadStatus } from '../../detail-loading';
import AlarmRecords from './alarm-records';
import DimensionAnalysis from './dimension-analysis';
import AlarmCharts from './echarts/alarm-charts';
import GovernanceSkeleton from './governance/components/governance-skeleton/governance-skeleton';
import { ALARM_CENTER_VIEW_TAB_MAP } from '@/pages/alarm-center/utils/constant';

import type { AlarmDetail } from '../../../typings/detail';
import type { DateValue } from '@blueking/date-picker';

import './alarm-view.scss';
export default defineComponent({
  name: 'AlarmView',
  props: {
    detail: {
      type: Object as PropType<AlarmDetail>,
      default: () => null,
    },
    /** 业务ID */
    bizId: {
      type: Number,
    },
    /** 默认时间范围 */
    defaultTimeRange: {
      type: Array as unknown as PropType<DateValue>,
    },
  },
  emits: {
    relatedEventsTimeRange: (_val: string[]) => true,
  },
  setup(_props, { emit }) {
    const { t } = useI18n();
    const activeTab = shallowRef<string>(ALARM_CENTER_VIEW_TAB_MAP.DIMENSION);
    const loadGovernance = () =>
      defineAsyncComponent({
        loader: () => import('./governance/governance'),
        loadingComponent: () => <GovernanceSkeleton />,
        errorComponent: () => (
          <DetailLoadStatus
            message={t('告警治理加载失败')}
            error
            onRetry={() => {
              governance.value = loadGovernance();
            }}
          />
        ),
      });
    const governance = shallowRef(loadGovernance());
    const handleTabChange = (v: string) => {
      activeTab.value = v;
    };
    const handleRelatedEventsTimeRange = (timeRange: string[]) => {
      emit('relatedEventsTimeRange', timeRange);
    };
    return {
      t,
      governance,
      activeTab,
      handleTabChange,
      handleRelatedEventsTimeRange,
    };
  },
  render() {
    const Governance = this.governance;
    return (
      <div class='alarm-view'>
        {this.detail && (
          <div class='alarm-view-chart-wrapper'>
            {this.detail.hide_graph ? (
              <Exception
                class='alarm-chart-empty'
                description={this.t('当前 PromQL 无法按本条告警的维度组合过滤')}
                scene='part'
                type='empty'
              />
            ) : (
              <AlarmCharts
                bizId={this.bizId}
                defaultTimeRange={this.defaultTimeRange}
                detail={this.detail}
              />
            )}
          </div>
        )}
        <div class='alarm-view-tab'>
          <Tab
            active={this.activeTab}
            type='unborder-card'
            onUpdate:active={this.handleTabChange}
          >
            <Tab.TabPanel
              label={this.t('维度分析')}
              name={ALARM_CENTER_VIEW_TAB_MAP.DIMENSION}
            />
            <Tab.TabPanel
              label={this.t('告警治理')}
              name={ALARM_CENTER_VIEW_TAB_MAP.GOVERNANCE}
            />
            <Tab.TabPanel
              label={this.t('告警流转记录')}
              name={ALARM_CENTER_VIEW_TAB_MAP.ALARM_RECORDS}
            />
          </Tab>
          <KeepAlive>
            {this.activeTab === ALARM_CENTER_VIEW_TAB_MAP.DIMENSION ? (
              <DimensionAnalysis
                alertId={this.detail?.id}
                bizId={this.bizId}
                defaultTimeRange={this.defaultTimeRange}
                detail={this.detail}
                graphPanel={this.detail?.graph_panel}
              />
            ) : this.activeTab === ALARM_CENTER_VIEW_TAB_MAP.GOVERNANCE ? (
              <Governance detail={this.detail} />
            ) : (
              <AlarmRecords
                detail={this.detail}
                onRelatedEventsTimeRange={this.handleRelatedEventsTimeRange}
              />
            )}
          </KeepAlive>
        </div>
      </div>
    );
  },
});
