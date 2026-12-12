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
import { defineComponent, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue';

import { storeToRefs } from 'pinia';
import { useI18n } from 'vue-i18n';

import { getAiWhale } from '@/components/ai-whale/handle';
import { useAlarmCenterDetailStore } from '@/store/modules/alarm-center-detail';

import type { AiWhaleDockHandle } from 'monitor-pc/components/ai-whale/types';

import './diagnostic-analysis.scss';

/** 小鲸选择侧边栏模式时在告警详情右侧的占位区域，全局唯一的 AI 小鲸停靠到这里 */
export default defineComponent({
  name: 'DiagnosticAnalysis',
  emits: ['close', 'docked'],
  setup(_, { emit }) {
    const { t } = useI18n();
    const { alarmId, bizId } = storeToRefs(useAlarmCenterDetailStore());
    const placeholderRef = shallowRef<HTMLElement>();
    let dockHandle: AiWhaleDockHandle | null = null;
    let disposed = false;

    const undock = () => {
      dockHandle?.undock();
      dockHandle = null;
    };

    const dock = async () => {
      const whale = await getAiWhale().catch(() => null);
      const el = placeholderRef.value;
      if (disposed) return;
      if (!el || !whale) {
        emit('close');
        return;
      }
      // 详情关闭时告警信息会先被清空
      if (!alarmId.value) {
        undock();
        return;
      }
      // 切换告警时直接重新停靠，避免浮窗闪现
      dockHandle = whale.dock({ el, alarmId: alarmId.value, bizId: bizId.value, onClose: () => emit('close') });
      emit('docked');
    };

    watch([alarmId, bizId], dock);
    onMounted(dock);
    onBeforeUnmount(() => {
      disposed = true;
      undock();
    });

    return { placeholderRef, t };
  },
  render() {
    return (
      <section
        ref='placeholderRef'
        class='diagnostic-analysis-panel-comp'
      >
        {this.t('加载中…')}
      </section>
    );
  },
});
