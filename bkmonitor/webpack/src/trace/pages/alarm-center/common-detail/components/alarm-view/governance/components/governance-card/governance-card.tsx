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
import { type PropType, computed, defineComponent, onDeactivated, shallowRef, useTemplateRef, watch } from 'vue';

import { Loading } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { type TippyComponent, Tippy } from 'vue-tippy';

import ActionResult from '../action-result/action-result';
import infoIcon from '../../assets/info.svg';
import Conditions from '../conditions/conditions';
import GroupLink from '../group-link/group-link';
import { useDetailGovernance } from '../../hooks/use-governance';
import { type GovernanceCard, type RuleGroupResult, type RuleRow, isEffective } from '../../utils/model';
import { effectLabels, governanceUrl, groupTitle, matchTime, ruleReasons } from '../../utils/presentation';
import RuleDiffDialog from '../rule-diff/rule-diff';
import RuleModeConfig from '../rule-mode-config/rule-mode-config';
import { modeNames } from '@/pages/alarm-governance/utils/rules';

import './governance-card.scss';
import '../../styles/shared.scss';

export default defineComponent({
  name: 'AlarmGovernanceCard',
  props: {
    card: { type: Object as PropType<GovernanceCard>, required: true },
    timezone: String,
  },
  setup(props) {
    const { t } = useI18n();
    const { model, bizId, compare, current, access } = useDetailGovernance();
    const popover = useTemplateRef<TippyComponent>('popover');
    const opened = shallowRef<number[]>([]);
    const diffRow = shallowRef<RuleRow>();
    const active = computed(() => props.card.groups.filter(group => isEffective(group.state)));
    const hide = () => popover.value?.hide();
    // 命中记录自带规则组 ID，直接在治理页定位该组；目标组已删除时由治理页回退到全部规则组。
    const open = (group: RuleGroupResult) => {
      hide();
      window.open(governanceUrl(bizId.value, `?groupId=${group.id}`), '_blank', 'noopener,noreferrer');
    };
    const toggleRule = (id: number) => {
      opened.value = opened.value.includes(id) ? opened.value.filter(item => item !== id) : [...opened.value, id];
    };
    const showDiff = (row: RuleRow) => {
      diffRow.value = row;
    };
    const hideDiff = () => {
      diffRow.value = undefined;
    };
    watch(
      () => props.card,
      () => {
        diffRow.value = undefined;
        opened.value = [];
      }
    );
    onDeactivated(() => {
      diffRow.value = undefined;
      hide();
    });
    return {
      t,
      model,
      active,
      opened,
      hide,
      open,
      toggleRule,
      compare,
      current,
      access,
      diffRow,
      showDiff,
      hideDiff,
    };
  },
  render() {
    const { t, card, active, model } = this;
    const { mode, groups, inactiveCount } = card;
    const title = t(modeNames[mode]);
    const groupLink = (group: RuleGroupResult, multiline = false) => (
      <GroupLink
        group={group}
        multiline={multiline}
        onOpen={() => this.open(group)}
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
    const status = (row: RuleRow) => {
      if (this.access?.view === false) {
        return (
          <span class='adg-diff-status'>
            <span class='adg-muted'>{t('无权限查看当前配置')}</span>
          </span>
        );
      }
      if (!this.access?.view) return null;
      const result = this.current.get(row.hit.rule_id);
      if (!result || result.state === 'loading') {
        return (
          <span
            class='adg-diff-status adg-diff-loading'
            role='status'
          >
            <Loading
              class='adg-diff-spin'
              mode='spin'
              size='mini'
              theme='primary'
              loading
            />
            <span class='adg-muted'>{t('规则比对中...')}</span>
          </span>
        );
      }
      if (result.state === 'not-found') {
        return (
          <span class='adg-diff-status adg-diff-alert adg-diff-invalid'>
            <i
              class='icon-monitor icon-mind-fill adg-diff-alert-icon'
              aria-hidden='true'
            />
            <span class='adg-diff-alert-text'>{t('当前规则不存在或已删除')}</span>
          </span>
        );
      }
      if (result.state === 'forbidden') {
        return (
          <span class='adg-diff-status'>
            <span class='adg-muted'>{t('无权限查看当前配置')}</span>
          </span>
        );
      }
      if (result.state === 'unavailable') {
        return (
          <span class='adg-diff-status'>
            <span class='adg-muted'>{t('当前配置不可用')}</span>
            <button
              class='adg-button adg-diff-link'
              type='button'
              onClick={() => this.compare(row)}
            >
              {t('重试')}
            </button>
          </span>
        );
      }
      if (result.state !== 'ready') return null;
      if (result.comparison === 'changed') {
        return (
          <span class='adg-diff-status adg-diff-alert'>
            <i
              class='icon-monitor icon-mind-fill adg-diff-alert-icon'
              aria-hidden='true'
            />
            <span class='adg-diff-alert-text'>
              {t('当前规则已有变更，')}
              <button
                class='adg-button adg-diff-link'
                type='button'
                onClick={() => this.showDiff(row)}
              >
                {t('查看差异')}
              </button>
            </span>
          </span>
        );
      }
      if (result.comparison === 'unchanged') return null;
      return (
        <span class='adg-diff-status'>
          <span class='adg-muted'>{t('缺少可比的历史配置')}</span>
        </span>
      );
    };
    const diff = this.diffRow ? this.current.get(this.diffRow.hit.rule_id) : undefined;
    const shownDiff = diff?.state === 'ready' ? diff : undefined;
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
              <div class='adg-rule-heading'>
                <h5 class='adg-heading'>{t('匹配规则快照')}</h5>
              </div>
              {!activeRows.length && <span class='adg-muted'>{t('当时配置不可用')}</span>}
              {activeRows.map(({ row, group }) => {
                const id = row.hit.rule_id;
                const isOpen = this.opened.includes(id);
                return (
                  <div
                    key={id}
                    class='adg-rule'
                  >
                    <div class='adg-rule-head'>
                      <button
                        class='adg-button adg-rule-name'
                        aria-expanded={isOpen}
                        type='button'
                        onClick={() => this.toggleRule(id)}
                      >
                        {groupTitle(group, t)} · {t('规则 #{id}', { id })}
                      </button>
                      {status(row)}
                    </div>
                    <Conditions rule={row.rule} />
                    {isOpen && (
                      <RuleModeConfig
                        mode={mode}
                        row={row}
                      />
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        )}
        {this.diffRow && shownDiff && (
          <RuleDiffDialog
            group={shownDiff.group}
            mode={mode}
            row={this.diffRow}
            rule={shownDiff.rule}
            onClose={this.hideDiff}
          />
        )}
      </section>
    );
  },
});
