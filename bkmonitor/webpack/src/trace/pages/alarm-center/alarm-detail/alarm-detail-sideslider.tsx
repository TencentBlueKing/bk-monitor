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
import {
  type PropType,
  defineComponent,
  onMounted,
  onUnmounted,
  provide,
  shallowReactive,
  shallowRef,
  watch,
} from 'vue';

import { Sideslider } from 'bkui-vue';
import * as authMap from 'monitor-pc/pages/event-center/authority-map';
import { storeToRefs } from 'pinia';

import DetailCommon from '../common-detail/common-detail';
import { AlarmType } from '../typings';
import ActionDetailHead from './components/action-detail-head';
import ActionDetail from './components/action-detail/action-detail';
import DiagnosticAnalysis from './components/diagnostic-analysis/diagnostic-analysis';
import { useAiWhaleSidebar } from './components/diagnostic-analysis/use-ai-whale-sidebar';
import EventDetailHead from './components/event-detail-head';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';
import { getAuthorityMap, useAuthorityStore } from '@/store/modules/authority';

import type { AlarmCenterPanelTabType } from '@/pages/alarm-center/utils/constant';
import type { IAuthority } from '@/typings/authority';

import './alarm-detail-sideslider.scss';

export default defineComponent({
  name: 'AlarmCenterDetail',
  props: {
    alarmBizId: {
      type: Number,
      default: +window.bk_biz_id,
    },
    alarmId: {
      type: String,
      required: true,
    },
    alarmType: {
      type: String as PropType<AlarmType>,
      default: AlarmType.ALERT,
    },
    defaultTab: {
      type: String as PropType<'' | AlarmCenterPanelTabType>,
      default: '',
    },
    show: {
      type: Boolean,
      required: true,
    },
    /** 是否展示上一步和下一步按钮 */
    showStepBtn: {
      type: Boolean,
      default: true,
    },
  },
  emits: ['update:show', 'previous', 'next'],
  setup(props, { emit }) {
    const isFullscreen = shallowRef(false);
    const alarmCenterDetailStore = useAlarmCenterDetailStore();
    const { alarmId, actionId, alarmType, bizId } = storeToRefs(alarmCenterDetailStore);
    const authorityStore = useAuthorityStore();
    const authority = shallowReactive<IAuthority>({
      map: authMap,
      auth: {},
      showDetail: authorityStore.getAuthorityDetail,
    });

    // 侧滑展开且为告警详情时，小鲸才能内嵌为侧边栏
    const aiWhaleSidebar = useAiWhaleSidebar(() => props.show && alarmType.value === AlarmType.ALERT);

    provide('authority', authority);

    watch(
      () => [props.show, props.alarmId, props.alarmBizId, props.alarmType],
      () => {
        if (!props.show) {
          if (alarmId.value === props.alarmId || actionId.value === props.alarmId) alarmCenterDetailStore.reset();
          return;
        }
        bizId.value = props.alarmBizId;
        alarmType.value = props.alarmType;
        if (props.alarmType === AlarmType.ALERT) alarmId.value = props.alarmId;
        else actionId.value = props.alarmId;
      },
      { immediate: true }
    );
    onUnmounted(() => {
      if (alarmId.value === props.alarmId || actionId.value === props.alarmId) alarmCenterDetailStore.reset();
    });

    const init = async () => {
      authority.auth = await getAuthorityMap(authMap);
    };

    onMounted(() => {
      init();
    });

    const handleShowChange = (isShow: boolean) => {
      emit('update:show', isShow);
    };

    const handlePreviousDetail = () => {
      emit('previous');
    };

    const handleNextDetail = () => {
      emit('next');
    };

    const handleBlank = () => {
      const hash = `#/trace/alarm-center/detail/${props.alarmId}`;
      const url = `${location.origin}${location.pathname}?bizId=${props.alarmBizId}${hash}`;
      window.open(url, '_blank');
    };

    // 处理全屏切换事件
    const handleFullscreenChange = (value: boolean) => {
      isFullscreen.value = value;
    };

    const renderHeader = () => {
      switch (alarmType.value) {
        case AlarmType.ALERT:
          return (
            <EventDetailHead
              isFullscreen={isFullscreen.value}
              showAiDiagnosis={aiWhaleSidebar.entryEnabled.value}
              showStepBtn={props.showStepBtn}
              onAiAnalysisShowChange={aiWhaleSidebar.diagnose}
              onBlank={handleBlank}
              onNext={handleNextDetail}
              onPrevious={handlePreviousDetail}
              onToggleFullscreen={handleFullscreenChange}
            />
          );
        case AlarmType.ACTION:
          return (
            <ActionDetailHead
              isFullscreen={isFullscreen.value}
              onToggleFullscreen={handleFullscreenChange}
            />
          );
      }
    };

    const renderContent = () => {
      switch (alarmType.value) {
        case AlarmType.ALERT:
          return (
            <div class='alarm-center-detail-wrapper'>
              <DetailCommon defaultTab={props.defaultTab} />
              {aiWhaleSidebar.docked.value && (
                <DiagnosticAnalysis
                  onClose={aiWhaleSidebar.closeSidebar}
                  onDocked={aiWhaleSidebar.onDocked}
                />
              )}
            </div>
          );
        case AlarmType.ACTION:
          return <ActionDetail />;
      }
    };

    return {
      isFullscreen,
      handlePreviousDetail,
      handleNextDetail,
      handleShowChange,
      renderHeader,
      renderContent,
    };
  },
  render() {
    return (
      <Sideslider
        width={this.isFullscreen ? '100%' : '80%'}
        extCls='alarm-detail-sideslider'
        v-slots={{
          header: this.renderHeader,
          default: this.renderContent,
        }}
        isShow={this.show}
        render-directive='if'
        onUpdate:isShow={this.handleShowChange}
      />
    );
  },
});
