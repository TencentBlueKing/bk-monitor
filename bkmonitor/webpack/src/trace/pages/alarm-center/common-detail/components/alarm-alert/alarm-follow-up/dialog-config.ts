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

import type {
  FollowMode,
  FollowUpDialogFooterConfig,
  FollowUpDialogMeta,
  FollowUpDialogView,
} from './types';
import type { useI18n } from 'vue-i18n';

/** 底部操作栏配置入参 */
export interface FollowUpFooterConfigContext {
  alertFound: boolean;
  followMode: FollowMode;
  relatedLoading: boolean;
  selectedId: string;
  submitError: boolean;
  submitLoading: boolean;
  t: TranslateFn;
  view: FollowUpDialogView;
  onCancel: () => void;
  onCancelCreate: () => void;
  onConfirm: () => void;
  onContinueCreate: () => void;
  onExitSummaryLink: () => void;
  onResultDone: () => void;
  onSummaryCreate: () => void;
  onSummaryLink: () => void;
}

type TranslateFn = ReturnType<typeof useI18n>['t'];

/** 根据当前视图计算弹窗外壳元信息 */
export function buildFollowUpDialogMeta(view: FollowUpDialogView, t: TranslateFn): FollowUpDialogMeta {
  switch (view.kind) {
    case 'confirm-create':
      return {
        title: t('继续新建 Issue？'),
        width: 640,
        className: 'alarm-follow-up-dialog alarm-follow-up-confirm-dialog',
      };
    case 'result':
      return {
        title: view.mode === 'create' ? t('Issue 已创建') : t('关联成功'),
        width: view.mode === 'create' ? 640 : 480,
        className:
          view.mode === 'create'
            ? 'alarm-follow-up-result-dialog alarm-follow-up-result-dialog--create'
            : 'alarm-follow-up-result-dialog',
      };
    case 'summary':
      return {
        title: t('告警跟进'),
        width: 640,
        className: 'alarm-follow-up-dialog',
      };
    case 'form':
      return {
        title: t('告警跟进'),
        width: 804,
        className: 'alarm-follow-up-dialog',
      };
  }
}

/** 根据当前视图与状态计算底部操作栏配置 */
export function buildFollowUpFooterConfig(context: FollowUpFooterConfigContext): FollowUpDialogFooterConfig {
  const { view, t } = context;
  const footerClass = 'alarm-follow-up-dialog__footer';

  if (view.kind === 'confirm-create') {
    return {
      footerClass,
      buttons: [
        {
          key: 'continue',
          label: t('继续新建'),
          primary: true,
          onClick: context.onContinueCreate,
        },
        {
          key: 'cancel',
          label: t('取消'),
          onClick: context.onCancelCreate,
        },
      ],
    };
  }

  if (view.kind === 'result') {
    return {
      footerClass: 'alarm-follow-up-result-dialog__footer',
      buttons: [
        {
          key: 'done',
          label: t('完成'),
          className: 'alarm-follow-up-result-dialog__done',
          primary: true,
          onClick: context.onResultDone,
        },
      ],
    };
  }

  if (context.submitLoading) {
    return {
      footerClass,
      submitting: true,
      submittingText: t('正在提交，请稍候'),
      cancelLabel: t('取消'),
      cancelDisabled: true,
      onSubmittingCancel:
        view.kind === 'summary' && view.linkMode ? context.onExitSummaryLink : context.onCancel,
    };
  }

  if (view.kind === 'summary') {
    if (view.linkMode) {
      const disabled =
        !context.alertFound ||
        context.submitLoading ||
        context.relatedLoading ||
        !context.selectedId;
      return {
        footerClass,
        buttons: [
          {
            key: 'confirm',
            label: context.submitError ? t('重试') : t('确认关联'),
            primary: true,
            disabled,
            loading: context.submitLoading || context.relatedLoading,
            onClick: context.onConfirm,
          },
          {
            key: 'cancel',
            label: t('取消'),
            disabled: context.submitLoading,
            onClick: context.onExitSummaryLink,
          },
        ],
      };
    }
    const disabled = !context.alertFound || context.relatedLoading;
    return {
      footerClass,
      buttons: [
        {
          key: 'create',
          label: t('新建 Issue'),
          primary: true,
          disabled,
          onClick: context.onSummaryCreate,
        },
        {
          key: 'link',
          label: t('关联已有'),
          disabled,
          onClick: context.onSummaryLink,
        },
      ],
    };
  }

  const isLink = context.followMode === 'link';
  const primaryDisabled =
    !context.alertFound ||
    context.submitLoading ||
    context.relatedLoading ||
    (isLink && !context.selectedId);
  return {
    footerClass,
    buttons: [
      {
        key: 'confirm',
        label: context.submitError ? t('重试') : isLink ? t('确认关联') : t('确定'),
        primary: true,
        disabled: primaryDisabled,
        loading: context.submitLoading || context.relatedLoading,
        onClick: context.onConfirm,
      },
      {
        key: 'cancel',
        label: t('取消'),
        disabled: context.submitLoading,
        onClick: context.onCancel,
      },
    ],
  };
}
