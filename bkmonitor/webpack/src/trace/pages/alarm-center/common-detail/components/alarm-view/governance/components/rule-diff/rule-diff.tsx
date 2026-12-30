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

import { Button, Dialog } from 'bkui-vue';
import { bkZIndexManager } from 'bkui-vue/lib/shared';
import { useI18n } from 'vue-i18n';

import { scopeLabels } from '../action-result/action-result';
import Conditions from '../conditions/conditions';
import { useDetailGovernance } from '../../hooks/use-governance';
import { diffRule } from '../../utils/snapshot';
import { summaryFields } from '@/pages/alarm-governance/components/summary-fields';
import { tagText } from '@/pages/alarm-governance/transform';
import { modeNames, severityIcons, severityNames } from '@/pages/alarm-governance/utils/rules';

import type { RuleRow } from '../../utils/model';
import type { Condition, Mode, NoiseScope, Rule, RuleGroup, Upgrade } from '@/pages/alarm-governance/typings';

import './rule-diff.scss';
import '../../styles/shared.scss';

interface ConfigRow {
  changed: boolean;
  key: string;
  label: string;
  nowCell: JSX.Element;
  thenCell: JSX.Element;
}

export default defineComponent({
  name: 'GovernanceRuleDiffDialog',
  props: {
    row: { type: Object as PropType<RuleRow>, required: true },
    rule: { type: Object as PropType<Rule>, required: true },
    group: { type: Object as PropType<RuleGroup>, required: true },
    /** 当前差异弹窗入口对应的处理方式，仅展示该处理方式相关配置 */
    mode: { type: String as PropType<Mode>, required: true },
  },
  emits: { close: () => true },
  setup() {
    const { t } = useI18n();
    const { names } = useDetailGovernance();
    // 弹窗随打开挂载，挂载时同步取一次层级：高于已打开的详情侧栏，且遮罩首帧即有层级，避免 isShow 初始为 true 时遮罩层级滞后导致的闪烁
    const zIndex = bkZIndexManager.getModalNextIndex();
    return { t, names, zIndex };
  },
  render() {
    const { t, names, mode } = this;
    const diff = diffRule(this.row.snapshot, this.rule, this.row.hit, this.group);
    const { teamNames } = summaryFields(t, names);

    const dash = () => <span class='adg-muted'>--</span>;
    const plain = (value?: number | string) => (value === undefined || value === '' ? dash() : <span>{value}</span>);
    const tags = (values?: (number | string)[]) =>
      values?.length ? (
        <div class='adg-diff-tags'>
          {values.map(value => (
            <span
              key={value}
              class='adg-diff-tag'
            >
              {value}
            </span>
          ))}
        </div>
      ) : (
        dash()
      );
    const teamTags = (ids?: number[]) => tags(ids ? teamNames(ids) : undefined);
    const role = (value?: string) => {
      const label = value === 'follower' ? '关注组' : value ? '负责人告警组' : '';
      return label ? <span>{t(label)}</span> : dash();
    };
    const conditions = (value?: Condition[]) => {
      if (value === undefined) return <span class='adg-muted'>{t('匹配条件不可用')}</span>;
      if (!value.length) return dash();
      return <Conditions rule={{ conditions: value }} />;
    };
    const modeCell = (value?: Mode[]) => plain(value?.includes(mode) ? t(modeNames[mode]) : undefined);
    const enabled = (value?: boolean) => (value === undefined ? dash() : <span>{t(value ? '已启用' : '已停用')}</span>);
    const process = (value?: { enabled: boolean; id: number }) => {
      if (!value) return dash();
      const name = (names.processes.get(value.id) ?? value.id) + (value.enabled ? '' : t('（已停用）'));
      return tags([name]);
    };
    const upgrade = (value?: Upgrade) => {
      if (!value) return dash();
      return (
        <div class='adg-diff-upgrade'>
          <span>{t('告警时长超过 {minutes} 分钟，逐个通知', { minutes: value.interval })}</span>
          {teamNames(value.teams).map(name => (
            <span
              key={name}
              class='adg-diff-tag'
            >
              {name}
            </span>
          ))}
        </div>
      );
    };
    const severity = (value?: number) => {
      if (value === undefined) return dash();
      if (!value) return <span>{t('不调整')}</span>;
      return (
        <span class={`ag-summary-severity level-${value}`}>
          <i
            class={['icon-monitor', 'ag-summary-severity-icon', severityIcons[value] ?? 'icon-mc-alarm-abnormal']}
            aria-hidden='true'
          />
          {severityNames[value] ? t(severityNames[value]) : value}
        </span>
      );
    };
    const noiseScopes = (value?: NoiseScope[]) => {
      if (value === undefined) return dash();
      if (!value.length) return <span class='adg-muted'>{t('降噪范围未知')}</span>;
      return tags(value.map(scope => t(scopeLabels[scope])));
    };
    const remark = (value?: string) => (value ? tags([value]) : dash());
    const legacyTeams = (value?: number[]) => {
      if (value === undefined) return dash();
      if (!value.length) return <span class='adg-muted'>{t('未指定告警组')}</span>;
      return teamTags(value);
    };

    const config: ConfigRow[] = [];
    const add = (key: string, label: string, thenCell: JSX.Element, nowCell: JSX.Element, changed: boolean) => {
      config.push({ key, label, thenCell, nowCell, changed });
    };
    const thenAI = diff.thenRule?.ai;
    const nowAI = diff.nowRule.ai;
    if (mode === 'dispatch' && diff.dispatch.active) {
      const noticeVisible =
        diff.dispatch.notice.changed || diff.dispatch.notice.before === false || diff.dispatch.notice.after === false;
      const tagsVisible =
        diff.dispatch.active ||
        diff.dispatch.tags.changed ||
        !!diff.dispatch.tags.before?.length ||
        !!diff.dispatch.tags.after?.length;
      const severityVisible =
        diff.dispatch.active ||
        diff.dispatch.severity.changed ||
        !!diff.dispatch.severity.before ||
        !!diff.dispatch.severity.after;
      add(
        'teams',
        t('告警组'),
        teamTags(diff.dispatch.teams.before),
        teamTags(diff.dispatch.teams.after),
        diff.dispatch.teams.changed
      );
      if (diff.dispatch.userType.changed) {
        add('userType', t('告警组角色'), role(diff.dispatch.userType.before), role(diff.dispatch.userType.after), true);
      }
      if (noticeVisible) {
        add(
          'notice',
          t('告警通知'),
          enabled(diff.dispatch.notice.before),
          enabled(diff.dispatch.notice.after),
          diff.dispatch.notice.changed
        );
      }
      add(
        'process',
        t('流程套餐'),
        process(diff.dispatch.process.before),
        process(diff.dispatch.process.after),
        diff.dispatch.process.changed
      );
      if (tagsVisible) {
        add(
          'tags',
          t('追加标签'),
          tags(diff.dispatch.tags.before?.map(tagText)),
          tags(diff.dispatch.tags.after?.map(tagText)),
          diff.dispatch.tags.changed
        );
      }
      add(
        'upgrade',
        t('通知升级'),
        upgrade(diff.dispatch.upgrade.before),
        upgrade(diff.dispatch.upgrade.after),
        diff.dispatch.upgrade.changed
      );
      if (severityVisible) {
        add(
          'severity',
          t('等级调整'),
          severity(diff.dispatch.severity.before),
          severity(diff.dispatch.severity.after),
          diff.dispatch.severity.changed
        );
      }
    } else if (mode === 'ai' && diff.ai.active) {
      if ((thenAI && !thenAI.legacy) || (nowAI && !nowAI.legacy)) {
        add(
          'alertChatIds',
          t('告警分析通知给'),
          tags(diff.ai.alertChatIds.before),
          tags(diff.ai.alertChatIds.after),
          diff.ai.alertChatIds.changed
        );
        add(
          'incidentChatIds',
          t('故障分析通知给'),
          tags(diff.ai.incidentChatIds.before),
          tags(diff.ai.incidentChatIds.after),
          diff.ai.incidentChatIds.changed
        );
      }
      if (diff.ai.legacyTeams.before !== undefined || diff.ai.legacyTeams.after !== undefined) {
        add(
          'legacyTeams',
          t('历史告警组配置'),
          legacyTeams(diff.ai.legacyTeams.before),
          legacyTeams(diff.ai.legacyTeams.after),
          diff.ai.legacyTeams.changed
        );
      }
    } else if (mode === 'noise' && diff.noise.active) {
      add(
        'noiseScopes',
        t('降噪范围'),
        noiseScopes(diff.noise.scopes.before),
        noiseScopes(diff.noise.scopes.after),
        diff.noise.scopes.changed
      );
      add(
        'remark',
        t('备注'),
        remark(diff.noise.remark.before),
        remark(diff.noise.remark.after),
        diff.noise.remark.changed
      );
    }

    const cells: JSX.Element[] = [];
    const mainRow = (
      key: string,
      label: string,
      thenCell: JSX.Element,
      nowCell: JSX.Element,
      changed: boolean,
      last = false
    ) => {
      cells.push(
        <div
          key={`${key}-field`}
          class={['adg-diff-cell', 'adg-diff-field', 'adg-diff-field-name', { 'is-changed': changed, 'is-last': last }]}
        >
          {label}
        </div>,
        <div
          key={`${key}-then`}
          class={['adg-diff-cell', 'adg-diff-then', { 'is-changed': changed, 'is-last': last }]}
        >
          {thenCell}
        </div>,
        <div
          key={`${key}-now`}
          class={['adg-diff-cell', 'adg-diff-now', { 'is-changed': changed, 'is-last': last }]}
        >
          {nowCell}
        </div>
      );
    };

    const hasConfig = config.length > 0;
    cells.push(
      <div
        key='header-field'
        class='adg-diff-cell adg-diff-field adg-diff-field-name adg-diff-header'
      >
        {t('字段')}
      </div>,
      <div
        key='header-then'
        class='adg-diff-cell adg-diff-then adg-diff-header'
      >
        {t('匹配时配置')}
      </div>,
      <div
        key='header-now'
        class='adg-diff-cell adg-diff-now adg-diff-header'
      >
        {t('当前配置')}
      </div>
    );
    mainRow(
      'groupName',
      t('规则组名称'),
      plain(diff.groupName.before),
      plain(diff.groupName.after),
      diff.groupName.changed
    );
    mainRow(
      'priority',
      t('规则组优先级'),
      plain(diff.priority.before),
      plain(diff.priority.after),
      diff.priority.changed
    );
    mainRow(
      'enabled',
      t('规则启停状态'),
      enabled(diff.enabled.before),
      enabled(diff.enabled.after),
      diff.enabled.changed
    );
    mainRow(
      'conditions',
      t('匹配条件'),
      conditions(diff.conditions.before),
      conditions(diff.conditions.after),
      diff.conditions.changed
    );
    const thenModes = diff.modes.before;
    const nowModes = diff.modes.after;
    const thenHasMode = !!thenModes?.includes(mode);
    const nowHasMode = !!nowModes?.includes(mode);
    const modeChanged = thenModes !== undefined && thenHasMode !== nowHasMode;
    mainRow('modes', t('处理方式'), modeCell(thenModes), modeCell(nowModes), modeChanged, !hasConfig);
    const hasChange =
      diff.groupName.changed ||
      diff.priority.changed ||
      diff.enabled.changed ||
      diff.conditions.changed ||
      modeChanged ||
      config.some(item => item.changed);
    // 弹窗仅由变更入口打开；若当前处理方式与公共字段均无变化，提示其他处理方式配置有变更。
    const showOtherChangeHint = !hasChange;
    if (hasConfig) {
      cells.push(
        <div
          key='config-label'
          style={{ gridRow: `span ${config.length}` }}
          class='adg-diff-cell adg-diff-config-label'
        >
          {t('处理配置')}
        </div>
      );
      config.forEach((item, index) => {
        const last = index === config.length - 1;
        cells.push(
          <div
            key={`config-${item.key}-field`}
            class={[
              'adg-diff-cell',
              'adg-diff-config-field',
              'adg-diff-field-name',
              { 'is-changed': item.changed, 'is-last': last },
            ]}
          >
            {item.label}
          </div>,
          <div
            key={`config-${item.key}-then`}
            class={['adg-diff-cell', 'adg-diff-then', { 'is-changed': item.changed, 'is-last': last }]}
          >
            {item.thenCell}
          </div>,
          <div
            key={`config-${item.key}-now`}
            class={['adg-diff-cell', 'adg-diff-now', { 'is-changed': item.changed, 'is-last': last }]}
          >
            {item.nowCell}
          </div>
        );
      });
    }

    return (
      <Dialog
        width={1200}
        class='adg-diff-dialog'
        headerAlign='left'
        isShow={true}
        title={t('查看差异')}
        zIndex={this.zIndex}
        onUpdate:isShow={(show: boolean) => {
          if (!show) this.$emit('close');
        }}
      >
        {{
          default: () => (
            <div class='adg-diff'>
              {showOtherChangeHint && (
                <div
                  class='adg-diff-note'
                  role='status'
                >
                  {t('当前处理方式配置未变更，规则其他配置有变化')}
                </div>
              )}
              <div class='adg-diff-table'>{cells}</div>
            </div>
          ),
          footer: () => (
            <div class='adg-diff-footer'>
              <Button onClick={() => this.$emit('close')}>{t('关闭')}</Button>
            </div>
          ),
        }}
      </Dialog>
    );
  },
});
