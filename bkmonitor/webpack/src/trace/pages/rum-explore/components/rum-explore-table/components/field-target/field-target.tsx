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
import { defineComponent } from 'vue';

import './field-target.scss';

/** 为字段正文和徽标提供条件菜单的定位节点，样式类与鼠标事件由调用方传入。 */
export default defineComponent({
  name: 'RumFieldTarget',
  props: {
    /** 字段值在原始记录中的字段名，条件菜单用它读取原值。 */
    fieldName: { type: String, required: true },
    /** 徽标在原始数组中的下标，省略时按字段整体取值。 */
    index: Number,
    /** 当前记录的表格行标识，条件菜单用它定位原始记录。 */
    rowId: { type: String, required: true },
  },
  render() {
    return (
      <span
        class='rum-field-target'
        data-col-id={this.fieldName}
        data-index={this.index}
        data-row-id={this.rowId}
      >
        {this.$slots.default?.()}
      </span>
    );
  },
});
