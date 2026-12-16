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
import { type PropType, computed, defineComponent, nextTick, shallowRef, useTemplateRef, watch } from 'vue';

import { Button, Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { emptyAnalysis, newRule } from '../transform';
import {
  type RuleErrors,
  batchKeys,
  batchNames,
  methodNames,
  previewPatch,
  retainFieldErrors,
  ruleErrors,
  severityNames,
} from '../utils/rules';
import ActionMenu from './action-menu';
import RuleFields from './rule-fields';
import { focusFirstError } from './validation-field';

import type { BatchKey, Rule } from '../typings';

export const BatchMenu = defineComponent({
  name: 'GovernanceBatchMenu',
  props: { disabled: Boolean },
  emits: { select: (_field: BatchKey) => true },
  setup() {
    const { t } = useI18n();
    return { t };
  },
  render() {
    return (
      <ActionMenu
        items={batchKeys.map(field => ({
          label: this.t(batchNames[field]),
          select: () => this.$emit('select', field),
        }))}
        disabled={this.disabled}
      >
        {{
          default: ({ expanded, toggle }) => (
            <Button
              class='ag-batch-trigger'
              aria-expanded={expanded}
              disabled={this.disabled}
              onClick={toggle}
            >
              {this.t('批量编辑')}
              <i
                class='ag-svg ag-chevron-down'
                aria-hidden='true'
              />
            </Button>
          ),
        }}
      </ActionMenu>
    );
  },
});

export default defineComponent({
  name: 'GovernanceBatchEdit',
  props: {
    field: { type: String as PropType<BatchKey>, required: true },
    rows: { type: Array as PropType<Rule[]>, required: true },
    busy: Boolean,
    requestError: String,
    fieldErrors: Object as PropType<Map<string, RuleErrors>>,
  },
  emits: { save: (_original: Rule[], _rules: Rule[]) => true, cancel: () => true, edit: () => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const form = shallowRef<Rule>({
      ...newRule(),
      dispatch: true,
      notice: { enabled: true },
      ai: emptyAnalysis(),
    });
    const content = useTemplateRef<HTMLElement>('content');
    const submitted = shallowRef(false);
    const diff = computed(() =>
      props.rows.map((row, index) => {
        const name = [store.groupMap.get(row.groupId)?.name, `#${row.id ?? index + 1}`].filter(Boolean).join(' · ');
        return { name, ...previewPatch(row, props.field, form.value, t) };
      })
    );
    // 预览保留全部选中行及跳过原因。校验和提交复用同一批目标，确保提交内容与预览一致。
    const targets = computed(() => diff.value.filter(item => !item.reason));
    const remote = shallowRef<Map<string, RuleErrors>>();
    const local = computed(() => {
      const messages: RuleErrors = {};
      if (!submitted.value) return messages;
      // 每个控件只展示第一个实际冲突的规则，跳过行和未修改行不参与校验。
      for (const item of targets.value) {
        const issues = ruleErrors(item.next, t, props.field);
        for (const field of Object.keys(issues) as (keyof RuleErrors)[]) {
          messages[field] ??= `${item.name} · ${issues[field]}`;
        }
      }
      return messages;
    });
    const errors = computed(() => {
      const messages = { ...local.value };
      if (!remote.value) return messages;
      for (const { next, name } of targets.value) {
        const issues = remote.value.get(next.key);
        if (!issues) continue;
        for (const key of Object.keys(issues) as (keyof RuleErrors)[]) {
          const field = props.field === 'teams' && key === 'upgradeTeams' ? 'teams' : key;
          messages[field] ??= `${name} · ${issues[key]}`;
        }
      }
      return messages;
    });
    watch(
      () => props.fieldErrors,
      value => {
        remote.value = value;
        if (value) void nextTick(() => focusFirstError(content.value));
      }
    );
    watch(form, (after, before) => {
      if (!remote.value) return;
      remote.value = new Map([...remote.value].map(([key, issues]) => [key, retainFieldErrors(issues, before, after)]));
    });
    function save() {
      submitted.value = true;
      if (Object.keys(local.value).length) {
        void nextTick(() => focusFirstError(content.value));
        return;
      }
      if (!targets.value.length) return;
      emit(
        'save',
        targets.value.map(item => item.row),
        targets.value.map(item => item.next)
      );
    }
    function describe(row: Rule) {
      const names = (ids: number[]) => ids.map(id => store.teams.get(id) ?? id).join(', ');
      switch (props.field) {
        case 'enabled':
          return row.enabled ? t('开启') : t('关闭');
        case 'conditions':
          return row.conditions
            .map((item, i) =>
              [
                i ? (item.join === 'or' ? 'OR' : 'AND') : '',
                item.field,
                methodNames[item.method],
                item.values.map(v => (v === '' ? '""' : v)).join(', '),
              ].join(' ')
            )
            .join(' ');
        case 'teams':
          return names(row.teams);
        case 'upgrade': {
          const upgrade = row.notice?.upgrade;
          return upgrade?.enabled ? `${t('{n} 分钟', { n: upgrade.interval })} · ${names(upgrade.teams)}` : t('关闭');
        }
        case 'process':
          return row.process
            ? (store.processes.get(row.process.id) || row.process.id) + (row.process.enabled ? '' : t('（已停用）'))
            : t('无');
        case 'tags':
          return row.tags.join(', ');
        case 'severity':
          return t(severityNames[row.severity]);
        case 'ai':
          return row.ai?.legacy
            ? t('历史告警组配置')
            : row.ai
              ? [row.ai.alertChatIds.join(', '), row.ai.incidentChatIds.join(', ')].join(' / ')
              : t('关闭');
      }
    }
    return { form, t, store, errors, diff, targets, describe, save };
  },
  render() {
    const { t, field } = this;
    return (
      <Dialog
        width={480}
        class='ag-dialog ag-batch'
        beforeClose={() => !this.busy}
        escClose={false}
        isShow={true}
        quickClose={false}
        title={t('批量编辑')}
        transfer={false}
        onClosed={() => this.$emit('cancel')}
      >
        {{
          default: () => (
            <div
              ref='content'
              class='ag-batch-content'
            >
              {this.requestError && (
                <div
                  class='ag-banner'
                  role='alert'
                >
                  {this.requestError}
                </div>
              )}
              <RuleFields
                errors={this.errors}
                field={field}
                rule={this.form}
                batch
                onChange={value => {
                  this.form = value;
                  this.$emit('edit');
                }}
              />
              <div class='ag-batch-count'>
                {t('适用 {count} 条，跳过 {skip} 条', {
                  count: this.targets.length,
                  skip: this.rows.length - this.targets.length,
                })}
              </div>
              <details open={field === 'conditions' || this.rows.length !== this.targets.length}>
                <summary>{t('查看变更及跳过原因')}</summary>
                <div class='ag-change-list'>
                  {this.diff.map(item => (
                    <div key={item.row.key}>
                      <strong>{item.name}</strong>
                      {item.reason ? (
                        <div class='ag-warn'>{item.reason}</div>
                      ) : (
                        <>
                          <div class='ag-before'>{this.describe(item.row) || '--'}</div>
                          <div class='ag-after'>{this.describe(item.next) || '--'}</div>
                        </>
                      )}
                    </div>
                  ))}
                </div>
              </details>
            </div>
          ),
          footer: () => (
            <div class='ag-buttons'>
              <Button
                disabled={!this.targets.length}
                loading={this.busy}
                theme='primary'
                onClick={this.save}
              >
                {t('保存')}
              </Button>
              <Button
                disabled={this.busy}
                onClick={() => this.$emit('cancel')}
              >
                {t('取消')}
              </Button>
            </div>
          ),
        }}
      </Dialog>
    );
  },
});
