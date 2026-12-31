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
import { nextTick, onBeforeUnmount, onMounted } from 'vue';

import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import { getTimezone } from '../../utils/time';

const NOW_BUTTON_CLASS = 'issue-picker-now-btn';

/** 将指定日期选择器时间面板的时/分/秒切换为当前时间 */
export async function applyCurrentTimeToPicker(popperOrClass: Element | string) {
  const popper = typeof popperOrClass === 'string' ? document.querySelector(`.${popperOrClass}`) : popperOrClass;
  if (!popper) return;
  const now = dayjs().tz(getTimezone());
  const values = [now.format('HH'), now.format('mm'), now.format('ss')];
  for (let index = 0; index < values.length; index += 1) {
    const lists = Array.from(popper.querySelectorAll('.bk-time-picker-cells-list'));
    const list = lists[index];
    if (!list) continue;
    const cells = Array.from(list.querySelectorAll('.bk-time-picker-cells-cell'));
    const target = cells.find(cell => (cell.textContent || '').trim() === values[index]) as HTMLElement | undefined;
    target?.click();
    // 等待时间面板内部 state.date 与选中态同步，避免后一次点击覆盖前一次选择
    await nextTick();
    await nextTick();
  }
}

/**
 * 为 bkui DatePicker 时间面板注入「此刻」按钮
 * bkui-vue 时间面板未提供该能力，这里通过监听时间面板头部挂载注入按钮，
 * 点击后通过时间面板单元格选择当前时/分/秒，复用 DatePicker 自身的取值与回调链路。
 */
export function usePickerNowButton(popperClass: string) {
  const { t } = useI18n();
  let observer: MutationObserver | null = null;

  /** 确保时间面板头部存在此刻按钮 */
  function ensureNowButton() {
    const headers = document.querySelectorAll(`.${popperClass} .bk-time-picker-header`);
    headers.forEach(header => {
      if (header.querySelector(`.${NOW_BUTTON_CLASS}`)) return;
      const button = document.createElement('button');
      button.type = 'button';
      button.className = NOW_BUTTON_CLASS;
      button.textContent = t('此刻');
      button.addEventListener('click', event => {
        event.preventDefault();
        event.stopPropagation();
        const popper = header.closest(`.${popperClass}`);
        if (popper) {
          void applyCurrentTimeToPicker(popper);
        }
      });
      header.appendChild(button);
    });
  }

  onMounted(() => {
    observer = new MutationObserver(ensureNowButton);
    observer.observe(document.body, { childList: true, subtree: true });
    ensureNowButton();
  });

  onBeforeUnmount(() => {
    observer?.disconnect();
    observer = null;
  });
}
