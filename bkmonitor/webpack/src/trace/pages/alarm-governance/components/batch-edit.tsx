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
import { emptyAnalysis, newRule, tagText } from '../transform';
import {
  batchErrorField,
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

import type { BatchKey, Rule, RuleErrors } from '../typings';

import './batch-edit.scss';

export const BatchMenu = defineComponent({
  name: 'GovernanceBatchMenu',
  props: {
    /** 是否禁用批量编辑入口 */
    disabled: Boolean,
  },
  emits: {
    /** 选中的待批量编辑字段键 */
    select: (_field: BatchKey) => true,
  },
  setup() {
    /** 国际化翻译函数 */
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
                class='icon-monitor icon-arrow-down ag-batch-arrow-icon'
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
    /** 当前批量编辑的字段键，必传 */
    field: { type: String as PropType<BatchKey>, required: true },
    /** 参与批量编辑的规则行，必传；可能包含被跳过的行 */
    rows: { type: Array as PropType<Rule[]>, required: true },
    /** 是否处于提交中；用于展示保存加载态、禁用取消并阻止弹窗关闭 */
    busy: Boolean,
    /** 提交失败时的接口请求错误提示文案，可选 */
    requestError: String,
    /** 接口返回的按规则键索引的字段校验错误，可选 */
    fieldErrors: Object as PropType<Map<string, RuleErrors>>,
  },
  emits: {
    /** 提交时携带原行与新规则 */
    save: (_original: Rule[], _rules: Rule[]) => true,
    /** 取消并关闭批量编辑 */
    cancel: () => true,
    /** 表单已编辑 */
    edit: () => true,
  },
  setup(props, { emit }) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 告警治理状态仓库，用于查询分组、告警组与流程名称 */
    const store = useGovernanceStore();
    /** 批量编辑表单值，以一条初始化后的规则作为字段载体，不直接对应任一选中行 */
    const form = shallowRef<Rule>({
      ...newRule(),
      dispatch: true,
      notice: { enabled: true },
      ai: emptyAnalysis(),
    });
    /** 弹窗内容容器的模板引用，用于聚焦首个错误提示 */
    const content = useTemplateRef<HTMLElement>('content');
    /** 是否已尝试提交，控制本地校验错误是否展示 */
    const submitted = shallowRef(false);
    /** 每条已选规则行的变更预览，含展示名称、原行、新规则与跳过原因 */
    const diff = computed(() =>
      props.rows.map((row, index) => {
        const name = [store.groupMap.get(row.groupId)?.name, `#${row.id ?? index + 1}`].filter(Boolean).join(' · ');
        return { name, ...previewPatch(row, props.field, form.value, t) };
      })
    );
    // 预览保留全部选中行及跳过原因。校验和提交复用同一批目标，确保提交内容与预览一致。
    /** 适用（未跳过）的预览目标，供本地校验、错误聚合与提交共用 */
    const targets = computed(() => diff.value.filter(item => !item.reason));
    /** 接口返回的字段校验错误，按规则键索引，由 fieldErrors 同步 */
    const remote = shallowRef<Map<string, RuleErrors>>();
    /** 提交后按控件聚合的本地校验错误，未提交时为空，每个控件只取首个冲突 */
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
    /** 合并本地与接口校验错误的展示集合，本地优先；同一控件仅取首个错误，告警组批改时升级组错误并入告警组 */
    const errors = computed(() => {
      const messages = { ...local.value };
      if (!remote.value) return messages;
      for (const { next, name } of targets.value) {
        const issues = remote.value.get(next.key);
        if (!issues) continue;
        for (const key of Object.keys(issues) as (keyof RuleErrors)[]) {
          const field = batchErrorField(props.field, key);
          if (field) messages[field] ??= `${name} · ${issues[key]}`;
        }
      }
      return messages;
    });
    /** 同步接口校验错误，收到错误时在下一帧聚焦首个错误提示 */
    watch(
      () => props.fieldErrors,
      value => {
        remote.value = value;
        if (value) void nextTick(() => focusFirstError(content.value));
      }
    );
    /** 表单变化时按字段差异清除已修正的接口校验错误 */
    watch(form, (after, before) => {
      if (!remote.value) return;
      remote.value = new Map([...remote.value].map(([key, issues]) => [key, retainFieldErrors(issues, before, after)]));
    });
    /**
     * 提交批量编辑
     * @description 标记已提交并触发本地校验；存在错误时聚焦首个错误提示，校验通过且存在适用目标时派发 save 事件
     */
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
    /**
     * 生成指定字段在变更预览中的可读描述
     * @description 告警组与流程标识优先映射为名称，未匹配时回退为原始标识；匹配条件按 AND/OR 拼接
     * @param {Rule} row - 变更前后任一版本的规则
     * @returns {string | undefined} 该字段的描述文案，未覆盖字段返回 undefined
     */
    function describe(row: Rule) {
      /**
       * 将告警组标识列表拼接为展示名称
       * @param {number[]} ids - 告警组标识列表
       * @returns {string} 以 ', ' 连接的名称，未匹配时回退为原始标识
       */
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
          return row.tags.map(tagText).join(', ');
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
        class='ag-batch'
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
                  class='ag-batch-request-error'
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
                        <div class='ag-batch-skip-reason'>{item.reason}</div>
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
            <div class='ag-batch-footer'>
              <Button
                disabled={!this.targets.length || this.busy}
                loading={this.busy}
                theme='primary'
                onClick={this.save}
              >
                {t('保存')}
              </Button>
              <Button
                disabled={this.busy}
                loading={this.busy}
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
