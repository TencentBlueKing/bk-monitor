/* eslint-disable vue/one-component-per-file */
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

import { Button, Checkbox, Input, Select, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { emptyAnalysis } from '../transform';
import { type RuleErrors, modeNames, modes, severityNames, toggleMode } from '../utils/rules';
import RuleConditions from './rule-conditions';
import RuleTagInput from './rule-tag-input';
import { selectPopoverOptions, selectSlots } from './select-options';
import ValidationField from './validation-field';

import type { BatchKey, Candidate, Rule, Upgrade } from '../typings';
import type { NoiseScope } from '../typings/api';

export const ModePicker = defineComponent({
  name: 'GovernanceModePicker',
  props: { rule: { type: Object as PropType<Rule>, required: true } },
  emits: { change: (_row: Rule) => true },
  setup() {
    const { t } = useI18n();
    return { t };
  },
  render() {
    return (
      <div class='ag-mode-picker'>
        {modes.map(mode => (
          <Checkbox
            key={mode}
            modelValue={!!this.rule[mode]}
            onChange={v => this.$emit('change', toggleMode(this.rule, mode, !!v))}
          >
            {this.t(modeNames[mode])}
            {mode === 'noise' && <span class='ag-hint'>{this.t('与其他处理方式互斥')}</span>}
          </Checkbox>
        ))}
      </div>
    );
  },
});

export const NoiseFields = defineComponent({
  name: 'GovernanceNoiseFields',
  props: {
    rule: { type: Object as PropType<Rule>, required: true },
    errors: { type: Object as PropType<RuleErrors>, default: () => ({}) },
  },
  emits: { change: (_row: Rule) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    function setScopes(scope: NoiseScope, active: boolean) {
      const { noise } = props.rule;
      const scopes = active ? [...noise.scopes, scope] : noise.scopes.filter(key => key !== scope);
      if (!scopes.length) return;
      emit('change', { ...props.rule, noise: { ...noise, scopes } });
    }
    return { t, setScopes };
  },
  render() {
    const { rule, t } = this;
    const retained = rule.noise.scopes.length === 1 ? rule.noise.scopes[0] : undefined;
    return (
      <div class='ag-noise'>
        <ValidationField message={this.errors.scopes}>
          <div class='ag-scopes'>
            <Checkbox
              disabled={retained === 'dispatch'}
              modelValue={rule.noise.scopes.includes('dispatch')}
              onChange={v => this.setScopes('dispatch', v)}
            >
              {t('不执行告警分派')}
            </Checkbox>
            <Checkbox
              disabled={retained === 'ai'}
              modelValue={rule.noise.scopes.includes('ai')}
              onChange={v => this.setScopes('ai', v)}
            >
              {t('不执行 AI 分析')}
            </Checkbox>
          </div>
        </ValidationField>
        {retained && <span class='ag-hint'>{t('请至少选择一个降噪方向')}</span>}
        <label>{t('降噪备注')}</label>
        <ValidationField message={this.errors.remark}>
          <Input
            modelValue={rule.noise.remark}
            placeholder={t('选填，说明标记为噪声的原因')}
            rows={2}
            type='textarea'
            onUpdate:modelValue={v => this.$emit('change', { ...rule, noise: { ...rule.noise, remark: String(v) } })}
          />
        </ValidationField>
      </div>
    );
  },
});

export default defineComponent({
  name: 'GovernanceRuleFields',
  props: {
    rule: { type: Object as PropType<Rule>, required: true },
    field: { type: String as PropType<BatchKey>, required: true },
    errors: { type: Object as PropType<RuleErrors>, default: () => ({}) },
    batch: Boolean,
  },
  emits: { change: (_row: Rule) => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    const patch = (data: Partial<Rule>) => emit('change', { ...props.rule, ...data });
    // 仅首次开启时使用默认间隔，重新开启要保留已配置的间隔和通知顺序。
    const setUpgrade = (data: Partial<Upgrade>) =>
      patch({
        notice: {
          enabled: true,
          upgrade: { enabled: true, teams: [], interval: 30, ...props.rule.notice?.upgrade, ...data },
        },
      });
    return { t, store, patch, setUpgrade };
  },
  render() {
    const { t, rule, store, patch, setUpgrade, batch, errors } = this;
    const label = (text: string, required = false) => <label class={{ 'is-required': required }}>{t(text)}</label>;
    const select = (
      options: Candidate[],
      ids: number[],
      onChange: (ids: number[]) => void,
      disabled: number[] = []
    ) => {
      // 候选可能因权限或加载失败而不完整。补回规则已有的 ID，避免编辑其他字段时误清空告警组。
      const missing = ids.filter(id => !options.some(item => item.id === id));
      return (
        <Select
          v-slots={selectSlots}
          disabled={!store.access.teams}
          modelValue={ids}
          placeholder={store.access.teams ? t('请选择') : t('无告警组查看权限')}
          popoverOptions={selectPopoverOptions}
          filterable
          multiple
          onUpdate:modelValue={value => onChange(value ?? [])}
        >
          {[...options, ...missing.map(id => ({ id, name: String(id) }))].map(item => (
            <Select.Option
              id={item.id}
              key={item.id}
              disabled={disabled.includes(item.id)}
              name={item.name}
            />
          ))}
        </Select>
      );
    };
    const tags = (values: string[], placeholder: string, update: (v: string[]) => void) => (
      <RuleTagInput
        placeholder={placeholder}
        value={values}
        onChange={update}
      />
    );
    const renderField = () => {
      switch (this.field) {
        case 'conditions':
          return (
            <>
              {label('匹配规则', true)}
              <ValidationField message={errors.conditions}>
                <RuleConditions
                  value={rule.conditions}
                  editable
                  onChange={conditions => patch({ conditions })}
                />
              </ValidationField>
              {batch && <div class='ag-warn'>{t('此操作会整套替换选中规则的匹配条件')}</div>}
            </>
          );
        case 'enabled':
          return (
            <>
              {label('状态')}
              <ValidationField
                class='ag-switch-field'
                message={errors.enabled}
              >
                <Switcher
                  modelValue={rule.enabled}
                  theme='primary'
                  onChange={enabled => patch({ enabled })}
                />
              </ValidationField>
            </>
          );
        case 'teams':
          return (
            <>
              {label('告警组', true)}
              <ValidationField message={errors.teams}>
                {select(store.lookups.teams, rule.teams, teams => patch({ teams }))}
              </ValidationField>
              {!batch && !rule.notice?.enabled && (
                <Checkbox
                  modelValue={false}
                  onChange={() => patch({ notice: { ...rule.notice, enabled: true } })}
                >
                  {t('启用告警通知')}
                </Checkbox>
              )}
            </>
          );
        case 'process':
          return (
            <>
              {label('流程套餐')}
              <ValidationField message={errors.process}>
                <Select
                  v-slots={selectSlots}
                  modelValue={rule.process?.id}
                  popoverOptions={selectPopoverOptions}
                  clearable
                  filterable
                  onUpdate:modelValue={id => patch({ process: id ? { id, enabled: true } : undefined })}
                >
                  {store.lookups.processes.map(item => (
                    <Select.Option
                      id={item.id}
                      key={item.id}
                      disabled={item.disabled}
                      name={item.name}
                    />
                  ))}
                  {rule.process && !store.processes.has(rule.process.id) && (
                    <Select.Option
                      id={rule.process.id}
                      name={String(rule.process.id)}
                    />
                  )}
                </Select>
              </ValidationField>
              {rule.process && (
                <Checkbox
                  modelValue={rule.process.enabled}
                  onChange={enabled => patch({ process: { ...rule.process, enabled } })}
                >
                  {t('启用流程')}
                </Checkbox>
              )}
            </>
          );
        case 'tags':
          return (
            <>
              {label('追加标签')}
              <ValidationField message={errors.tags}>
                {tags(rule.tags, t('按回车添加，格式为 key:value'), values => patch({ tags: values }))}
              </ValidationField>
            </>
          );
        case 'upgrade': {
          const upgrade = rule.notice?.upgrade;
          const active = rule.notice?.enabled && upgrade?.enabled;
          const switchError = [batch && errors.modes, !active && errors.upgradeInterval, !active && errors.upgradeTeams]
            .filter(Boolean)
            .join(' · ');
          return (
            <>
              <ValidationField message={switchError}>
                <Checkbox
                  disabled={!rule.notice?.enabled}
                  modelValue={!!upgrade?.enabled}
                  onChange={enabled => setUpgrade({ enabled })}
                >
                  {t('通知升级')}
                </Checkbox>
              </ValidationField>
              {active && (
                <div class='ag-indented'>
                  <div class='ag-upgrade'>
                    {t('当告警时长持续超过')}
                    <ValidationField message={errors.upgradeInterval}>
                      <Input
                        min={1}
                        modelValue={upgrade.interval}
                        type='number'
                        onUpdate:modelValue={value => setUpgrade({ interval: Number(value) })}
                      />
                    </ValidationField>
                    {t('分钟，按以下顺序逐个通知')}
                  </div>
                  <ValidationField message={errors.upgradeTeams}>
                    {select(store.lookups.teams, upgrade.teams, teams => setUpgrade({ teams }), rule.teams)}
                  </ValidationField>
                </div>
              )}
            </>
          );
        }
        case 'severity':
          return (
            <ValidationField
              class='ag-severity-field'
              message={errors.severity}
            >
              <Checkbox
                modelValue={!!rule.severity}
                onChange={active => patch({ severity: active ? 1 : 0 })}
              >
                {t('等级调整')}
              </Checkbox>
              {!!rule.severity && (
                <div class='ag-severity-options ag-indented'>
                  {[1, 2, 3].map(level => (
                    <button
                      key={level}
                      class={{ selected: level === rule.severity }}
                      type='button'
                      onClick={() => patch({ severity: level })}
                    >
                      <span class={`ag-severity level-${level}`}>
                        <i class='icon-monitor icon-mc-alarm-abnormal' />
                        {t(severityNames[level])}
                      </span>
                    </button>
                  ))}
                </div>
              )}
            </ValidationField>
          );
        case 'ai':
          return (
            <>
              {batch && (
                <ValidationField
                  message={rule.ai ? errors.modes : errors.modes || errors.alertChatIds || errors.incidentChatIds}
                >
                  <Checkbox
                    modelValue={!!rule.ai}
                    onChange={active => patch({ ai: active ? emptyAnalysis() : undefined })}
                  >
                    {t('开启 AI 分析')}
                  </Checkbox>
                </ValidationField>
              )}
              {rule.ai && (
                <div class='ag-ai-fields'>
                  <div class='ag-ai-tip'>
                    {t('可前往 BKFARA 配置业务的智能体、Skills、知识库和代码库，提升分析效果。')}
                    {store.source?.resourceUrl ? (
                      <a
                        href={store.source.resourceUrl}
                        rel='noopener noreferrer'
                        target='_blank'
                      >
                        {t('前往资源管理')}
                      </a>
                    ) : (
                      <span v-tippy={{ content: t('未配置 BKFARA 资源管理地址'), theme: 'dark' }}>
                        <Button
                          disabled
                          text
                        >
                          {t('前往资源管理')}
                        </Button>
                      </span>
                    )}
                  </div>
                  {rule.ai.legacy ? (
                    <ValidationField message={errors.legacy || errors.alertChatIds || errors.incidentChatIds}>
                      <div class='ag-legacy'>
                        {t('历史告警组配置')}
                        <Button
                          theme='primary'
                          text
                          onClick={() => patch({ ai: emptyAnalysis() })}
                        >
                          {t('重新配置')}
                        </Button>
                      </div>
                    </ValidationField>
                  ) : (
                    <>
                      {label('告警分析通知给', true)}
                      <ValidationField message={errors.alertChatIds}>
                        {tags(rule.ai.alertChatIds, t('请输入企微群 ID，按回车添加'), alertChatIds =>
                          patch({ ai: { ...rule.ai, alertChatIds } })
                        )}
                      </ValidationField>
                      {label('故障分析通知给', true)}
                      <ValidationField message={errors.incidentChatIds}>
                        {tags(rule.ai.incidentChatIds, t('请输入企微群 ID，按回车添加'), incidentChatIds =>
                          patch({ ai: { ...rule.ai, incidentChatIds } })
                        )}
                      </ValidationField>
                    </>
                  )}
                </div>
              )}
            </>
          );
      }
    };
    return <div class={['ag-field', `ag-field-${this.field}`]}>{renderField()}</div>;
  },
});
