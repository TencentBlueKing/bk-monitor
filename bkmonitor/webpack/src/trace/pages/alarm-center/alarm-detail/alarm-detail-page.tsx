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
import { defineComponent, onMounted, onUnmounted, provide, shallowReactive, watch } from 'vue';

import * as authMap from 'monitor-pc/pages/event-center/authority-map';
import { storeToRefs } from 'pinia';

import DetailCommon from '../common-detail/common-detail';
import { AlarmType } from '../typings';
import DiagnosticAnalysis from './components/diagnostic-analysis/diagnostic-analysis';
import { useAiWhaleSidebar } from './components/diagnostic-analysis/use-ai-whale-sidebar';
import EventDetailHead from './components/event-detail-head';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';
import { getAuthorityMap, useAuthorityStore } from '@/store/modules/authority';

import type { IAuthority } from '@/typings/authority';

import './alarm-detail-page.scss';

export default defineComponent({
  name: 'AlarmCenterDetail',
  props: {
    alarmId: {
      type: String,
      required: true,
    },
  },
  setup(props) {
    const alarmCenterDetailStore = useAlarmCenterDetailStore();
    const { alarmId, alarmDetail } = storeToRefs(alarmCenterDetailStore);
    const authorityStore = useAuthorityStore();
    const authority = shallowReactive<IAuthority>({
      map: authMap,
      auth: {},
      showDetail: authorityStore.getAuthorityDetail,
    });

    const aiWhaleSidebar = useAiWhaleSidebar(true);

    provide('authority', authority);

    watch(
      () => props.alarmId,
      newVal => {
        if (newVal) {
          alarmCenterDetailStore.alarmType = AlarmType.ALERT;
          alarmId.value = newVal;
        }
      },
      { immediate: true }
    );

    onUnmounted(() => {
      if (alarmId.value === props.alarmId) alarmCenterDetailStore.reset();
    });

    const init = async () => {
      authority.auth = await getAuthorityMap(authMap);
    };

    onMounted(() => {
      init();
    });

    return {
      alarmDetail,
      aiWhaleSidebar,
    };
  },
  render() {
    return (
      <div class='alarm-center-detail-page'>
        <EventDetailHead
          isFullscreen={true}
          showAiDiagnosis={this.aiWhaleSidebar.entryEnabled.value}
          showBlankBtn={false}
          showFullScreenBtn={false}
          showStepBtn={false}
          onAiAnalysisShowChange={this.aiWhaleSidebar.diagnose}
        />
        <div class='alarm-center-detail-page-content'>
          <DetailCommon />
          {this.aiWhaleSidebar.docked.value && (
            <DiagnosticAnalysis
              onClose={this.aiWhaleSidebar.closeSidebar}
              onDocked={this.aiWhaleSidebar.onDocked}
            />
          )}
        </div>
      </div>
    );
  },
});
