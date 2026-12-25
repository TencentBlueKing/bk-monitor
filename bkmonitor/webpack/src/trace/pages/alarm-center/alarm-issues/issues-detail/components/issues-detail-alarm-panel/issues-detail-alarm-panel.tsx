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
import { type PropType, defineComponent, onMounted, onUnmounted, provide, shallowReactive, watch } from 'vue';

import * as authMap from 'monitor-pc/pages/event-center/authority-map';
import { storeToRefs } from 'pinia';
import EventDetailHead from 'trace/pages/alarm-center/alarm-detail/components/event-detail-head';

import { getAuthorityMap, useAuthorityStore } from '../../../../../../store/modules/authority';
import DetailCommon from '../../../../common-detail/common-detail';
import { provideScopedAlarmCenterDetailStore } from '../../../../common-detail/composables/use-alarm-center-detail-context';
import { AlarmType } from '../../../../typings';

import type { AlarmCenterPanelTabType } from '@/pages/alarm-center/utils/constant';
import type { IAuthority } from '@/typings/authority';
import type { TdPrimaryTableProps } from '@blueking/tdesign-ui/.';

import './issues-detail-alarm-panel.scss';

export default defineComponent({
  name: 'IssuesDetailAlarmPanel',
  props: {
    refreshKey: { type: String, default: '' },
    /** 告警ID */
    alarmId: {
      type: String,
      required: true,
    },
    bizId: {
      type: [Number, String],
    },
    headerAffixedTop: {
      type: Object as PropType<TdPrimaryTableProps['headerAffixedTop']>,
      default: () => null,
    },
    /** 告警详情页签（视图/日志/调用链等）默认选中项 */
    defaultTab: {
      type: String as PropType<'' | AlarmCenterPanelTabType>,
      default: '',
    },
  },
  setup(props) {
    const { store: alarmCenterDetailStore, dispose: disposeScopedStore } = provideScopedAlarmCenterDetailStore();
    const { alarmId, alarmDetail, bizId } = storeToRefs(alarmCenterDetailStore);
    const authorityStore = useAuthorityStore();
    const authority = shallowReactive<IAuthority>({
      map: authMap,
      auth: {},
      showDetail: authorityStore.getAuthorityDetail,
    });

    provide('authority', authority);

    watch(
      () => [props.alarmId, props.bizId, props.refreshKey],
      () => {
        if (props.alarmId) {
          const sameAlarm = alarmCenterDetailStore.alarmType === AlarmType.ALERT && bizId.value === +props.bizId && alarmId.value === props.alarmId;
          alarmCenterDetailStore.alarmType = AlarmType.ALERT;
          bizId.value = +props.bizId;
          alarmId.value = props.alarmId;
          if (sameAlarm) alarmCenterDetailStore.getAlertDetailData();
        }
      },
      { immediate: true }
    );

    onUnmounted(() => {
      disposeScopedStore();
    });
    const init = async () => {
      authority.auth = await getAuthorityMap(authMap);
    };

    onMounted(() => {
      init();
    });

    return {
      alarmDetail,
    };
  },
  render() {
    return (
      <div class='issues-detail-alarm-panel'>
        <EventDetailHead
          isFullscreen={true}
          showBlankBtn={false}
          showFeedbackBtn={false}
          showFullScreenBtn={false}
          showStepBtn={false}
        />
        <DetailCommon
          defaultTab={this.defaultTab}
          headerAffixedTop={this.headerAffixedTop}
        />
      </div>
    );
  },
});
