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
import { tagText } from '../transform';
import { modeNames, severityNames } from '../utils/rules';

import type { Mode, Rule } from '../typings';

import './action-summary.scss';

/** 处理方式徽标和结果页签共用的图标类名 */
export const modeIcons: Record<Mode, string> = {
  dispatch: 'icon-gaojingfenpai',
  ai: 'icon-zhinengti',
  noise: 'icon-jiangzao',
};

export const ModeBadge = defineComponent({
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
    /** 仅展示指定处理方式的分组，不传则展示全部分组 */
    mode: String as PropType<Mode>,
  },
  setup() {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 告警治理状态仓库，用于查询告警组与流程名称 */
    const store = useGovernanceStore();
    return { t, store };
  },
  render() {
    const { rule, t, store } = this;
    /**
     * 渲染一行摘要标签与取值列表
     * @description 取值列表为空时不渲染该行，避免产生无内容的摘要项
     * @param {string} name - 标签文案的国际化键
     * @param {(number | string)[]} values - 以标签形式展示的取值列表
     * @param {string} [prefix] - 可选的前置说明文案，默认空串
     * @returns {VNode | false} 摘要行节点，无取值时为 false
     */
    const label = (name: string, values: (number | string)[], prefix = '') =>
      values.length > 0 && (
        <div class='ag-summary-line'>
          <span class='ag-summary-label'>{t(name)}</span>
          <div class='ag-values'>
            {prefix && <span>{prefix}</span>}
            {values.map((value, i) => (
              <span
                key={i}
                class='ag-summary-value'
              >
                {value}
              </span>
            ))}
          </div>
        </div>
      );
    const tags = label('追加标签', rule.tags.map(tagText));
    const severity = !!rule.severity && (
      <div class='ag-summary-line'>
        <span class='ag-summary-label'>{t('等级调整')}</span>
        <span class={`ag-severity level-${rule.severity}`}>
          <i class='icon-monitor icon-mc-alarm-abnormal' />
          {t(severityNames[rule.severity])}
        </span>
      </div>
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
            {!rule.dispatch && [tags, severity]}
          </div>
        </div>
      );
    /** 通知升级配置，未配置通知或升级时可能不存在 */
    const upgrade = rule.notice?.upgrade;
    /**
     * 将告警组标识映射为展示名称
     * @param {number[]} ids - 告警组标识列表
     * @returns {(number | string)[]} 按原顺序返回名称，未匹配时回退为原始标识
     */
    const teamNames = (ids: number[]) => ids.map(id => store.teams.get(id) ?? id);
    const tags = label('追加标签', rule.tags.map(tagText));
    const severity = !!rule.severity && (
      <div class='ag-summary-line'>
        <span class='ag-summary-label'>{t('等级调整')}</span>
        <span class={`ag-summary-severity level-${rule.severity}`}>
          <i
            class={[
              'icon-monitor',
              'ag-summary-severity-icon',
              rule.severity === 1 ? 'icon-ERROR' : 'icon-mc-alarm-abnormal',
            ]}
            aria-hidden='true'
          />
          {t(severityNames[rule.severity])}
        </span>
      </div>
    );
    return (
      <div class={['ag-summary', { 'is-compact': this.compact }]}>
        {rule.unsupported && <span class='ag-summary-warning'>{t('规则含有暂不支持的动作')}</span>}
        {rule.dispatch &&
          group('dispatch', [
            label('告警组', teamNames(rule.teams)),
            rule.notice && !rule.notice.enabled && label('告警通知', [t('已停用')]),
            rule.process &&
              label('流程套餐', [
                (store.processes.get(rule.process.id) ?? rule.process.id) +
                  (rule.process.enabled ? '' : t('（已停用）')),
              ]),
            tags,
            rule.notice?.enabled &&
              upgrade?.enabled &&
              label(
                '通知升级',
                teamNames(upgrade.teams),
                t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: upgrade.interval })
              ),
            severity,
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
