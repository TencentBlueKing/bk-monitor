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
import { type PropType, defineComponent } from 'vue';

import LinkExistingIssue from '../../../../components/link-existing-issue/link-existing-issue';

import type { LinkExistingIssueItem } from './types';

export default defineComponent({
  name: 'AlarmFollowUpIssueSelect',
  props: {
    /** 业务 ID */
    bizId: {
      type: [Number, String],
      default: '',
    },
    /** 选中的 Issue ID */
    modelValue: {
      type: String,
      default: '',
    },
    /** 已关联 Issue ID 列表 */
    relatedIssueIds: {
      type: Array as PropType<string[]>,
      default: () => [],
    },
    /** 是否禁用选择 */
    disabled: {
      type: Boolean,
      default: false,
    },
  },
  emits: {
    'update:modelValue': (val: string) => typeof val === 'string',
    change: (val: LinkExistingIssueItem | null) => val === null || typeof val === 'object',
  },
  setup(props, { emit }) {
    let selectRef: null | { validate: () => boolean } = null;

    /** 记录底层选择组件实例 */
    function setSelectRef(el: unknown) {
      selectRef = (el as null | { validate: () => boolean }) || null;
    }

    /** 校验当前选择 */
    function validate() {
      return selectRef?.validate() ?? false;
    }

    /** 选中 Issue ID 变化 */
    function handleSelectedIdChange(val: string) {
      emit('update:modelValue', val);
    }

    /** 选中 Issue 对象变化 */
    function handleSelectedIssueChange(val: LinkExistingIssueItem | null) {
      emit('change', val);
    }

    return {
      setSelectRef,
      validate,
      handleSelectedIdChange,
      handleSelectedIssueChange,
    };
  },
  render() {
    return (
      <LinkExistingIssue
        ref={this.setSelectRef}
        bizId={this.bizId}
        disabled={this.disabled}
        modelValue={this.modelValue}
        relatedIssueIds={this.relatedIssueIds}
        onChange={this.handleSelectedIssueChange}
        onUpdate:modelValue={this.handleSelectedIdChange}
      />
    );
  },
});
