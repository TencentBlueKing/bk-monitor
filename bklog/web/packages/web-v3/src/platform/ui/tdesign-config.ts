/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { h } from 'vue';
import type { GlobalConfigProvider } from 'tdesign-vue-next';

export const tableFilterIcon = () => h('button', {
  type: 'button',
  class: 'bklog-table-filter-trigger',
}, h('i', { class: 'bk-icon icon-funnel filter-icon' }));

/** One owner for component defaults. Keep 1.20.x behavior; locale and explicit
 * component props can override it. Geometry belongs to style profiles, not here. */
export function createApplicationControlConfig(locale: GlobalConfigProvider): GlobalConfigProvider {
  return {
    ...locale,
    // TDesign ripple paints a gray overlay on every click. MagicBox buttons do not.
    animation: { include: ['expand', 'fade'], exclude: ['ripple'] },
    form: { ...locale.form, requiredMark: true, requiredMarkPosition: 'right' },
    drawer: { closeOnEscKeydown: true, closeOnOverlayClick: true, ...locale.drawer },
    table: { size: 'medium', hideSortTips: false, ...locale.table, filterIcon: tableFilterIcon },
    // API / 全局提示默认提供右侧关闭操作，调用方可显式 closeBtn: false 覆盖。
    message: { closeBtn: true, ...locale.message },
  };
}
