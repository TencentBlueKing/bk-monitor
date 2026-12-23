/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2017-2025 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { defineComponent } from 'vue';

import { Button, Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import './alarm-follow-up-result-dialog.scss';

export default defineComponent({
  name: 'AlarmFollowUpResultDialog',
  props: {
    isShow: {
      type: Boolean,
      default: false,
    },
    issueId: {
      type: String,
      default: '',
    },
    issueName: {
      type: String,
      default: '',
    },
  },
  emits: {
    'update:isShow': (val: boolean) => typeof val === 'boolean',
    openIssueDetail: (issueId: string) => typeof issueId === 'string',
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 弹窗显隐变化 */
    const handleShowChange = (val: boolean) => {
      emit('update:isShow', val);
    };

    /** 完成 */
    const handleDone = () => {
      emit('update:isShow', false);
    };

    /** 点击 Issue 名称查看详情 */
    const handleIssueNameClick = () => {
      if (!props.issueId) return;
      emit('openIssueDetail', props.issueId);
    };

    return {
      t,
      handleShowChange,
      handleDone,
      handleIssueNameClick,
    };
  },
  render() {
    return (
      <Dialog
        width={480}
        class='alarm-follow-up-result-dialog'
        v-slots={{
          default: () => (
            <div class='alarm-follow-up-result-dialog__content'>
              <span>{this.t('当前告警已关联')} </span>
              <span
                class='alarm-follow-up-result-dialog__issue-name'
                onClick={this.handleIssueNameClick}
              >
                {this.issueName}
              </span>
              <span>。</span>
            </div>
          ),
          footer: () => (
            <div class='alarm-follow-up-result-dialog__footer'>
              <Button
                class='alarm-follow-up-result-dialog__done'
                theme='primary'
                onClick={this.handleDone}
              >
                {this.t('完成')}
              </Button>
            </div>
          ),
        }}
        header-position='left'
        isShow={this.isShow}
        title={this.t('关联成功')}
        onUpdate:isShow={this.handleShowChange}
      />
    );
  },
});
