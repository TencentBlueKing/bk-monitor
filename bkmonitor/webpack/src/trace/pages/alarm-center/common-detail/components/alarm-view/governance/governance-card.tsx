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
import {
  type PropType,
  computed,
  defineComponent,
  onDeactivated,
  onScopeDispose,
  shallowRef,
  useTemplateRef,
} from 'vue';

import { useI18n } from 'vue-i18n';
import { type TippyComponent, Tippy } from 'vue-tippy';

import ActionResult from './action-result';
import infoIcon from './assets/info.svg';
import Conditions from './conditions';
import GroupLink from './group-link';
import { useDetailGovernance } from './hooks/use-governance';
import { type GovernanceCard, type RuleGroupResult, isEffective } from './model';
import { effectLabels, governanceUrl, groupTitle, matchTime, ruleReasons } from './presentation';
import RuleHistory from './rule-history';
import { modeNames } from '@/pages/alarm-governance/utils/rules';

import './governance-card.scss';
import './shared.scss';

export default defineComponent({
  name: 'AlarmGovernanceCard',
  props: {
    card: { type: Object as PropType<GovernanceCard>, required: true },
    timezone: String,
  },
  setup(props) {
    const { t } = useI18n();
    const { model, compare } = useDetailGovernance();
    const popover = useTemplateRef<TippyComponent>('popover');
    const expanded = shallowRef<number>();
    const selected = computed(() => props.card.groups.find(group => group.id === expanded.value));
    const active = computed(() => props.card.groups.filter(group => isEffective(group.state)));
    const hide = () => popover.value?.hide();
    let revision = 0;
    const select = (group?: RuleGroupResult) => {
      hide();
      ++revision;
      expanded.value = expanded.value === group?.id ? undefined : group?.id;
    };
    const open = async (group: RuleGroupResult) => {
      hide();
      const request = ++revision;
      expanded.value = group.id;
      const result = await compare(group.rows[0]);
      if (revision === request && result?.state === 'ready') {
        window.open(governanceUrl(result.group.bizId, `?groupId=${result.group.id}`), '_blank', 'noopener,noreferrer');
      }
    };
    onDeactivated(() => {
      ++revision;
      hide();
    });
    onScopeDispose(() => {
      ++revision;
    });
    return { t, model, active, selected, hide, select, open };
  },
  render() {
    const { t, card, active, model, selected } = this;
    const { mode, groups, inactiveCount } = card;
    const title = t(modeNames[mode]);
    const groupLink = (group: RuleGroupResult, multiline = false) => (
      <GroupLink
        expanded={selected?.id === group.id}
        group={group}
        multiline={multiline}
        onOpen={() => this.open(group)}
        onSelect={() => this.select(group)}
      />
    );
    const allGroups = () => (
      <Tippy
        ref='popover'
        appendTo={() => document.body}
        contentTag='div'
        maxWidth={380}
        placement='top'
        theme='light adg-popover'
        trigger='mouseenter focusin click'
        zIndex={9999}
        interactive
      >
        {{
          default: () => (
            <button
              class='adg-button adg-more'
              type='button'
              onKeydown={event => event.key === 'Escape' && this.hide()}
            >
              {inactiveCount ? (
                <i18n-t
                  keypath='另有：{count} 未生效规则组'
                  tag='span'
                >
                  {{ count: () => <span class='adg-count'>{inactiveCount}</span> }}
                </i18n-t>
              ) : (
                t('匹配规则组')
              )}
            </button>
          ),
          content: () => (
            <div
              class='adg-popover-content'
              onKeydown={event => event.key === 'Escape' && this.hide()}
            >
              <strong>{t('匹配规则组')}</strong>
              <ul>
                {groups.map(group => (
                  <li key={group.id}>
                    <span class={['adg-effect', group.state]}>{t(effectLabels[group.state])}</span>
                    {groupLink(group, true)}
                  </li>
                ))}
              </ul>
            </div>
          ),
        }}
      </Tippy>
    );
    const activeRows = active.flatMap(group =>
      group.rows.filter(row => isEffective(row.state)).map(row => ({ row, group }))
    );
    const fallback = groups.length === 1 ? groups[0] : undefined;
    const inactive = !card.showDetails && groups.length && groups.every(group => group.state === 'inactive');
    const reasons = groups.flatMap(group => group.rows.flatMap(row => ruleReasons(row, t)));
    const commonReason =
      reasons.length && reasons.every(reason => reason.message === reasons[0].message) ? reasons[0].message : undefined;
    const summary =
      mode === 'ai' && model.analysis === 'blocked'
        ? t('已被降噪拦截')
        : mode === 'dispatch' && model.scopes?.includes('dispatch')
          ? t('告警分派已拦截')
          : inactive
            ? commonReason || t('查看未生效原因')
            : t('部分规则历史不可用');
    return (
      <section
        class='adg-card adg-surface'
        aria-label={title}
      >
        {(active.length ? active : [fallback]).map((group, index) => {
          const state = active.length ? group.state : inactive ? 'inactive' : 'unknown';
          const time = matchTime(group?.matchedAt, this.timezone);
          return (
            <div
              key={group?.id ?? mode}
              class='adg-header'
            >
              <div class='adg-header-main'>
                <span class={['adg-effect', state]}>{t(effectLabels[state])}</span>
                <strong class='adg-heading'>{title}:</strong>
                {active.length ? (
                  groupLink(group)
                ) : (
                  <span class='adg-reason'>
                    <img
                      alt=''
                      src={infoIcon}
                    />
                    {summary}
                  </span>
                )}
              </div>
              <span class='adg-time'>{time ? t('匹配时间：{time}', { time }) : group && t('组匹配时间未知')}</span>
              {index === 0 && (groups.length > 1 || (groups.length === 1 && !active.length)) && allGroups()}
            </div>
          );
        })}
        {card.showDetails && (
          <div class='adg-columns'>
            <div>
              <h5 class='adg-heading'>{t('处理方式')}</h5>
              <ActionResult card={card} />
            </div>
            <div>
              <h5 class='adg-heading'>{t('匹配规则')}</h5>
              {!activeRows.length && <span class='adg-muted'>{t('当时配置不可用')}</span>}
              {activeRows.map(({ row, group }) => (
                <div
                  key={row.hit.rule_id}
                  class='adg-rule'
                >
                  {activeRows.length > 1 && (
                    <button
                      class='adg-button adg-rule-name'
                      type='button'
                      onClick={() => this.select(group)}
                    >
                      {groupTitle(group, t)} · {t('规则 #{id}', { id: row.hit.rule_id })}
                    </button>
                  )}
                  <Conditions rule={row.rule} />
                </div>
              ))}
            </div>
          </div>
        )}
        {selected && (
          <RuleHistory
            group={selected}
            timezone={this.timezone}
            onClose={() => this.select()}
          />
        )}
      </section>
    );
  },
});
