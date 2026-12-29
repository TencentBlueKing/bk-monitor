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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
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

import { useI18n } from 'vue-i18n';

import type { CreateIssueDisplayInfo } from '../types';

export default defineComponent({
  name: 'FollowUpCreateResultContent',
  props: {
    /** 新建 Issue ID */
    issueId: {
      type: String,
      default: '',
    },
    /** 新建 Issue 名称 */
    issueName: {
      type: String,
      default: '',
    },
    /** 预期解决时间文案 */
    expectedTimeText: {
      type: String,
      default: '',
    },
    /** 超时通知提醒人文案 */
    remindText: {
      type: String,
      default: '',
    },
    /** 是否请求快捷屏蔽 */
    shieldRequested: {
      type: Boolean,
      default: false,
    },
    /** 快捷屏蔽失败信息；null 表示无失败 */
    shieldError: {
      type: String as PropType<null | string>,
      default: null,
    },
    /** 快捷屏蔽展示信息 */
    shieldDisplay: {
      type: Object as PropType<CreateIssueDisplayInfo['shield']>,
      default: () => ({
        dimensions: '--',
        enabled: false,
        end_time: '',
        strategy: '--',
      }),
    },
  },
  emits: {
    openIssueDetail: (issueId: string) => typeof issueId === 'string',
  },
  setup() {
    const { t } = useI18n();

    return { t };
  },
  render() {
    const isShieldCreated = this.shieldRequested && this.shieldError === null;
    return (
      <div class='alarm-follow-up-create-result'>
        <div
          class='alarm-follow-up-create-result__link'
          onClick={() => this.$emit('openIssueDetail', this.issueId)}
        >
          {this.t('{name}已创建并关联告警', { name: this.issueName })}
        </div>
        {this.shieldRequested ? (
          <div
            class={[
              'alarm-follow-up-create-result__shield-status',
              { 'is-error': this.shieldError !== null },
            ]}
          >
            {this.shieldError !== null
              ? this.shieldError
                ? this.t('本次屏蔽创建失败：{error}', { error: this.shieldError })
                : this.t('本次屏蔽创建失败')
              : this.t('本次屏蔽已创建。')}
          </div>
        ) : (
          <div class='alarm-follow-up-create-result__shield-status'>{this.t('本次未创建屏蔽。')}</div>
        )}
        <div class='alarm-follow-up-create-result__expected'>
          {this.t('预期解决时间：{time}；到期前 15 分钟提醒。', {
            time: this.expectedTimeText,
          })}
        </div>
        {isShieldCreated ? (
          <div class='alarm-follow-up-create-result__strategy'>
            {this.t('策略：{strategy}\u3000维度：{dimensions}', {
              strategy: this.shieldDisplay.strategy || '--',
              dimensions: this.shieldDisplay.dimensions || '--',
            })}
          </div>
        ) : undefined}
        <div class='alarm-follow-up-create-result__row alarm-follow-up-create-result__row--remind'>
          <span class='alarm-follow-up-create-result__label alarm-follow-up-create-result__label--remind'>
            {this.t('超时通知提醒人：')}
          </span>
          <span class='alarm-follow-up-create-result__value alarm-follow-up-create-result__value--remind'>
            {this.remindText}
          </span>
        </div>
        {isShieldCreated ? (
          <div class='alarm-follow-up-create-result__row alarm-follow-up-create-result__row--endtime'>
            <span class='alarm-follow-up-create-result__label'>{this.t('屏蔽结束时间：')}</span>
            <span class='alarm-follow-up-create-result__value'>{this.shieldDisplay.end_time || '--'}</span>
          </div>
        ) : undefined}
      </div>
    );
  },
});
