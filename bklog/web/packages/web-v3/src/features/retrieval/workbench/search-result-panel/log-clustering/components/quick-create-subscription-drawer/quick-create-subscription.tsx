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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { MessagePlugin as TDesignMessage, Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { Component, Prop } from 'vue-property-decorator';
import { Component as tsc, ofType } from 'vue-tsx-support';

import CreateSubscriptionForm from './create-subscription-form';

import type { TestSendingTarget } from './types/index';

interface IProps {
  modelValue?: boolean;

  // Public props/events already installed by the source decorators.
  "scenario"?: string;
  "indexSetId"?: number | string;
  'onUpdate:modelValue'?: (value: boolean) => void;
}

@Component({
  emits: ['update:modelValue'],
  components: {
    CreateSubscriptionForm,
  },
})
class QuickCreateSubscription extends tsc<IProps> {
  @Prop({ type: Boolean }) modelValue!: boolean;
  @Prop({ type: String, default: 'clustering' }) scenario!: string;
  @Prop({ type: [Number, String], default: 0 }) indexSetId!: number | string;

  isSaving = false;
  isSending = false;
  isShowSendingSuccessDialog = false;
  handleSave() {
    (this.$refs.refOfCreateSubscriptionForm as any)?.validateAllForms?.().then((response: unknown) => {
      this.isSaving = true;
      ServicesInstance.newReport.createOrUpdateReport({
          data: response,
        })
        .then(() => {
          TDesignMessage("success", { content: this.$t('保存成功') });
          this.$emit('update:modelValue', false);
        })
        .finally(() => {
          this.isSaving = false;
        });
    });
  }

  async testSending(to: TestSendingTarget) {
    const tempFormData = await (this.$refs.refOfCreateSubscriptionForm as any)?.validateAllForms?.();
    if (!tempFormData) {
      return;
    }
    const formData = structuredClone(tempFormData);
    if (to === 'self') {
      const selfChannels = [
        {
          is_enabled: true,
          subscribers: [
            {
              id: useApplicationStore().userMeta?.username || '',
              type: 'user',
              is_enabled: true,
            },
          ],
          channel_name: 'user',
        },
      ];
      formData.channels = selfChannels;
    }
    this.isSending = true;
    await ServicesInstance.newReport.sendReport({
        data: formData,
      })
      .then(() => {
        this.isShowSendingSuccessDialog = true;
      })
      .finally(() => {
        this.isSending = false;
      });
  }

  render() {
    return (
      <div>
        <t-drawer
          v-slots={{
            body: () => (this.modelValue) ? (
              <div class='quick-create-subscription-layout'>
                <div class='quick-create-subscription-slider-container'>
                  {/* @ts-ignore */}
                  <create-subscription-form
                    ref='refOfCreateSubscriptionForm'
                    index-set-id={this.indexSetId}
                    mode='create'
                    // 这里填 订阅场景、索引集 等已知参数
                    scenario={this.scenario}
                  />
                </div>
                <div class='footer-bar'>
                  <TButton
                    style='width: 88px;'
                    loading={this.isSaving}
                    theme='primary'
                    onClick={this.handleSave}
                  >
                    {this.$t('保存')}
                  </TButton>
                  <TButton
                    style='width: 88px;'
                    loading={this.isSending}
                    theme='primary'

                    onClick={() => this.testSending('self')} variant={(true) ? 'outline' : 'base'}
                  >
                    {this.$t('测试发送')}
                  </TButton>
                  {/* 20240305 若默认测试发送只给自己，那么没必要再出一次气泡窗选择了 */}
                  {false}
                  <TButton theme="default"
                    style='width: 88px;'
                    onClick={() => this.$emit('update:modelValue', false)}
                  >
                    {this.$t('取消')}
                  </TButton>
                </div>
              </div>
            ) : null,
          }}
          size={'960'}
          drawerClassName={['bklog-compat-drawer', 'quick-create-subscription-slider'].filter(Boolean).join(' ')}
          closeOnOverlayClick={true}
          closeOnEscKeydown={true}
          closeBtn={true}
          footer={false}
          attach={'body'}
          visible={this.modelValue}
          header={this.$t('新增订阅')}
          onClose={() => (() => {
            this.$emit('update:modelValue', false);
          })()}
        ></t-drawer>

        <t-dialog
          v-slots={{
            header: () => (
              <div class='test-send-success-dialog-header'>
                <i
                  style='color: rgb(45, 202, 86);'
                  class='bk-icon icon-check-circle-shape'
                />
                <span style='margin-left: 10px;'>{this.$t('发送测试邮件成功')}</span>
              </div>
            ),
          }}
          closeOnOverlayClick={true}
          closeOnEscKeydown={true}
          dialogClassName={'test-sending-result-dialog'}
          width={480}
          footer={false}
          attach={'body'}
          visible={this.isShowSendingSuccessDialog}
          onClose={() => { this.isShowSendingSuccessDialog = false; }}
        >
          <div class='test-send-success-dialog-content'>{this.$t('邮件任务已生成, 请一分钟后到邮箱查看')}</div>
        </t-dialog>
      </div>
    );
  }
}
export default ofType().convert(QuickCreateSubscription);
