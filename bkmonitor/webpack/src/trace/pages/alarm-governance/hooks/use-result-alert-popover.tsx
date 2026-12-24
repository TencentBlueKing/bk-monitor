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
import { computed, nextTick, onBeforeUnmount, shallowRef, Teleport } from 'vue';

import { onClickOutside } from '@vueuse/core';
import { Button } from 'bkui-vue';
import tippy, { type Instance } from 'tippy.js';
import { useI18n } from 'vue-i18n';

import ResultAlertDetail from '../components/result-alert-detail';

import type { ResultRow, UseResultAlertDetailsReturn } from '../typings';

const statusMessages = {
  loading: '加载中',
  empty: '暂无告警内容详情',
  permission: '无权查看告警内容详情',
  error: '告警内容详情加载失败',
} as const;

/**
 * 管理整个结果抽屉共用的只读告警浮层。
 * @description 以行键识别点击锚点，以告警 ID 读取共享存档。同一告警出现在多行时，各行仍有各自的触发位置。
 * @param {UseResultAlertDetailsReturn} details - 抽屉级告警补查缓存与重试方法
 * @returns 浮层的打开、关闭和渲染方法
 */
export function useResultAlertPopover({ getAlert, retry }: UseResultAlertDetailsReturn) {
  const { t } = useI18n();
  const active = shallowRef<{ alertId: string; container: HTMLElement; rowKey: string }>();
  const state = computed(() => (active.value ? getAlert(active.value.alertId) : undefined));
  let popover: Instance | undefined;
  let stopOutside: (() => void) | undefined;

  /** 关闭浮层并释放当前选中项，抽屉内的告警补查可继续完成。 */
  function close() {
    const instance = popover;
    popover = undefined;
    stopOutside?.();
    stopOutside = undefined;
    active.value = undefined;
    if (instance && !instance.state.isDestroyed) instance.destroy();
  }

  /**
   * 从单元格打开只读浮层，再次点击同一行时收起。
   * @param {MouseEvent} event - 正文点击事件，用 currentTarget 作为浮层锚点
   * @param {ResultRow} row - 点击位置对应的命中行
   */
  async function show(event: MouseEvent, row: ResultRow) {
    const anchor = event.currentTarget as HTMLElement;
    const sameRow = active.value?.rowKey === row.key;
    close();
    if (sameRow || !anchor?.isConnected) return;

    // Tippy 只挂载容器，Vue 通过 Teleport 管理其中的内容及子组件。
    const selection = {
      alertId: row.sample.id,
      container: anchor.ownerDocument.createElement('div'),
      rowKey: row.key,
    };
    active.value = selection;
    await nextTick();
    // 表格刷新或快速切行时，只挂载仍有效的点击锚点。
    if (active.value !== selection) return;
    if (!anchor.isConnected) {
      close();
      return;
    }
    const instance = tippy(anchor, {
      allowHTML: false,
      animation: false,
      appendTo: () => document.body,
      aria: { expanded: true },
      content: selection.container,
      hideOnClick: false,
      ignoreAttributes: true,
      interactive: true,
      maxWidth: 'none',
      placement: 'bottom',
      theme: 'light text-wrap padding-0',
      trigger: 'manual',
    });
    popover = instance;
    stopOutside = onClickOutside(
      instance.popper,
      () => {
        // 已关闭的实例即使还有事件在派发，也不能关闭之后打开的浮层。
        if (popover === instance) close();
      },
      { ignore: [anchor] }
    );
    instance.show();
  }

  onBeforeUnmount(close);

  /** 选中告警后才渲染详情或状态提示。 */
  function renderPopover() {
    const selected = active.value;
    if (!selected) return null;
    const result = state.value;
    return (
      <Teleport to={selected.container}>
        <div class='ag-result-alert-popover'>
          {result?.status === 'ready' ? (
            <ResultAlertDetail detail={result.detail} />
          ) : (
            <div
              class='ag-result-alert-popover-status'
              role='status'
            >
              {t(statusMessages[result?.status ?? (selected.alertId ? 'loading' : 'empty')])}
              {result?.status === 'error' && (
                <Button
                  theme='primary'
                  text
                  onClick={() => retry(selected.alertId)}
                >
                  {t('重试')}
                </Button>
              )}
            </div>
          )}
        </div>
      </Teleport>
    );
  }

  return { show, close, renderPopover };
}
