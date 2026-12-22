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
import { ENABLED_TABLE_CONDITION_MENU_CLASS_NAME } from '../../../../trace-explore/components/trace-explore-table/constants';

import type { ResolveEllipsisTippyOptions } from '@/hooks/use-table-popover';

/**
 * @description 选择条件菜单的事件委托类名。右键触发可保留单元格原有的点击动作。
 * @param searchable 当前字段是否支持加入检索条件
 * @param trigger 菜单触发方式，默认为点击
 * @returns 对应触发方式的类名，字段不可检索时返回 undefined
 */
export const getConditionMenuClass = (searchable: boolean, trigger: 'click' | 'contextmenu' = 'click') => {
  if (!searchable) return;
  return trigger === 'contextmenu' ? 'explore-click-text' : ENABLED_TABLE_CONDITION_MENU_CLASS_NAME;
};

/**
 * @description 列表内溢出提示统一下方展示；复合列次行保留独立的窄主题配置。
 * @param target 触发溢出提示的单元格内容元素
 * @returns 下方定位的提示配置，复合列次行额外覆盖主题
 */
export const resolveEllipsisTippyOptions: ResolveEllipsisTippyOptions = target => {
  if (!target.closest('.rum-composite-line.is-secondary > .rum-composite-main')) return { placement: 'bottom' };

  return { animation: false, interactive: false, placement: 'bottom', theme: 'dark max-width-40vw text-wrap' };
};
