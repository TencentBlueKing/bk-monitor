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

import { Button } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { scopeLabels } from './action-result';
import Conditions from './conditions';
import { useDetailGovernance } from './hooks/use-governance';
import { actionLabels, effectLabels, governanceUrl, groupTitle, matchTime, ruleReasons } from './presentation';
import ActionSummary from '@/pages/alarm-governance/components/action-summary';
import PriorityBadge from '@/pages/alarm-governance/components/priority-badge';

import type { RuleGroupResult, RuleRow } from './model';
import type { Rule } from '@/pages/alarm-governance/typings';

import './rule-history.scss';
import './shared.scss';

const comparisons = { changed: '当前配置已变更', unchanged: '当前配置未变更', unknown: '缺少可比的历史配置' };
const errors = {
  forbidden: '无权限查看当前配置',
  unavailable: '当前配置不可用',
  deleted: '已删除',
  loading: '加载中...',
};

export const RuleConfiguration = defineComponent({
  name: 'GovernanceRuleConfiguration',
  props: { rule: { type: Object as PropType<Rule>, required: true } },
  setup() {
    const { names } = useDetailGovernance();
    const { t } = useI18n();
    return { names, t };
  },
  render() {
    return (
      <div class='adg-columns'>
        <div>
          <h5 class='adg-heading'>{this.t('处理方式')}</h5>
          <ActionSummary
            names={this.names}
            rule={this.rule}
            compact
          />
        </div>
        <div>
          <h5 class='adg-heading'>{this.t('匹配规则')}</h5>
          <Conditions rule={this.rule} />
        </div>
      </div>
    );
  },
});

export default defineComponent({
  name: 'GovernanceRuleHistory',
  props: {
    group: { type: Object as PropType<RuleGroupResult>, required: true },
    timezone: String,
  },
  emits: { close: () => true },
  setup() {
    const { t } = useI18n();
    const { compare, current, access } = useDetailGovernance();
    return { t, compare, current, access };
  },
  render() {
    const { group, t } = this;
    const time = matchTime(group.matchedAt, this.timezone);
    const originalName = group.rows.find(row => row.snapshot?.group_name)?.snapshot.group_name;
    const comparison = (row: RuleRow) => {
      const result = this.current.get(row.hit.rule_id);
      if (!result) return null;
      if (result.state !== 'ready') {
        return (
          <div
            class='adg-note adg-line'
            role='status'
          >
            {t(errors[result.state])}
            {result.state === 'unavailable' && (
              <Button
                text
                onClick={() => this.compare(row)}
              >
                {t('重试')}
              </Button>
            )}
          </div>
        );
      }
      const { group: now, rule, editable } = result;
      return (
        <div class='adg-current'>
          <div class='adg-line'>
            <strong class='adg-heading'>{t(comparisons[result.comparison])}</strong>
            {t('当前规则组')}
            {now.priority != null && <PriorityBadge value={now.priority} />}
            <span>
              {now.name} (#{now.id})
            </span>
            {!rule.enabled && <span>{t('已停用')}</span>}
            {editable ? (
              <a
                href={governanceUrl(now.bizId, `/edit/${now.id}`)}
                rel='noopener noreferrer'
                target='_blank'
              >
                {t('编辑规则组')}
              </a>
            ) : (
              <span class='adg-muted'>{t('只读')}</span>
            )}
          </div>
          <RuleConfiguration rule={rule} />
        </div>
      );
    };
    return (
      <section class='adg-history'>
        <div class='adg-line'>
          <strong class='adg-heading'>{t('当时规则组')}</strong>
          {group.priority != null && <PriorityBadge value={group.priority} />}
          <span>
            {originalName || groupTitle(group, t)} (#{group.id})
          </span>
          <span class='adg-muted'>{time || t('组匹配时间未知')}</span>
          <Button
            class='adg-end'
            text
            onClick={() => this.$emit('close')}
          >
            {t('收起')}
          </Button>
        </div>
        {group.rows.map(row => {
          const { hit, rule } = row;
          const reasons = ruleReasons(row, t);
          return (
            <div
              key={hit.rule_id}
              class='adg-history-rule'
            >
              <div class='adg-line'>
                <strong class='adg-heading'>{t('规则 #{id}', { id: hit.rule_id })}</strong>
                <span class={['adg-effect', row.state]}>{t(effectLabels[row.state])}</span>
                {hit.action_types?.length > 0 && (
                  <span>
                    {t('生效动作')}：{hit.action_types.map(key => t(actionLabels[key] ?? key)).join('、')}
                  </span>
                )}
                {this.access?.view && !this.current.has(hit.rule_id) && (
                  <Button
                    class='adg-end'
                    text
                    onClick={() => this.compare(row)}
                  >
                    {t('对比当前配置')}
                  </Button>
                )}
                {this.access?.view === false && <span class='adg-muted adg-end'>{t('无权限查看当前配置')}</span>}
              </div>
              {row.attributes && (
                <div class='adg-note adg-line'>
                  {t('级别和标签')}：
                  {t(
                    hit.attributes_selected == null ? '是否入选未知' : hit.attributes_selected ? '入选裁决层' : '未入选'
                  )}
                </div>
              )}
              {hit.noise_scopes?.length > 0 && (
                <div class='adg-note adg-line'>
                  {t('实际拦截')}：{hit.noise_scopes.map(scope => t(scopeLabels[scope])).join('、')}
                </div>
              )}
              {reasons.map(({ name, message }) => (
                <div
                  key={name}
                  class='adg-note adg-line'
                >
                  {name} · {message}
                </div>
              ))}
              {rule ? <RuleConfiguration rule={rule} /> : <div class='adg-note adg-line'>{t('当时配置不可用')}</div>}
              {comparison(row)}
            </div>
          );
        })}
      </section>
    );
  },
});
