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

import { Button, Input, PopConfirm } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { BatchMenu } from '../components/batch-edit';
import RuleTable from '../components/rule-table';
import ValidationField, { focusFirstError } from '../components/validation-field';
import { useGroupEditor } from '../hooks/use-group-editor';
import { newRule } from '../transform';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { SaveEntry, Workflow } from '../typings';

import './group-config.scss';

export default defineComponent({
  name: 'GovernanceGroupConfig',
  props: {
    /** 编辑流程 hook 返回值，驱动抽屉、导航与提交 */
    flow: { type: Object as PropType<Workflow>, required: true },
    /** 编辑态的规则组 ID，新建时为空 */
    id: Number,
  },
  setup(props) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 规则组本地编辑器，管理基本信息、行数据与字段错误 */
    const editor = useGroupEditor(props.id, props.flow);
    /** 基本信息区域的 DOM 引用，用于聚焦首个错误字段 */
    const basic = useTemplateRef<HTMLElement>('basic');
    /** 规则表格组件引用，用于聚焦行内错误 */
    const table = useTemplateRef<InstanceType<typeof RuleTable>>('table');
    /**
     * 定位并聚焦校验失败的字段或规则行
     * @description 等待 DOM 更新后，基本信息错误聚焦到基本信息区域，行内错误交由表格定位；目标为空时不处理
     * @param {ReturnType<typeof editor.submit>} target - 提交校验返回的定位目标，无需定位时为 undefined
     * @returns {Promise<void>} 等待 DOM 更新与聚焦完成后兑现
     */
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
    /**
     * 确认保存并在接口字段校验失败时定位首个错误
     * @description 直接保存明确失败时字段错误已带回本地草稿，立即滚动聚焦；结果未知时由保存摘要接管回读核验
     * @returns {Promise<SaveEntry | undefined>} 本次写入条目，未发起写入时为 undefined
     */
    async function confirmSave() {
      const entry = await editor.confirmSave();
      if (entry?.state === 'failed' && props.flow.fieldErrors.value) {
        await reveal(
          editor.fields.value.name || editor.fields.value.priority
            ? { basic: true }
            : { rowKey: editor.rowErrors.value.keys().next().value }
        );
      }
      return entry;
    }
    return { t, ...editor, submit: (debug: boolean) => reveal(editor.submit(debug)), confirmSave };
  },
  render() {
    const { t, flow, group, selected } = this;
    /** 合并编辑流程与本地加载的忙碌态，用于禁用交互 */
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
        <main class='ag-config'>
          <h2 class='ag-config-heading'>{t('基本信息')}</h2>
          <div
            ref='basic'
            class='ag-basic'
          >
            <div class='ag-config-field'>
              <label class='ag-config-required-label'>{t('规则组名称')}</label>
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
            <div class='ag-config-field'>
              <label class='ag-config-required-label'>{t('优先级')}</label>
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
          <h2 class='ag-config-heading'>{t('规则配置')}</h2>
          <div class='ag-config-toolbar'>
            <div class='ag-config-actions'>
              <Button
                class='ag-config-create-button'
                disabled={busy}
                theme='primary'
                outline
                onClick={() => this.insert([newRule(group.id)])}
              >
                <i
                  class='icon-monitor icon-mc-add ag-config-add-icon'
                  aria-hidden='true'
                />
                {t('新增规则')}
              </Button>
              <Button
                class='ag-config-clone-button'
                disabled={busy || !selected.length}
                onClick={this.cloneSelected}
              >
                {t('批量克隆')}
              </Button>
              <BatchMenu
                disabled={busy || !selected.length}
                onSelect={field => flow.openBatch(field, this.checked, this.update)}
              />
              {!!selected.length && <span class='ag-config-selection-count'>{t('已选 {n} 条', { n: selected.length })}</span>}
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
          <footer class='ag-config-footer'>
            <PopConfirm
              cancelText={t('取消')}
              content={t('保存后将更新该规则组及全部规则配置。')}
              placement='top-start'
              popoverOptions={
                { isShow: this.confirming, trigger: 'manual' } as InstanceType<typeof PopConfirm>['$props']['popoverOptions']
              }
              title={t('确认保存？')}
              confirmText={t('确认保存')}
              onAfter-hidden={() => this.cancelSave()}
              onCancel={this.cancelSave}
              onConfirm={this.confirmSave}
            >
              <Button
                disabled={!this.changed || busy}
                loading={flow.busy.value}
                theme='primary'
                onClick={() => this.submit(false)}
              >
                {t('保存')}
              </Button>
            </PopConfirm>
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
