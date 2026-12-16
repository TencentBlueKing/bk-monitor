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

import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { modeNames, severityNames } from '../utils/rules';

import type { Mode, Rule } from '../typings';

export const ModeBadge = defineComponent({
  name: 'GovernanceModeBadge',
  props: {
    mode: { type: String as PropType<Mode>, required: true },
  },
  setup() {
    const { t } = useI18n();
    return { t };
  },
  render() {
    return (
      <span class={['ag-mode', this.mode]}>
        <i
          class={['ag-svg', `ag-mode-${this.mode}`]}
          aria-hidden='true'
        />
        {this.t(modeNames[this.mode])}
      </span>
    );
  },
});

export default defineComponent({
  name: 'GovernanceActionSummary',
  props: {
    rule: { type: Object as PropType<Rule>, required: true },
    compact: Boolean,
    mode: String as PropType<Mode>,
  },
  setup() {
    const { t } = useI18n();
    const store = useGovernanceStore();
    return { t, store };
  },
  render() {
    const { rule, t, store } = this;
    const label = (name: string, values: (number | string)[], prefix = '') =>
      values.length > 0 && (
        <div class='ag-summary-line'>
          <span class='ag-summary-label'>{t(name)}</span>
          <div class='ag-values'>
            {prefix && <span>{prefix}</span>}
            {values.map((value, i) => (
              <span
                key={i}
                class='ag-chip'
              >
                {value}
              </span>
            ))}
          </div>
        </div>
      );
    const group = (mode: Mode, children) =>
      (!this.mode || this.mode === mode) && (
        <div class='ag-summary-group'>
          {!this.compact && <ModeBadge mode={mode} />}
          <div class='ag-summary-fields'>{children}</div>
        </div>
      );
    const upgrade = rule.notice?.upgrade;
    const teamNames = (ids: number[]) => ids.map(id => store.teams.get(id) ?? id);
    return (
      <div class={['ag-summary', { 'is-compact': this.compact }]}>
        {rule.unsupported && <span class='ag-warn'>{t('规则含有暂不支持的动作')}</span>}
        {rule.dispatch &&
          group('dispatch', [
            label('告警组', teamNames(rule.teams)),
            rule.notice && !rule.notice.enabled && label('告警通知', [t('已停用')]),
            rule.process &&
              label('流程套餐', [
                (store.processes.get(rule.process.id) ?? rule.process.id) +
                  (rule.process.enabled ? '' : t('（已停用）')),
              ]),
            label('追加标签', rule.tags),
            rule.notice?.enabled &&
              upgrade?.enabled &&
              label(
                '通知升级',
                teamNames(upgrade.teams),
                t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: upgrade.interval })
              ),
            !!rule.severity && (
              <div class='ag-summary-line'>
                <span class='ag-summary-label'>{t('等级调整')}</span>
                <span class={`ag-severity level-${rule.severity}`}>
                  <i class='icon-monitor icon-mc-alarm-abnormal' />
                  {t(severityNames[rule.severity])}
                </span>
              </div>
            ),
          ])}
        {rule.ai &&
          group(
            'ai',
            rule.ai.legacy
              ? [
                  label(
                    '历史告警组配置',
                    teamNames(rule.ai.legacy.user_groups ?? rule.teams).length
                      ? teamNames(rule.ai.legacy.user_groups ?? rule.teams)
                      : [t('未指定告警组')]
                  ),
                ]
              : [
                  label('告警分析通知给', rule.ai.alertChatIds.length ? rule.ai.alertChatIds : [t('待填写')]),
                  label('故障分析通知给', rule.ai.incidentChatIds.length ? rule.ai.incidentChatIds : [t('待填写')]),
                ]
          )}
        {rule.noise &&
          group('noise', [
            label(
              '降噪范围',
              rule.noise.scopes.map(scope => (scope === 'dispatch' ? t('不执行告警分派') : t('不执行 AI 分析')))
            ),
            rule.noise.remark && label('备注', [rule.noise.remark]),
          ])}
      </div>
    );
  },
});
