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

import { Radio } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import LinkExistingIssue, { type LinkExistingIssueItem } from '../../../../components/link-existing-issue/link-existing-issue';
import CreateIssueForm from './components/create-issue-form';
import FollowUpErrorAlert from './components/follow-up-error-alert';
import { toFollowUpValidationHandle } from './validation';

import type { AlertIssueItem, FollowMode, FollowUpAlertDetail, FollowUpValidationHandleRef } from './types';

export default defineComponent({
  name: 'AlarmFollowUpForm',
  props: {
    /** 当前告警详情（用于新建 Issue 屏蔽模块展示） */
    alertDetail: {
      type: Object as PropType<FollowUpAlertDetail | null>,
      default: null,
    },
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 跟进方式 */
    followMode: {
      type: String as PropType<FollowMode>,
      default: 'create',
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
    /** 已关联列表加载态 */
    relatedLoading: {
      type: Boolean,
      default: false,
    },
    /** 是否展示顶部已关联提示条 */
    showBanner: {
      type: Boolean,
      default: false,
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
    /** 选中的 Issue ID */
    selectedId: {
      type: String,
      default: '',
    },
    /** 提交失败状态 */
    submitError: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    'update:followMode': (mode: FollowMode) => mode === 'create' || mode === 'link',
    'update:selectedId': (val: string) => typeof val === 'string',
    selectChange: (val: LinkExistingIssueItem | null) => val === null || typeof val === 'object',
    bannerIssueClick: (issue: AlertIssueItem) => Boolean(issue),
    bannerClose: () => true,
    dismissSubmitError: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    let selectRef: FollowUpValidationHandleRef = null;
    let createRef: FollowUpValidationHandleRef = null;

    /** 记录选择组件实例 */
    function setSelectRef(el: unknown) {
      selectRef = toFollowUpValidationHandle(el);
    }

    /** 记录新建 Issue 表单实例 */
    function setCreateRef(el: unknown) {
      createRef = toFollowUpValidationHandle(el);
    }

    /** 校验当前表单 */
    function validate() {
      if (props.followMode === 'link') {
        return selectRef?.validate() ?? false;
      }
      return createRef?.validate() ?? false;
    }

    /** 获取新建 Issue 表单提交数据 */
    function getFormData() {
      return createRef?.getFormData?.() ?? null;
    }

    /** 重置新建 Issue 表单 */
    function reset() {
      createRef?.reset?.();
    }

    /** 跟进方式切换 */
    function handleFormModeChange(mode: string) {
      if (mode === 'create' || mode === 'link') {
        emit('update:followMode', mode);
      }
    }

    /** 选择 Issue ID 变化 */
    function handleSelectedIdChange(val: string) {
      emit('update:selectedId', val);
    }

    /** 选择 Issue 对象变化 */
    function handleSelectedIssueChange(val: LinkExistingIssueItem | null) {
      emit('selectChange', val);
    }

    /** 顶部提示条点击 Issue 名称查看详情 */
    function handleBannerIssueClick(issue: AlertIssueItem) {
      emit('bannerIssueClick', issue);
    }

    /** 隐藏顶部已关联提示条 */
    function handleCloseBanner() {
      emit('bannerClose');
    }

    /** 关闭提交失败提示 */
    function handleDismissSubmitError() {
      emit('dismissSubmitError');
    }

    return {
      t,
      setSelectRef,
      setCreateRef,
      getFormData,
      validate,
      reset,
      handleFormModeChange,
      handleSelectedIdChange,
      handleSelectedIssueChange,
      handleBannerIssueClick,
      handleCloseBanner,
      handleDismissSubmitError,
    };
  },
  render() {
    const isLink = this.followMode === 'link';
    return (
      <div class='follow-up-form'>
        {this.showBanner ? (
          <div class='follow-up-banner'>
            <i class='icon-monitor icon-hint follow-up-banner__icon' />
            <span class='follow-up-banner__label'>{this.t('已关联 Issue')}:</span>
            <div class='follow-up-banner__names'>
              {this.relatedIssues.map(item => (
                <span
                  key={item.id}
                  class='follow-up-banner__name'
                  onClick={() => this.handleBannerIssueClick(item)}
                >
                  {item.name}
                </span>
              ))}
            </div>
            <i
              class='icon-monitor icon-mc-close follow-up-banner__close'
              onClick={this.handleCloseBanner}
            />
          </div>
        ) : undefined}
        {!this.alertFound ? <div class='follow-up-form__error'>{this.t('无法定位该告警')}</div> : undefined}
        {this.readPartial ? <div class='follow-up-form__notice'>{this.t('关联信息读取不完整')}</div> : undefined}
        <div class='follow-up-mode'>
          <div class='follow-up-mode__label'>{this.t('跟进方式')}</div>
          <div class='follow-up-mode__options'>
            <Radio
              label='create'
              modelValue={this.followMode}
              onUpdate:modelValue={this.handleFormModeChange}
            >
              {this.t('新建 Issue')}
            </Radio>
            <Radio
              label='link'
              modelValue={this.followMode}
              onUpdate:modelValue={this.handleFormModeChange}
            >
              {this.t('关联已有 Issue')}
            </Radio>
          </div>
        </div>
        <div class='follow-up-form__content'>
          <div style={{ display: isLink ? '' : 'none' }}>
            <LinkExistingIssue
              ref={this.setSelectRef}
              autoOpen={isLink && !this.selectedId}
              bizId={this.bizId}
              disabled={this.relatedLoading}
              modelValue={this.selectedId}
              relatedIssueIds={this.relatedIssueIds}
              onChange={this.handleSelectedIssueChange}
              onUpdate:modelValue={this.handleSelectedIdChange}
            />
          </div>
          <div style={{ display: isLink ? 'none' : '' }}>
            <CreateIssueForm
              ref={this.setCreateRef}
              alertDetail={this.alertDetail}
            />
          </div>
        </div>
        {this.submitError ? <FollowUpErrorAlert onClose={this.handleDismissSubmitError} /> : undefined}
      </div>
    );
  },
});
