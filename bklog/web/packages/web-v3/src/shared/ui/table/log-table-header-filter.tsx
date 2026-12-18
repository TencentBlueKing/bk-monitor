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

import { Button as TButton, Checkbox as TCheckbox, Input as TInput, Popup as TPopup } from 'tdesign-vue-next';
import { computed, defineComponent, ref, type PropType } from 'vue';
import useLocale from '@/shared/composables/use-locale';
import { useOverlayZIndex } from '@/shared/global/overlay';
import { renderDropdownListSkeleton } from '@/shared/ui/loading/list-skeleton';

type FilterValue = string | number;

export default defineComponent({
  name: 'LogTableHeaderFilter',
  props: {
    title: String,
    list: { type: Array as PropType<{ id: FilterValue; name: string }[]>, default: () => [] },
    searchable: { type: Boolean, default: true },
    searchById: Boolean,
    multiple: { type: Boolean, default: true },
    compact: Boolean,
    loading: Boolean,
    active: { type: Boolean, default: undefined },
    modelValue: Array as PropType<FilterValue[]>,
    secondaryAction: { type: String as PropType<'reset' | 'cancel'>, default: 'reset' },
    onToggle: Function as PropType<(visible: boolean) => void>,
  },
  emits: ['confirm', 'change'],
  setup(props, { emit, expose }) {
    const { t } = useLocale();
    const visible = ref(false);
    const zIndex = useOverlayZIndex(visible, 'DROPDOWN');
    const keyword = ref('');
    const localValue = ref<FilterValue[]>([]);
    // 受控模式由业务侧归一化“全部”、互斥选项等，不能用原始点击值替代提交值。
    const selected = computed(() => props.modelValue ?? localValue.value);
    const filteredOptions = computed(() => {
      const search = keyword.value.trim().toLowerCase();
      if (!search) return props.list;
      return props.list.filter(option =>
        String(option.name ?? '').toLowerCase().includes(search)
        || (props.searchById && String(option.id).toLowerCase().includes(search)));
    });
    const setVisible = (open: boolean) => {
      if (!open) keyword.value = '';
      if (visible.value === open) return;
      visible.value = open;
      props.onToggle?.(open);
    };
    const onKeydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && visible.value) {
        event.stopPropagation();
        setVisible(false);
      }
    };
    const confirm = () => {
      const values = [...selected.value];
      // 受控表头关闭时父级恢复草稿，提交使用关闭前的快照。
      if (props.modelValue !== undefined) {
        setVisible(false);
        emit('confirm', values);
      } else {
        emit('confirm', values);
        setVisible(false);
      }
    };
    const reset = () => {
      localValue.value = [];
    };
    const onSecondary = () => {
      if (props.secondaryAction !== 'cancel') {
        reset();
        emit('confirm', []);
      }
      setVisible(false);
    };
    const toggle = (id: FilterValue, checked: boolean) => {
      const next = selected.value.filter(item => item !== id);
      if (checked) next.push(id);
      const values = props.multiple ? next : next.slice(-1);
      if (props.modelValue === undefined) localValue.value = values;
      else emit('change', values);
    };
    expose({ reset });
    return () => (
      <TPopup
        visible={visible.value}
        trigger='click'
        placement='bottom-right'
        attach='body'
        showArrow={false}
        zIndex={zIndex.value}
        overlayInnerClassName={props.compact ? 'bklog-table-filter bklog-table-filter--compact' : 'bklog-table-filter'}
        onVisibleChange={setVisible}
        v-slots={{
          content: () => (
            <div class='bklog-table-filter__panel' onKeydown={onKeydown}>
              {props.searchable && (
                <TInput
                  class='bklog-table-filter__search'
                  value={keyword.value}
                  placeholder={t('输入关键字搜索')}
                  prefixIcon={() => <i class='bk-icon icon-search' />}
                  clearable
                  onChange={value => { keyword.value = String(value ?? ''); }}
                />
              )}
              <div class='bklog-table-filter__options'>
                {filteredOptions.value.map(option => (
                  <TCheckbox
                    key={option.id}
                    checked={selected.value.includes(option.id)}
                    onChange={checked => toggle(option.id, checked)}
                  >
                    <span title={option.name}>{option.name}</span>
                  </TCheckbox>
                ))}
                {!filteredOptions.value.length && (props.loading
                  ? renderDropdownListSkeleton()
                  : <div class='bklog-table-filter__empty'>{t('暂无数据')}</div>)}
              </div>
              <div class='bklog-table-filter__footer'>
                <TButton size='small' theme='default' onClick={onSecondary}>
                  {props.secondaryAction === 'cancel' ? t('取消') : t('重置')}
                </TButton>
                <TButton size='small' theme='primary' onClick={confirm}>{t('确定')}</TButton>
              </div>
            </div>
          ),
        }}
      >
        <button
          type='button'
          class={['bklog-table-filter-trigger', { 'is-filtered': props.active ?? selected.value.length > 0 }]}
          aria-label={props.title || t('筛选')}
          aria-expanded={visible.value}
          onClick={(event: MouseEvent) => event.stopPropagation()}
          onKeydown={onKeydown}
        >
          {props.title && <span>{props.title}</span>}
          <i class='bk-icon icon-funnel filter-icon' />
        </button>
      </TPopup>
    );
  },
});
