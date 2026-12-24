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
import { type PropType, defineComponent } from 'vue';

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import type { FollowMode, FooterVariant } from './types';

export default defineComponent({
  name: 'AlarmFollowUpFooter',
  props: {
    /** 操作栏形态 */
    variant: {
      type: String as PropType<FooterVariant>,
      default: 'form',
    },
    /** 是否能定位到告警 */
    alertFound: {
      type: Boolean,
      default: true,
    },
    /** 已关联列表加载态 */
    relatedLoading: {
      type: Boolean,
      default: false,
    },
    /** 提交中 */
    submitLoading: {
      type: Boolean,
      default: false,
    },
    /** 选中的 Issue ID */
    selectedId: {
      type: String,
      default: '',
    },
    /** 跟进方式 */
    followMode: {
      type: String as PropType<FollowMode>,
      default: 'create',
    },
  },
  emits: {
    confirm: () => true,
    cancel: () => true,
    enterLinkMode: () => true,
    exitLinkMode: () => true,
  },
  setup(_props, { emit }) {
    const { t } = useI18n();

    function handleConfirm() {
      emit('confirm');
    }

    function handleCancel() {
      emit('cancel');
    }

    function handleEnterLinkMode() {
      emit('enterLinkMode');
    }

    function handleExitLinkMode() {
      emit('exitLinkMode');
    }

    return {
      t,
      handleConfirm,
      handleCancel,
      handleEnterLinkMode,
      handleExitLinkMode,
    };
  },
  render() {
    if (this.variant === 'summary') {
      const disabled = !this.alertFound || this.relatedLoading;
      return (
        <div class='alarm-follow-up-dialog__footer'>
          <Button
            class='is-no-interaction'
            disabled={disabled}
            theme='primary'
          >
            {this.t('新建 Issue')}
          </Button>
          <Button
            disabled={disabled}
            onClick={this.handleEnterLinkMode}
          >
            {this.t('关联已有')}
          </Button>
        </div>
      );
    }

    if (this.variant === 'summary-link') {
      const disabled = !this.alertFound || this.submitLoading || this.relatedLoading || !this.selectedId;
      return (
        <div class='alarm-follow-up-dialog__footer'>
          <Button
            disabled={disabled}
            loading={this.submitLoading || this.relatedLoading}
            theme='primary'
            onClick={this.handleConfirm}
          >
            {this.t('确认关联')}
          </Button>
          <Button
            disabled={this.submitLoading}
            onClick={this.handleExitLinkMode}
          >
            {this.t('取消')}
          </Button>
        </div>
      );
    }

    const isLink = this.followMode === 'link';
    const primaryDisabled =
      !this.alertFound || this.submitLoading || this.relatedLoading || (isLink && !this.selectedId);
    return (
      <div class='alarm-follow-up-dialog__footer'>
        <Button
          disabled={primaryDisabled}
          loading={this.submitLoading || this.relatedLoading}
          theme='primary'
          onClick={this.handleConfirm}
        >
          {isLink ? this.t('确认关联') : this.t('新建 Issue')}
        </Button>
        <Button
          disabled={this.submitLoading}
          onClick={this.handleCancel}
        >
          {this.t('取消')}
        </Button>
      </div>
    );
  },
});
