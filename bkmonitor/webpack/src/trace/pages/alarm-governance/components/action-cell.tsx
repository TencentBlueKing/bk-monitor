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
import { type PropType, defineComponent, nextTick, onBeforeUnmount, shallowRef, useTemplateRef } from 'vue';

import { cloneDeep } from 'lodash';
import { useI18n } from 'vue-i18n';
import { useTippy } from 'vue-tippy';

import { usePopupTrigger } from '../hooks/use-popup-trigger';
import { modeList } from '../utils/rules';
import ActionSummary from './action-summary';
import { ModePicker } from './rule-fields';

import type { Rule } from '../typings';

export default defineComponent({
  name: 'GovernanceActionCell',
  props: { rule: { type: Object as PropType<Rule>, required: true } },
  emits: { edit: (_row: Rule) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const dropdown = useTemplateRef<HTMLElement>('dropdown');
    // 点击外部或按 Enter 结束多选并进入配置，Esc 放弃本次选择。打开配置前只改 pending 副本。
    const trigger = usePopupTrigger(dropdown, reason => close(reason === 'outside'));
    const pending = shallowRef<Rule>();
    let tip: ReturnType<typeof useTippy>;
    function close(commit: boolean) {
      trigger.value = undefined;
      const row = pending.value;
      pending.value = undefined;
      tip?.destroy();
      tip = undefined;
      if (commit && row && modeList(row).length) emit('edit', row);
    }
    async function begin(event: MouseEvent) {
      if (modeList(props.rule).length) {
        emit('edit', cloneDeep(props.rule));
        return;
      }
      if (pending.value) {
        close(true);
        return;
      }
      trigger.value = event.currentTarget as HTMLElement;
      pending.value = cloneDeep(props.rule);
      await nextTick();
      if (!dropdown.value || !trigger.value) return;
      tip = useTippy(trigger.value, {
        content: () => dropdown.value,
        appendTo: document.body,
        interactive: true,
        placement: 'bottom-start',
        trigger: 'manual',
        theme: 'light common-monitor padding-0 ag-mode-popup',
        arrow: false,
        offset: [0, 4],
        zIndex: 3000,
        hideOnClick: false,
      });
      tip.show();
    }
    onBeforeUnmount(() => close(false));
    return { t, begin, pending, close };
  },
  render() {
    const selected = !!modeList(this.rule).length;
    return (
      <div class='ag-action-cell'>
        <button
          class={['ag-action-trigger', { configured: selected }]}
          aria-expanded={selected ? undefined : !!this.pending}
          type='button'
          onClick={this.begin}
        >
          {selected ? (
            <>
              <ActionSummary rule={this.rule} />
              <span class='ag-inline-edit'>
                <i class='icon-monitor icon-mc-edit' />
                {this.t('编辑')}
              </span>
            </>
          ) : (
            this.t('请选择')
          )}
        </button>
        {this.pending && (
          <div style='display:none'>
            <div
              ref='dropdown'
              class='ag-mode-dropdown'
              onKeydown={e => {
                if (e.key === 'Enter' && !e.isComposing) this.close(true);
              }}
            >
              <ModePicker
                rule={this.pending}
                onChange={row => {
                  this.pending = row;
                }}
              />
            </div>
          </div>
        )}
      </div>
    );
  },
});
