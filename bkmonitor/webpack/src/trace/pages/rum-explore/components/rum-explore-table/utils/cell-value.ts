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
import { formatFieldValue } from '../../../utils/array-field-formatter';

import type { ValueContext } from '../../../typings';

/**
 * @description 判断字段是否有可展示的原始值。数组递归检查成员，保留布尔 false 和数值 0。
 * @param value 字段原始值
 * @returns 数组至少含一个可展示成员时返回 true。null、undefined 和空字符串返回 false，其余非数组值返回 true
 * @throws {RangeError} 数组递归深度超过调用栈上限时抛出，例如遇到循环引用
 */
export const hasFieldValue = (value: unknown): boolean => {
  if (Array.isArray(value)) return value.some(hasFieldValue);
  return value !== null && value !== undefined && value !== '';
};

/**
 * @description 按字段元数据和当前行的 Vital 指标格式化单元格文本。
 * @param context 字段渲染上下文，包含元数据、展示位置、当前行和原始值
 * @param fallbackText 字段规则提供的回退文案，按整体格式化时传给通用格式化器
 * @returns 格式化文本。复合列正文中的数组过滤空项后逐项格式化，以逗号和空格拼接
 * @throws {TypeError} 通用格式化器无法转换或序列化原值时传播，例如序列化包含循环引用的对象
 * @throws {RangeError} 逐项检查数组时，递归深度超过调用栈上限
 */
export const formatCellText = ({ field, placement, row, value }: ValueContext, fallbackText?: string) => {
  const vitalMetric = row['attributes.vital.metric'];
  if (placement === 'item' && Array.isArray(value)) {
    return value
      .filter(hasFieldValue)
      .map(item => formatFieldValue(item, field, vitalMetric))
      .join(', ');
  }
  return formatFieldValue(value, field, vitalMetric, fallbackText);
};
