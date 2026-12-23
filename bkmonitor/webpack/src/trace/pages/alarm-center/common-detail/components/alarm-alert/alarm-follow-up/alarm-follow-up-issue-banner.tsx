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

import { useI18n } from 'vue-i18n';

import type { AlertIssueItem } from './types';

export default defineComponent({
  name: 'AlarmFollowUpIssueBanner',
  props: {
    /** 已关联 Issue 列表 */
    issues: {
      type: Array as PropType<AlertIssueItem[]>,
      default: () => [],
    },
  },
  emits: {
    issueClick: (issue: AlertIssueItem) => Boolean(issue),
    close: () => true,
  },
  setup(_props, { emit }) {
    const { t } = useI18n();

    /** 点击 Issue 名称查看详情 */
    function handleIssueClick(issue: AlertIssueItem) {
      emit('issueClick', issue);
    }

    /** 隐藏提示条 */
    function handleClose() {
      emit('close');
    }

    return {
      t,
      handleIssueClick,
      handleClose,
    };
  },
  render() {
    return (
      <div class='follow-up-banner'>
        <i class='icon-monitor icon-tips follow-up-banner__icon' />
        <span class='follow-up-banner__label'>{this.t('已关联 Issue')}：</span>
        <div class='follow-up-banner__names'>
          {this.issues.map(item => (
            <span
              key={String(item.id)}
              class='follow-up-banner__name'
              onClick={() => this.handleIssueClick(item)}
            >
              {item.name}
            </span>
          ))}
        </div>
        <i
          class='icon-monitor icon-mc-close follow-up-banner__close'
          onClick={this.handleClose}
        />
      </div>
    );
  },
});
