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

let createViewPreloadPromise: Promise<unknown> | null = null;
let logIpSelectorPreloadPromise: Promise<unknown> | null = null;
const stepPreloadCache = new Map<string, Promise<unknown>>();

export const loadStepConfiguration = () => import('./step2-configuration');
export const loadStepBkDataCollection = () => import('./step2-bk-data-collection');
export const loadStepCustomReport = () => import('./step2-custom-report');
export const loadStepClean = () => import('./step3-clean');
export const loadStepStorage = () => import('./step4-storage');
export const loadMaskingOperation = () => import('../masking-operation/index');
export const loadCollectIssuedSlider = () => import('../business-comp/step3/collect-issued-slider');
/** IP 选择器大 chunk：仅在打开目标弹窗 / 悬停「选择目标」时加载 */
export const loadLogIpSelector = () => import('@/features/collection/ip-selector/log-ip-selector');
/** Step3 重型编辑器 / 抽屉：按交互加载 */
export const loadGrokInput = () => import('@/features/grok/current/components/grok-input');
export const loadReportLogSlider = () => import('../business-comp/step3/report-log-slider');
export const loadCleanTemplateDialog = () => import('../business-comp/step3/clean-template-dialog');
export const loadCleanResultPreviewDialog = () => import('../business-comp/step3/clean-result-preview-dialog');

/**
 * 预热新建采集项向导壳与 Step 1（仅含轻量级分类卡片，避免点击时首次加载白屏）
 * 不预热 Step2 / IP 选择器，避免列表页 hover 误拉 ~3MB chunk。
 */
export function preloadCollectionCreateView(): Promise<unknown> {
  if (!createViewPreloadPromise) {
    createViewPreloadPromise = import('./index').catch(() => {
      createViewPreloadPromise = null;
    });
  }
  return createViewPreloadPromise;
}

/**
 * 预热 IP 选择器（目标选择弹窗打开前）
 */
export function preloadLogIpSelector(): Promise<unknown> {
  if (!logIpSelectorPreloadPromise) {
    logIpSelectorPreloadPromise = loadLogIpSelector().catch(() => {
      logIpSelectorPreloadPromise = null;
    });
  }
  return logIpSelectorPreloadPromise;
}

/**
 * 根据当前选中的采集分类，按需预热对应的 Step 2 chunk
 */
export function preloadCreateStepByType(typeKey: string): Promise<unknown> {
  const stepKey = ['bkdata', 'es'].includes(typeKey)
    ? 'bkdata'
    : typeKey === 'custom_report'
      ? 'custom-report'
      : 'configuration';

  const cached = stepPreloadCache.get(stepKey);
  if (cached) {
    return cached;
  }

  const loader =
    stepKey === 'bkdata'
      ? loadStepBkDataCollection
      : stepKey === 'custom-report'
        ? loadStepCustomReport
        : loadStepConfiguration;

  const task = loader().catch(() => {
    stepPreloadCache.delete(stepKey);
  });
  stepPreloadCache.set(stepKey, task);
  return task;
}
