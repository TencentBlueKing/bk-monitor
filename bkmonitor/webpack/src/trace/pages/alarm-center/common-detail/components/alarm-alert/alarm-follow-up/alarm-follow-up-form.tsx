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

import AlarmFollowUpCreateContent from './alarm-follow-up-create-content';
import AlarmFollowUpIssueBanner from './alarm-follow-up-issue-banner';
import AlarmFollowUpLinkContent from './alarm-follow-up-link-content';

import type { AlertIssueItem, FollowMode, FollowUpValidationHandle, LinkExistingIssueItem } from './types';

export default defineComponent({
  name: 'AlarmFollowUpForm',
  props: {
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
  },
  emits: {
    'update:followMode': (mode: FollowMode) => mode === 'create' || mode === 'link',
    'update:selectedId': (val: string) => typeof val === 'string',
    selectChange: (val: LinkExistingIssueItem | null) => val === null || typeof val === 'object',
    bannerIssueClick: (issue: AlertIssueItem) => Boolean(issue),
    bannerClose: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    let linkRef: FollowUpValidationHandle | null = null;
    let createRef: FollowUpValidationHandle | null = null;

    /** 记录关联已有内容实例 */
    function setLinkRef(el: unknown) {
      linkRef = (el as FollowUpValidationHandle | null) || null;
    }

    /** 记录新建 Issue 内容实例 */
    function setCreateRef(el: unknown) {
      createRef = (el as FollowUpValidationHandle | null) || null;
    }

    /** 校验当前表单 */
    function validate() {
      if (props.followMode === 'link') {
        return linkRef?.validate() ?? false;
      }
      return createRef?.validate() ?? true;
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

    return {
      t,
      setLinkRef,
      setCreateRef,
      validate,
      handleFormModeChange,
      handleSelectedIdChange,
      handleSelectedIssueChange,
      handleBannerIssueClick,
      handleCloseBanner,
    };
  },
  render() {
    const isLink = this.followMode === 'link';
    return (
      <div class='follow-up-form'>
        {this.showBanner ? (
          <AlarmFollowUpIssueBanner
            issues={this.relatedIssues}
            onClose={this.handleCloseBanner}
            onIssueClick={this.handleBannerIssueClick}
          />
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
            <AlarmFollowUpLinkContent
              ref={this.setLinkRef}
              bizId={this.bizId}
              disabled={this.relatedLoading}
              modelValue={this.selectedId}
              relatedIssueIds={this.relatedIssueIds}
              onChange={this.handleSelectedIssueChange}
              onUpdate:modelValue={this.handleSelectedIdChange}
            />
          </div>
          <AlarmFollowUpCreateContent
            ref={this.setCreateRef}
            style={{ display: isLink ? 'none' : '' }}
          />
        </div>
      </div>
    );
  },
});
