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

import { type PropType, computed, defineComponent, shallowRef, useTemplateRef, watch } from 'vue';

import { Sideslider } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import CreateApp from '../create-app/create-app';
import AccessGuide from './access-guide';
import { useAppStore } from '@/store/modules/app';

import type { RumAccessApp, RumAccessEntry } from '../../typings/access';

import './sdk-report.scss';

export default defineComponent({
  name: 'SDKReport',
  props: {
    entry: { type: Object as PropType<RumAccessEntry>, default: null },
  },
  emits: {
    close: () => true,
    created: () => true,
    verified: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useAppStore();
    const form = useTemplateRef<InstanceType<typeof CreateApp>>('createForm');
    const createdApp = shallowRef<RumAccessApp>();
    const app = computed(() => props.entry?.type === 'guide' ? props.entry.app : createdApp.value);
    const mode = computed(() => props.entry?.type === 'create' ? props.entry.mode : 'ai');
    const bizId = computed(() => Number(app.value?.bk_biz_id ?? store.bizId));
    const bizName = computed(() => {
      const space = store.bizList.find(item => Number(item.id ?? item.bk_biz_id) === bizId.value);
      return space?.space_name || space?.name || `#${bizId.value}`;
    });
    const title = computed(() => {
      if (props.entry?.type === 'create' && mode.value === 'ai') return t('AI 快速接入');
      return app.value ? t('SDK 接入指引') : t('新建应用');
    });

    watch(() => props.entry, () => {
      createdApp.value = undefined;
    });
    const handleCreated = (result: RumAccessApp) => {
      createdApp.value = result;
      emit('created');
    };
    const finish = () => {
      emit('verified');
      emit('close');
    };
    const canClose = () => !form.value?.submitting;
    return { app, mode, bizId, bizName, title, handleCreated, finish, canClose };
  },
  render() {
    return (
      <Sideslider
        class='rum-sdk-report-sideslider'
        width='60%'
        beforeClose={this.canClose}
        isShow={!!this.entry}
        title={this.title}
        onUpdate:isShow={show => !show && this.$emit('close')}
      >
        {this.entry && (this.app ? (
          <AccessGuide
            key={`${this.bizId}:${this.app.app_name}`}
            app={this.app}
            bizName={this.bizName}
            initialMode={this.mode}
            onFinish={this.finish}
          />
        ) : (
          <CreateApp
            key={this.bizId}
            ref='createForm'
            bizId={this.bizId}
            bizName={this.bizName}
            mode={this.mode}
            onSuccess={this.handleCreated}
          />
        ))}
      </Sideslider>
    );
  },
});
