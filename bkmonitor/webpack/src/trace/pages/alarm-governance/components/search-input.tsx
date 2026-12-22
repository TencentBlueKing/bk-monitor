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
import { type ComponentPublicInstance, defineComponent, useTemplateRef } from 'vue';

import { Input } from 'bkui-vue';

import { useInputIconTips } from '../hooks/use-input-icon-tips';

import './search-input.scss';

export default defineComponent({
  name: 'GovernanceSearchInput',
  props: {
    /** 当前输入值 */
    value: String,
    /** 占位文案 */
    placeholder: String,
  },
  emits: {
    /** 携带字符串化后的输入值，空值转为空串 */
    change: (_value: string) => true,
  },
  setup() {
    useInputIconTips(useTemplateRef<ComponentPublicInstance>('input'));
    return {};
  },
  render() {
    return (
      <Input
        ref='input'
        class='ag-search'
        v-slots={{
          suffix: () => (
            <i
              class='icon-monitor icon-mc-search ag-search-icon'
              aria-hidden='true'
            />
          ),
        }}
        modelValue={this.value}
        placeholder={this.placeholder}
        clearable
        onUpdate:modelValue={value => this.$emit('change', String(value ?? ''))}
      />
    );
  },
});
