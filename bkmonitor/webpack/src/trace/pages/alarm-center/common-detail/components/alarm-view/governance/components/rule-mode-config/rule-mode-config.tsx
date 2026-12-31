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
import { type PropType, type VNode, defineComponent, resolveDirective, withDirectives } from 'vue';

import { useI18n } from 'vue-i18n';

import { scopeLabels } from '../action-result/action-result';
import { useDetailGovernance } from '../../hooks/use-governance';
import { type FieldKey, fieldState } from '../../utils/presentation';
import { summaryFields } from '@/pages/alarm-governance/components/summary-fields';
import { tagText } from '@/pages/alarm-governance/transform';

import type { RuleRow } from '../../utils/model';
import type { Mode } from '@/pages/alarm-governance/typings';

import './rule-mode-config.scss';
import '../../styles/shared.scss';

/**
 * 单条规则在本次匹配时的配置，只展示当前卡片处理方式相关的字段。
 * 未生效的配置项置灰并标注原因；缺少裁决证据时只有属性项标为未知，其余保持正常展示。
 */
export default defineComponent({
  name: 'GovernanceRuleModeConfig',
  props: {
    row: { type: Object as PropType<RuleRow>, required: true },
    mode: { type: String as PropType<Mode>, required: true },
  },
  setup() {
    const { t } = useI18n();
    const { names } = useDetailGovernance();
    return { t, names };
  },
  render() {
    const { row, mode, t, names } = this;
    const { rule } = row;
    const { label, severityField, teamNames } = summaryFields(t, names);
    const upgrade = rule?.notice?.upgrade;
    const teamLabel = rule?.userType === 'follower' ? '关注组' : rule?.userType ? '负责人告警组' : '告警组';
    const ai = rule?.ai;
    const legacy = ai?.legacy;
    const legacyTeams = legacy ? teamNames(legacy.user_groups ?? rule?.teams ?? []) : [];
    const noise = rule?.noise;
    const noiseScopes = noise?.scopes ?? [];

    // 原因只在悬停或聚焦时出现，默认只靠弱化样式标示未生效。
    const withTip = (node: JSX.Element, content: string) =>
      withDirectives(node as unknown as VNode, [
        [
          resolveDirective('tippy'),
          { content, theme: 'dark text-wrap', allowHTML: false, maxWidth: 360, delay: [200, 0], followCursor: true },
        ],
      ]);

    // 配置项组无内容时不渲染；命中未生效或是否入选未知时包裹状态容器并附带悬浮说明。
    const withFieldState = (key: FieldKey, ...nodes: unknown[]) => {
      const body = nodes.flat(Infinity).filter(Boolean);
      if (!body.length) return [];
      const state = fieldState(row, key, t);
      if (!state) return body;
      return withTip(
        <div
          class={['adg-field-state', state.kind]}
          tabindex={0}
        >
          <div class='adg-field-body'>{body}</div>
        </div>,
        state.kind === 'muted' ? `${t('未生效')} · ${state.message}` : t('是否入选未知')
      );
    };

    const renderFields = (fields: unknown[]) => {
      const items = fields.flat(Infinity).filter(Boolean);
      return items.length ? items : <span class='adg-muted'>{t('该处理方式无额外配置')}</span>;
    };

    return (
      <div class='adg-mode-config ag-summary'>
        <div class='ag-summary-group'>
          <div class='ag-summary-fields'>
            {!rule ? (
              <span class='adg-muted'>{t('当时配置不可用')}</span>
            ) : mode === 'dispatch' ? (
              renderFields([
                rule.unsupported && <span class='adg-muted'>{t('规则含有暂不支持的动作')}</span>,
                withFieldState(
                  'notice',
                  label(teamLabel, teamNames(rule.teams)),
                  rule.notice && !rule.notice.enabled && label('告警通知', [t('已停用')]),
                  rule.notice?.enabled &&
                    upgrade?.enabled &&
                    label(
                      '通知升级',
                      teamNames(upgrade.teams),
                      t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: upgrade.interval })
                    )
                ),
                withFieldState(
                  'itsm',
                  rule.process &&
                    label('流程套餐', [
                      (names.processes.get(rule.process.id) ?? rule.process.id) +
                        (rule.process.enabled ? '' : t('（已停用）')),
                    ])
                ),
                withFieldState('attributes', label('追加标签', rule.tags.map(tagText)), severityField(rule.severity)),
              ])
            ) : mode === 'ai' ? (
              renderFields([
                withFieldState(
                  'ai_analysis',
                  ai &&
                    (legacy
                      ? label('历史告警组配置', legacyTeams.length ? legacyTeams : [t('未指定告警组')])
                      : [
                          label('告警分析通知给', ai.alertChatIds),
                          label('故障分析通知给', ai.incidentChatIds),
                          !ai.alertChatIds.length && !ai.incidentChatIds.length && <span>{t('分析群配置不可用')}</span>,
                        ])
                ),
              ])
            ) : (
              renderFields([
                noise &&
                  withFieldState(
                    'noise',
                    noiseScopes.length ? (
                      <div class='ag-summary-line'>
                        <span class='ag-summary-label'>{t('降噪范围')}</span>
                        <div class='ag-values'>
                          {noiseScopes.map(scope => {
                            const state = fieldState(row, scope, t);
                            const muted = state?.kind === 'muted' ? state : undefined;
                            const chip = (
                              <span
                                key={scope}
                                class={['ag-summary-value', { 'is-muted': !!muted }]}
                                tabindex={muted ? 0 : undefined}
                              >
                                {t(scopeLabels[scope])}
                              </span>
                            );
                            return muted ? withTip(chip, `${t('未生效')} · ${muted.message}`) : chip;
                          })}
                        </div>
                      </div>
                    ) : (
                      <span>{t('降噪范围未知')}</span>
                    ),
                    noise.remark && label('备注', [noise.remark])
                  ),
              ])
            )}
          </div>
        </div>
      </div>
    );
  },
});
