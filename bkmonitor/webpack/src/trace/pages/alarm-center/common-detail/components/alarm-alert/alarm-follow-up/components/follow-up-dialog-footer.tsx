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

import { Button } from 'bkui-vue';

import type { FollowUpDialogFooterConfig } from '../types';

export default defineComponent({
  name: 'FollowUpDialogFooter',
  props: {
    /** 底部操作栏配置 */
    config: {
      type: Object as PropType<FollowUpDialogFooterConfig>,
      required: true,
    },
  },
  render() {
    if (this.config.submitting) {
      return (
        <div class={this.config.footerClass}>
          <div class='alarm-follow-up-dialog__submitting'>
            <span
              class='alarm-follow-up-dialog__submitting-text'
              aria-live='polite'
            >
              {this.config.submittingText}
            </span>
            <Button
              class='alarm-follow-up-dialog__submit-loading'
              aria-label={this.config.submittingText}
              loading={true}
              theme='primary'
            />
          </div>
          <Button
            disabled={this.config.cancelDisabled}
            onClick={() => this.config.onSubmittingCancel?.()}
          >
            {this.config.cancelLabel}
          </Button>
        </div>
      );
    }

    return (
      <div class={this.config.footerClass}>
        {(this.config.buttons || []).map(button => (
          <Button
            key={button.key}
            class={button.className}
            disabled={button.disabled}
            loading={button.loading}
            theme={button.primary ? 'primary' : undefined}
            onClick={button.onClick}
          >
            {button.label}
          </Button>
        ))}
      </div>
    );
  },
});
