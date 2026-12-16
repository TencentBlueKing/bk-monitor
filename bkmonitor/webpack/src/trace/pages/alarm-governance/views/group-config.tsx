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
import { type PropType, defineComponent, nextTick, useTemplateRef, watch } from 'vue';

import { Button, Input } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { BatchMenu } from '../components/batch-edit';
import RuleTable from '../components/rule-table';
import ValidationField, { focusFirstError } from '../components/validation-field';
import { useGroupEditor } from '../hooks/use-group-editor';
import { newRule } from '../transform';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { Workflow } from '../hooks/use-workflow';

export default defineComponent({
  name: 'GovernanceGroupConfig',
  props: {
    flow: { type: Object as PropType<Workflow>, required: true },
    id: Number,
  },
  setup(props) {
    const { t } = useI18n();
    const editor = useGroupEditor(props.id, props.flow);
    const basic = useTemplateRef<HTMLElement>('basic');
    const table = useTemplateRef<InstanceType<typeof RuleTable>>('table');
    async function reveal(target: ReturnType<typeof editor.submit>) {
      if (!target) return;
      await nextTick();
      if (target.basic) focusFirstError(basic.value);
      else await table.value?.focusError(target.rowKey);
    }
    // 等摘要或调试抽屉关闭后再定位后端返回的字段错误，避免焦点落在遮罩下面。
    watch(
      () => !!props.flow.entries.value.length || !!props.flow.results.value,
      open => {
        if (open || !props.flow.fieldErrors.value) return;
        void reveal(
          editor.fields.value.name || editor.fields.value.priority
            ? { basic: true }
            : { rowKey: editor.rowErrors.value.keys().next().value }
        );
      }
    );
    return { t, ...editor, submit: (debug: boolean) => reveal(editor.submit(debug)) };
  },
  render() {
    const { t, flow, group, selected } = this;
    const busy = flow.busy.value || this.loading;
    if (this.error)
      return (
        <EmptyStatus
          textMap={{ 500: this.error }}
          type='500'
          onOperation={this.load}
        />
      );
    return (
      <div class='ag-config-layout'>
        <main class='ag-card ag-config'>
          <h2>{t('基本信息')}</h2>
          <div
            ref='basic'
            class='ag-basic'
          >
            <div class='ag-field'>
              <label class='is-required'>{t('规则组名称')}</label>
              <ValidationField message={this.fields.name}>
                <Input
                  disabled={busy}
                  maxlength={128}
                  modelValue={group?.name ?? ''}
                  placeholder={t('请输入')}
                  onUpdate:modelValue={name => this.editGroup({ name: String(name) })}
                />
              </ValidationField>
            </div>
            <div class='ag-field'>
              <label class='is-required'>{t('优先级')}</label>
              <ValidationField message={this.fields.priority}>
                <Input
                  disabled={busy}
                  max={10000}
                  min={1}
                  modelValue={group?.priority}
                  placeholder='1–10000'
                  type='number'
                  onUpdate:modelValue={value => this.editGroup({ priority: value === '' ? undefined : Number(value) })}
                />
              </ValidationField>
            </div>
          </div>
          <h2>{t('规则配置')}</h2>
          <div class='ag-toolbar'>
            <div class='ag-buttons'>
              <Button
                disabled={busy}
                theme='primary'
                outline
                onClick={() => this.insert([newRule(group.id)])}
              >
                <i
                  class='ag-svg ag-add'
                  aria-hidden='true'
                />
                {t('新增规则')}
              </Button>
              <Button
                disabled={busy || !selected.length}
                onClick={this.cloneSelected}
              >
                {t('批量克隆')}
              </Button>
              <BatchMenu
                disabled={busy || !selected.length}
                onSelect={field => flow.openBatch(field, this.checked, this.update)}
              />
              {!!selected.length && <span class='ag-hint'>{t('已选 {n} 条', { n: selected.length })}</span>}
            </div>
          </div>
          <RuleTable
            ref='table'
            disabled={busy}
            emptyError={this.fields.rules}
            loading={this.loading}
            removed={this.removed}
            rowErrors={this.rowErrors}
            rows={this.rows}
            selected={selected}
            undoable={this.undoable}
            config
            onActions={row =>
              flow.openEditor(row, updated => this.update([updated]), !!this.rowErrors.get(row.key)?.actions)
            }
            onOperation={this.operate}
            onSelect={keys => {
              this.selected = keys;
            }}
            onUpdate={row => this.update([row])}
          />
          <footer class='ag-config-footer ag-buttons'>
            <Button
              disabled={!this.changed || busy}
              loading={flow.busy.value}
              theme='primary'
              onClick={() => this.submit(false)}
            >
              {t('保存')}
            </Button>
            <Button
              disabled={busy}
              theme='primary'
              outline
              onClick={() => this.submit(true)}
            >
              {t('全局调试')}
            </Button>
            <Button
              disabled={busy}
              onClick={() => flow.navigate('alarm-governance')}
            >
              {t('取消')}
            </Button>
          </footer>
        </main>
      </div>
    );
  },
});
