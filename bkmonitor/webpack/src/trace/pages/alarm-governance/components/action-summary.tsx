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
import { type PropType, computed, defineComponent } from 'vue';

import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { tagText } from '../transform';
import { modeNames } from '../utils/rules';
import { type SummaryNames, summaryFields } from './summary-fields';

import type { Mode, Rule } from '../typings';

import './action-summary.scss';

/** 处理方式徽标和结果页签共用的图标类名 */
export const modeIcons: Record<Mode, string> = {
  dispatch: 'icon-gaojingfenpai',
  ai: 'icon-zhinengti',
  noise: 'icon-jiangzao',
};

const ModeBadge = defineComponent({
  name: 'GovernanceModeBadge',
  props: {
    /** 处理方式，必传；决定图标样式与展示文案 */
    mode: { type: String as PropType<Mode>, required: true },
  },
  setup() {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    return { t };
  },
  render() {
    return (
      <span class={['ag-mode', this.mode]}>
        <i
          class={['icon-monitor', modeIcons[this.mode], 'ag-mode-icon']}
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
    /** 待展示摘要的规则，必传 */
    rule: { type: Object as PropType<Rule>, required: true },
    /** 是否紧凑展示，紧凑时隐藏处理方式徽标 */
    compact: Boolean,
    /** 全局调试分派聚合按设计顺序呈现等级和附加标签。 */
    groupedDispatch: Boolean,
    /** 仅展示指定处理方式的分组，不传则展示全部分组 */
    mode: String as PropType<Mode>,
    /** 详情提供只读字典，配置页沿用编辑仓库。 */
    names: Object as PropType<SummaryNames>,
  },
  setup(props) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    const store = props.names ? undefined : useGovernanceStore();
    const directory = computed(() => props.names ?? store);
    return { t, directory };
  },
  render() {
    const { rule, t, directory } = this;
    const { label, severityField, teamNames } = summaryFields(t, directory);
    const teamLabel = this.names && rule.userType
      ? rule.userType === 'follower' ? '关注组' : '负责人告警组'
      : '告警组';
    const upgrade = rule.notice?.upgrade;
    const tags = label('追加标签', rule.tags.map(tagText));
    const severity = severityField(rule.severity);
    const upgradeSummary =
      rule.notice?.enabled &&
      upgrade?.enabled &&
      label(
        '通知升级',
        teamNames(upgrade.teams),
        t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: upgrade.interval })
      );
    /**
     * 按处理方式渲染分组摘要
     * @description 指定 mode 且与当前分组不匹配时不渲染，紧凑模式下省略徽标
     * @param {Mode} mode - 分组对应的处理方式
     * @param {(VNode | false)[]} children - 分组内的摘要行节点集合
     * @returns {VNode | false} 分组节点，未满足展示条件时为 false
     */
    const group = (mode: Mode, children) =>
      (!this.mode || this.mode === mode) && (
        <div class='ag-summary-group'>
          {!this.compact && <ModeBadge mode={mode} />}
          <div class='ag-summary-fields'>
            {children}
            {this.mode && !rule.dispatch && [tags, severity]}
          </div>
        </div>
      );
    return (
      <div class={['ag-summary', { 'is-compact': this.compact }]}>
        {rule.unsupported && <span class='ag-summary-warning'>{t('规则含有暂不支持的动作')}</span>}
        {rule.dispatch &&
          group('dispatch', [
            label(teamLabel, teamNames(rule.teams)),
            rule.notice && !rule.notice.enabled && label('告警通知', [t('已停用')]),
            rule.process &&
              label('流程套餐', [
                (directory.processes.get(rule.process.id) ?? rule.process.id) +
                  (rule.process.enabled ? '' : t('（已停用）')),
              ]),
            ...(this.groupedDispatch ? [upgradeSummary, severity, tags] : [tags, upgradeSummary, severity]),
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
                  label('告警分析通知给', this.names || rule.ai.alertChatIds.length ? rule.ai.alertChatIds : [t('待填写')]),
                  label('故障分析通知给', this.names || rule.ai.incidentChatIds.length ? rule.ai.incidentChatIds : [t('待填写')]),
                  this.names && !rule.ai.alertChatIds.length && !rule.ai.incidentChatIds.length && <span>{t('分析群配置不可用')}</span>,
                ]
          )}
        {rule.noise &&
          group('noise', [
            label(
              '降噪范围',
              rule.noise.scopes.map(scope => (scope === 'dispatch' ? t('不执行告警分派') : t('不执行 AI 分析')))
            ),
            this.names && !rule.noise.scopes.length && <span>{t('降噪范围未知')}</span>,
            rule.noise.remark && label('备注', [rule.noise.remark]),
          ])}
        {!this.mode && !rule.dispatch && (tags || severity) && (
          <div class='ag-summary-group'>
            <div class='ag-summary-fields'>
              {tags}
              {severity}
            </div>
          </div>
        )}
      </div>
    );
  },
});
