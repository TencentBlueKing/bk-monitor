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

import { defineComponent, h, type PropType } from 'vue';
import LogTableHeaderFilter from './log-table-header-filter';

/** 聚类、采集标签由父级维护草稿，关闭时通过 toggle 恢复已提交值。 */
export default defineComponent({
  name: 'ControlledHeaderFilter',
  props: {
    title: { type: String, required: true },
    searchable: { type: Boolean, default: true },
    compact: Boolean,
    toggle: Function as PropType<(open: boolean) => void>,
    select: { type: Array as PropType<(string | number)[]>, default: () => [] },
    selectList: { type: Array as PropType<{ id: string | number; name: string }[]>, default: () => [] },
    loading: Boolean,
    isActive: Boolean,
  },
  emits: ['selected', 'submit'],
  setup(props, { emit }) {
    return () => h(LogTableHeaderFilter, {
      title: props.title,
      searchable: props.searchable,
      searchById: true,
      compact: props.compact,
      list: props.selectList,
      modelValue: props.select,
      loading: props.loading,
      active: props.isActive,
      secondaryAction: 'cancel',
      onToggle: props.toggle,
      onChange: values => emit('selected', values),
      onConfirm: values => emit('submit', values),
    });
  },
});
