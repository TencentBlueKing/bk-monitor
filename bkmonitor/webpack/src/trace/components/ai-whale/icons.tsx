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
import type { FunctionalComponent } from 'vue';

/* 小鲸窗口与悬浮球图标，取自设计稿，颜色跟随 currentColor */

/** 更多 */
export const MoreIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      clip-rule='evenodd'
      d='M7.00751 4.37493C7.49068 4.37091 7.87899 3.97577 7.87497 3.49244C7.87077 3.0091 7.4758 2.62097 6.99246 2.62499C6.51209 2.62902 6.125 3.01978 6.125 3.49996V3.50749C6.1292 3.99064 6.52434 4.37896 7.00751 4.37493ZM6.99246 5.90624C6.51209 5.91027 6.125 6.30103 6.125 6.78121V6.78874C6.1292 7.27189 6.52434 7.6602 7.00751 7.65618C7.49068 7.65216 7.87899 7.25702 7.87497 6.77369C7.87077 6.29035 7.4758 5.90222 6.99246 5.90624ZM6.99246 9.18749C6.51209 9.19152 6.125 9.58228 6.125 10.0625V10.07C6.1292 10.5531 6.52434 10.9415 7.00751 10.9374C7.49068 10.9334 7.87899 10.5383 7.87497 10.0549C7.87077 9.5716 7.4758 9.18347 6.99246 9.18749Z'
      fill='currentColor'
      fill-rule='evenodd'
    />
  </svg>
);

/** 新会话 */
export const NewChatIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      clip-rule='evenodd'
      d='M7 0.875C10.3827 0.875 13.125 3.61726 13.125 7C13.125 10.3827 10.3827 13.125 7 13.125C6.19562 13.125 5.42746 12.9699 4.72377 12.6881L1.3125 12.6875L1.31244 9.27754C1.03025 8.57349 0.875 7.80488 0.875 7C0.875 3.61726 3.61726 0.875 7 0.875ZM7 1.75C4.10051 1.75 1.75 4.10051 1.75 7C1.75 7.67824 1.87822 8.33723 2.12463 8.95201L2.18743 9.1087L2.18706 11.8125L4.72392 11.8131L4.89256 11.8131L5.04911 11.8758C5.66357 12.1219 6.32218 12.25 7 12.25C9.8995 12.25 12.25 9.8995 12.25 7C12.25 4.10051 9.8995 1.75 7 1.75ZM7 3.9375C7.24162 3.9375 7.4375 4.13338 7.4375 4.375V6.5625H9.625C9.86662 6.5625 10.0625 6.75838 10.0625 7C10.0625 7.22437 9.89361 7.40928 9.67602 7.43456L9.625 7.4375H7.4375V9.625C7.4375 9.84937 7.26861 10.0343 7.05102 10.0596L7 10.0625C6.75838 10.0625 6.5625 9.86662 6.5625 9.625V7.4375H4.375C4.13338 7.4375 3.9375 7.24162 3.9375 7C3.9375 6.75838 4.13338 6.5625 4.375 6.5625H6.5625V4.375C6.5625 4.13338 6.75838 3.9375 7 3.9375Z'
      fill='currentColor'
      fill-rule='evenodd'
    />
  </svg>
);

/** 历史会话 */
export const HistoryIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      clip-rule='evenodd'
      d='M7.53756 1.3125C10.6185 1.3125 13.125 3.86391 13.125 7C13.125 10.1361 10.6185 12.6875 7.53756 12.6875V11.7775C10.1254 11.7775 12.231 9.63445 12.231 7C12.231 4.36555 10.1254 2.2225 7.53756 2.2225C5.02523 2.2225 2.9733 4.24406 2.85552 6.7725H4.46045L2.44898 9.13668L0.4375 6.7725H1.95572C2.07372 3.74152 4.53153 1.3125 7.53756 1.3125ZM7.92647 3.9375V6.5625H10.9375V7.4375H7V3.9375H7.92647Z'
      fill='currentColor'
      fill-rule='evenodd'
    />
  </svg>
);

/** 模式切换 */
export const ModeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M2.45 2.8H11.55C11.9366 2.8 12.25 3.1134 12.25 3.5V10.5C12.25 10.8866 11.9366 11.2 11.55 11.2H2.45C2.0634 11.2 1.75 10.8866 1.75 10.5V3.5C1.75 3.1134 2.0634 2.8 2.45 2.8Z'
      stroke='currentColor'
      stroke-width='1.05'
    />
    <path
      d='M11.2 3.85H7.7V10.15H11.2V3.85Z'
      fill='currentColor'
    />
  </svg>
);

/** 关闭 */
export const CloseIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M11.375 3.54375L10.4562 2.625L7 6.08125L3.54375 2.625L2.625 3.54375L6.08125 7L2.625 10.4562L3.54375 11.375L7 7.91875L10.4562 11.375L11.375 10.4562L7.91875 7L11.375 3.54375Z'
      fill='currentColor'
    />
  </svg>
);

/** 侧栏展开与收起 */
export const AsideIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M12.3393 2.19275C12.5546 2.21483 12.7541 2.31597 12.8993 2.47662C13.0444 2.63726 13.1248 2.84601 13.125 3.0625V10.9375C13.125 11.1541 13.0447 11.3631 12.8996 11.5239C12.7544 11.6848 12.5548 11.786 12.3393 11.8081L12.25 11.8125H1.75C1.53351 11.8123 1.32476 11.7319 1.16412 11.5868C1.00347 11.4416 0.902332 11.2421 0.88025 11.0268L0.875 10.9375V3.0625C0.875 2.83044 0.967187 2.60788 1.13128 2.44378C1.29538 2.27969 1.51794 2.1875 1.75 2.1875H12.25L12.3393 2.19275ZM1.75 10.9375H9.1875V3.0625H1.75V10.9375ZM10.0625 10.9375H12.25V3.0625H10.0625V10.9375Z'
      fill='currentColor'
    />
  </svg>
);

/** 侧边栏模式 */
export const SidebarModeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 18 18'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M11.7 3.6V14.4M2.7 3.6H15.3V14.4H2.7V3.6Z'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.35'
    />
  </svg>
);

/** 悬浮模式 */
export const FloatModeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 18 18'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M2.7 4.5H15.3V13.5H2.7V4.5ZM10.8 9.9H14.4V12.6H10.8V9.9Z'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.35'
    />
  </svg>
);

/** 全屏模式 */
export const FullScreenModeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 18 18'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M2.7 3.6H15.3V14.4H2.7V3.6ZM4.5 5.4H13.5V12.6H4.5V5.4Z'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.35'
    />
  </svg>
);

/** 悬浮窗缩放角标 */
export const ResizeHintIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M5 12L12 5M9 12L12 9'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-width='1.2'
    />
  </svg>
);

/** 悬浮球最小化 */
export const MinimizeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 12 12'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M2.5 6H9.5'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-width='1.2'
    />
  </svg>
);

/** 悬浮球恢复默认大小 */
export const RestoreIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 12 12'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M7.5 2.5L4 6L7.5 9.5'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.2'
    />
  </svg>
);

/** 缩小高度：上下箭头向中线收拢 */
export const CompressIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M7 1.5V5.2M5.2 3.6L7 5.4L8.8 3.6M7 12.5V8.8M5.2 10.4L7 8.6L8.8 10.4M2.5 7H11.5'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.1'
    />
  </svg>
);

/** 恢复默认尺寸：上下箭头从中线展开 */
export const RestoreSizeIcon: FunctionalComponent = () => (
  <svg
    aria-hidden='true'
    fill='none'
    viewBox='0 0 14 14'
    xmlns='http://www.w3.org/2000/svg'
  >
    <path
      d='M7 5.4V1.6M5.2 3.2L7 1.4L8.8 3.2M7 8.6V12.4M5.2 10.8L7 12.6L8.8 10.8M2.5 7H11.5'
      stroke='currentColor'
      stroke-linecap='round'
      stroke-linejoin='round'
      stroke-width='1.1'
    />
  </svg>
);
