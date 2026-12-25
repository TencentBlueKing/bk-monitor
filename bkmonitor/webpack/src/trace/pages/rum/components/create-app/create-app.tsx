/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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

import { Alert, Button, Form, Input, Tag } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useCreateApp } from '../../hooks/use-create-app';

import type { AccessMode, RumAccessApp } from '../../typings/access';

import './create-app.scss';

export default defineComponent({
  name: 'CreateApp',
  props: {
    mode: { type: String as PropType<AccessMode>, required: true },
    bizId: { type: Number, required: true },
    bizName: { type: String, required: true },
  },
  emits: {
    success: (_app: RumAccessApp) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const form = useCreateApp({ bizId: props.bizId, onCreated: app => emit('success', app) });
    return { t, ...form };
  },
  render() {
    return (
      <div class='rum-create-app-content'>
        <Alert
          theme='info'
          title={this.t('应用将创建在当前业务「{0}」下。', [this.bizName])}
        />
        <Form
          ref='form'
          formType='vertical'
          model={this.formData}
          rules={this.rules}
          onSubmit={this.submit}
        >
          <Form.FormItem
            label={this.t('应用名称（域名）')}
            property='app_name'
            required
          >
            <Input
              disabled={this.submitting}
              maxlength={50}
              modelValue={this.formData.app_name}
              placeholder={this.t('例如：shop.example.com')}
              onUpdate:modelValue={this.updateAppName}
            />
          </Form.FormItem>
          <Form.FormItem
            label={this.t('应用别名')}
            property='app_alias'
          >
            <Input
              v-model={this.formData.app_alias}
              disabled={this.submitting}
              maxlength={255}
              placeholder={this.t('默认复用应用域名')}
            />
          </Form.FormItem>
          <div class='rum-create-config'>
            <strong>{this.t('接入配置')}</strong>
            <Tag theme='info'>{this.t('Web 应用')}</Tag>
            <Tag theme='info'>{this.t('OT 协议')}</Tag>
          </div>
          <Button
            loading={this.submitting}
            theme='primary'
            nativeType='submit'
          >
            {this.mode === 'ai' ? this.t('创建并进入 AI 接入') : this.t('创建并进入手动接入')}
          </Button>
        </Form>
      </div>
    );
  },
});
