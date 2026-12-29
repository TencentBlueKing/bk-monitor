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

import { ISSUES_STATUS_MAP } from '../../../../alarm-issues/constant';
import LinkExistingIssue, {
  type LinkExistingIssueItem,
  type LinkExistingIssueRemindReceiver,
} from '../../../../components/link-existing-issue/link-existing-issue';
import FollowUpErrorAlert from './components/follow-up-error-alert';
import { toFollowUpValidationHandle } from './validation';

import type { AlertIssueItem, FollowUpValidationHandleRef } from './types';

export default defineComponent({
  name: 'AlarmFollowUpSummary',
  props: {
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 已关联 Issue 列表 */
    relatedIssues: {
      type: Array as PropType<AlertIssueItem[]>,
      default: () => [],
    },
    /** 已关联 Issue ID 列表 */
    relatedIssueIds: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 摘要态当前展示的 Issue */
    activeSummaryIssue: {
      type: Object as PropType<AlertIssueItem | null>,
      default: null,
    },
    /** 已关联列表加载态 */
    relatedLoading: {
      type: Boolean,
      default: false,
    },
    /** 是否能定位到告警 */
    alertFound: {
      type: Boolean,
      default: true,
    },
    /** 关系信息是否不完整 */
    readPartial: {
      type: Boolean,
      default: false,
    },
    /** 摘要态内是否处于选择模式 */
    summaryLinkMode: {
      type: Boolean,
      default: false,
    },
    /** 选中的 Issue ID */
    selectedId: {
      type: String,
      default: '',
    },
    /** 预期解决时间文案 */
    expectedResolveTimeText: {
      type: String,
      default: '',
    },
    /** 是否超时 */
    summaryIsOverdue: {
      type: Boolean,
      default: false,
    },
    /** 当前告警屏蔽展示 */
    currentShieldView: {
      type: Object as PropType<{ className: string; text: string }>,
      default: () => ({ text: '', className: '' }),
    },
    /** 跟进处理人 */
    summaryAssigneeList: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 超时通知提醒人 */
    summaryRemindReceivers: {
      type: Array as PropType<LinkExistingIssueRemindReceiver[]>,
      default: () => [],
    },
    /** 提交失败状态 */
    submitError: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    summaryIssueClick: (issue: AlertIssueItem) => Boolean(issue),
    viewActiveIssueDetail: () => true,
    dismissSubmitError: () => true,
    'update:selectedId': (val: string) => typeof val === 'string',
    selectChange: (val: LinkExistingIssueItem | null) => val === null || typeof val === 'object',
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    let selectRef: FollowUpValidationHandleRef = null;

    /** 记录选择组件实例 */
    function setSelectRef(el: unknown) {
      selectRef = toFollowUpValidationHandle(el);
    }

    /** 校验当前选择 */
    function validate() {
      return selectRef?.validate() ?? false;
    }

    /** 获取 Issue 状态文案 */
    function getStatusText(item: AlertIssueItem) {
      return item.status_display || ISSUES_STATUS_MAP[item.status]?.alias || '--';
    }

    /** 点击已关联 Issue：切换当前展示并打开详情 */
    function handleSummaryIssueClick(issue: AlertIssueItem) {
      emit('summaryIssueClick', issue);
    }

    /** 点击查看当前展示 Issue 详情 */
    function handleViewActiveIssueDetail() {
      emit('viewActiveIssueDetail');
    }

    /** 选择 Issue ID 变化 */
    function handleSelectedIdChange(val: string) {
      emit('update:selectedId', val);
    }

    /** 选择 Issue 对象变化 */
    function handleSelectedIssueChange(val: LinkExistingIssueItem | null) {
      emit('selectChange', val);
    }

    /** 关闭提交失败提示 */
    function handleDismissSubmitError() {
      emit('dismissSubmitError');
    }

    /** 渲染顶部已关联 Issue 链接行 */
    const renderSummaryLinks = () => (
      <div class='follow-up-summary__links-row'>
        <span class='follow-up-summary__links-label'>{t('已关联 Issue')}</span>
        <div class='follow-up-summary__links'>
          {props.relatedIssues.map(item => (
            <span
              key={item.id}
              class='follow-up-summary__link'
              onClick={() => handleSummaryIssueClick(item)}
            >
              {`${item.name} · ${getStatusText(item)}`}
            </span>
          ))}
        </div>
      </div>
    );

    /** 渲染关联信息读取不完整提示 */
    const renderPartialNotice = (withContent = false) => (
      <div class={['follow-up-summary__partial', { 'follow-up-summary__partial--with-content': withContent }]}>
        <div>{t('部分已有 Issue 信息无法读取，可能存在其他跟进。')}</div>
        <div class='follow-up-summary__partial-title'>{t('关联信息读取不完整')}</div>
        <div class='follow-up-summary__partial-sub'>{t('有权限时可继续新建或关联。')}</div>
      </div>
    );

    return {
      t,
      renderSummaryLinks,
      renderPartialNotice,
      setSelectRef,
      validate,
      handleViewActiveIssueDetail,
      handleSelectedIdChange,
      handleSelectedIssueChange,
      handleDismissSubmitError,
    };
  },
  render() {
    if (this.relatedLoading && !this.relatedIssues.length && !this.summaryLinkMode) {
      return <div class='follow-up-summary follow-up-summary--status'>{this.t('加载中...')}</div>;
    }
    if (!this.alertFound) {
      return (
        <div class='follow-up-summary'>
          <div class='follow-up-summary__error'>{this.t('无法定位该告警')}</div>
        </div>
      );
    }
    if (this.summaryLinkMode) {
      return (
        <div class='follow-up-summary'>
          {this.readPartial ? this.renderPartialNotice(true) : undefined}
          {this.renderSummaryLinks()}
          <div class='follow-up-summary__selector'>
            <LinkExistingIssue
              ref={this.setSelectRef}
              autoOpen={!this.selectedId}
              bizId={this.bizId}
              disabled={this.relatedLoading}
              modelValue={this.selectedId}
              relatedIssueIds={this.relatedIssueIds}
              onChange={this.handleSelectedIssueChange}
              onUpdate:modelValue={this.handleSelectedIdChange}
            />
          </div>
          {this.submitError ? <FollowUpErrorAlert onClose={this.handleDismissSubmitError} /> : undefined}
        </div>
      );
    }
    if (!this.activeSummaryIssue) {
      if (this.readPartial) {
        return <div class='follow-up-summary'>{this.renderPartialNotice(false)}</div>;
      }
      return (
        <div class='follow-up-summary'>
          <div class='follow-up-summary__empty'>{this.t('无数据')}</div>
        </div>
      );
    }
    return (
      <div class='follow-up-summary'>
        {this.readPartial ? this.renderPartialNotice(true) : undefined}
        {this.renderSummaryLinks()}
        <div class='follow-up-summary__issue-title'>{this.t('{name} 的跟进信息', { name: this.activeSummaryIssue.name })}</div>
        <div class='follow-up-summary__detail'>
          <div class='follow-up-summary__row'>
            <span class='follow-up-summary__label'>{this.t('预期解决时间')}</span>
            <span class='follow-up-summary__value'>
              {this.expectedResolveTimeText}
              {this.summaryIsOverdue ? <span class='follow-up-summary__overdue'>{this.t('已超时')}</span> : undefined}
            </span>
          </div>
          <div class='follow-up-summary__row'>
            <span class='follow-up-summary__label'>{this.t('当前告警屏蔽')}</span>
            <span class={['follow-up-summary__value', this.currentShieldView.className]}>
              {this.currentShieldView.text}
            </span>
          </div>
          <div class='follow-up-summary__row'>
            <span class='follow-up-summary__label'>{this.t('负责人')}</span>
            <span class='follow-up-summary__value'>
              {this.summaryAssigneeList.length
                ? this.summaryAssigneeList.map(name => (
                    <span
                      key={name}
                      class='follow-up-summary__tag'
                    >
                      <i class='icon-monitor icon-mc-user-one follow-up-summary__tag-icon' />
                      {name}
                    </span>
                  ))
                : this.t('未指派')}
            </span>
          </div>
          <div class='follow-up-summary__row'>
            <span class='follow-up-summary__label'>{this.t('超时通知提醒人')}</span>
            <span
              class='follow-up-summary__value follow-up-summary__value--remind'
              title={this.summaryRemindReceivers.map(item => String(item.id)).join('、')}
            >
              {this.summaryRemindReceivers.length
                ? this.summaryRemindReceivers.map(item => (
                    <span
                      key={`${item.type}-${item.id}`}
                      class='follow-up-summary__tag'
                    >
                      <i
                        class={[
                          'icon-monitor',
                          item.type === 'user' ? 'icon-mc-user-one' : 'icon-mc-user-group',
                          'follow-up-summary__tag-icon',
                        ]}
                      />
                      {String(item.id)}
                    </span>
                  ))
                : this.t('未设置')}
            </span>
          </div>
        </div>
        <span
          class='follow-up-summary__view-link'
          onClick={this.handleViewActiveIssueDetail}
        >
          {this.t('查看 {name} 详情', { name: this.activeSummaryIssue.name })}
        </span>
        {this.submitError ? <FollowUpErrorAlert onClose={this.handleDismissSubmitError} /> : undefined}
      </div>
    );
  },
});
