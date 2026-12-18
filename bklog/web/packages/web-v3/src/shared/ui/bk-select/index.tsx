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

import { OptionGroup as TOptionGroup, Select as TSelect, type SelectProps } from 'tdesign-vue-next';
import {
  computed,
  defineComponent,
  h,
  isVNode,
  onBeforeUpdate,
  shallowRef,
  type CSSProperties,
  type DefineComponent,
  type PropType,
  type VNode,
} from 'vue';

import { useTagCollapse, type MeasuredTag } from '@/shared/ui/tag-collapse';

import './index.scss';

// 选项索引仅依赖数据源，选中值变化时只需按值查找。
function indexOptions(options: SelectProps['options'], keys: SelectProps['keys'], nodes: VNode[]) {
  const index = new Map<unknown, MeasuredTag>();
  function add(value: unknown, label: unknown, disabled: unknown) {
    index.set(value, { label: String(label ?? value), closable: !disabled });
  }
  function visit(children: unknown[]) {
    for (const node of children) {
      if (!isVNode(node)) continue;
      if (Array.isArray(node.children)) {
        visit(node.children);
      } else if (node.type === TOptionGroup && typeof node.children === 'object') {
        const group = node.children?.default;
        if (typeof group === 'function') visit(group());
      }
      const option = node.props;
      if (option && 'value' in option && !option.checkAll) add(option.value, option.label, option.disabled);
    }
  }
  const { value = 'value', label = 'label', disabled = 'disabled' } = keys ?? {};
  for (const option of options ?? []) {
    for (const item of 'children' in option && Array.isArray(option.children) ? option.children : [option]) {
      const fields = item as Record<string, unknown>;
      add(fields[value], fields[label], fields[disabled]);
    }
  }
  visit(nodes);
  return index;
}

interface BkSelectProps extends Omit<SelectProps, 'onChange'> {
  collapseTags?: boolean;
  onChange?(...args: Parameters<NonNullable<SelectProps['onChange']>>): void;
}

export default defineComponent({
  name: 'BkSelect',
  inheritAttrs: false,
  props: {
    collapseTags: Boolean,
    multiple: Boolean,
    options: Array as PropType<SelectProps['options']>,
    keys: Object as PropType<SelectProps['keys']>,
  },
  setup(props, { attrs, slots }) {
    const { visibleCount, renderMeasure, renderBadge } = useTagCollapse();
    const select = attrs as SelectProps;
    // 共享插槽求值结果，避免宽度变化时重新生成整份下拉选项。
    const optionSlot = shallowRef(slots.default);
    onBeforeUpdate(() => {
      optionSlot.value = slots.default;
    });
    const nodes = computed(() => optionSlot.value?.() ?? []);
    const options = computed(() => indexOptions(props.options, props.keys, nodes.value));
    // TSelect 自己维护非受控值，这里只同步测量所需的选中项。
    const uncontrolled = shallowRef(select.defaultValue ?? attrs['default-value']);
    const onChange: SelectProps['onChange'] = (value, context) => {
      uncontrolled.value = value;
      select.onChange?.(value, context);
    };

    return () => {
      const nativeProps = { multiple: props.multiple, options: props.options, keys: props.keys };
      if (!props.multiple || !props.collapseTags) return h(TSelect, { ...attrs, ...nativeProps }, slots);

      const { class: className, style, ...selectProps } = attrs;
      const controlled = 'modelValue' in attrs || 'model-value' in attrs || 'value' in attrs;
      const values = controlled ? select.modelValue ?? attrs['model-value'] ?? select.value : uncontrolled.value;
      const canClose = !select.disabled && !select.readonly && select.tagProps?.closable !== false;
      const tags: MeasuredTag[] = [];
      for (const item of Array.isArray(values) ? values : []) {
        const record = typeof item === 'object' && item !== null ? (item as Record<string, unknown>) : undefined;
        const id = record ? record[props.keys?.value ?? 'value'] : item;
        const option = options.value.get(id);
        if (values.length > 1) {
          tags.push({
            label: option?.label ?? String(record?.[props.keys?.label ?? 'label'] ?? id),
            closable: canClose && option?.closable !== false,
          });
        }
      }
      const collapsedItems: SelectProps['collapsedItems'] = (_h, { count }) =>
        renderBadge(
          count,
          tags
            .slice(-count)
            .map(tag => tag.label)
            .join(', '),
          select.size,
        );

      return (
        <div class={['bklog-select--collapsible', className]} style={style as CSSProperties}>
          {h(
            TSelect,
            {
              ...selectProps,
              ...nativeProps,
              onChange: controlled ? select.onChange : onChange,
              minCollapsedNum: tags.length ? visibleCount.value : 0,
              collapsedItems: select.collapsedItems ?? collapsedItems,
            },
            slots.default ? { ...slots, default: () => nodes.value } : slots,
          )}
          {renderMeasure(tags)}
        </div>
      );
    };
  },
}) as DefineComponent<BkSelectProps>;
