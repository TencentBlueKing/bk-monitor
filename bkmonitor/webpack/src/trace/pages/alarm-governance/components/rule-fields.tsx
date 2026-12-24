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
import { type PropType, defineComponent, shallowRef } from 'vue';

import { Button, Checkbox, Input, Select, Switcher } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { emptyAnalysis, parseTags, tagText } from '../transform';
import { modeNames, modes, severityIcons, severityNames, toggleMode } from '../utils/rules';
import RuleConditions from './rule-conditions';
import RuleTagInput from './rule-tag-input';
import { selectPopoverOptions, selectSlots } from './select-options';
import ValidationField from './validation-field';

import type { BatchKey, Candidate, Mode, NoiseScope, Rule, RuleErrors, Upgrade } from '../typings';

import './rule-fields.scss';

export const ModePicker = defineComponent({
  name: 'GovernanceModePicker',
  props: {
    /** 当前编辑的规则数据，各处理方式勾选状态取自 rule[mode] */
    rule: { type: Object as PropType<Rule>, required: true },
    /** 打开编辑时的规则快照，重新开启处理方式时据此恢复初始配置 */
    origin: Object as PropType<Rule>,
  },
  emits: {
    /** 携带切换处理方式后的规则 */
    change: (_row: Rule) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 本次编辑中最后一次被清除的降噪方向与备注，重新标噪时优先恢复 */
    const noise = shallowRef<Pick<NonNullable<Rule['noise']>, 'remark' | 'scopes'>>();
    /**
     * 切换处理方式并派发结果
     * @description 降噪配置被清除前记录当前方向与备注，重新标噪时覆盖 origin 中的降噪配置
     * @param {Mode} mode - 要切换的处理方式
     * @param {boolean} active - 是否启用该方式
     */
    function toggle(mode: Mode, active: boolean) {
      const { noise: current } = props.rule;
      if (current) noise.value = { scopes: [...current.scopes], remark: current.remark };
      const origin = noise.value ? { ...props.origin, noise: noise.value } : props.origin;
      emit('change', toggleMode(props.rule, mode, active, origin as Rule));
    }
    return { t, toggle };
  },
  render() {
    return (
      <div class='ag-mode-picker'>
        {modes.map(mode => (
          <Checkbox
            key={mode}
            modelValue={!!this.rule[mode]}
            onChange={v => this.toggle(mode, !!v)}
          >
            {this.t(modeNames[mode])}
            {mode === 'noise' && (
              <span class='ag-mode-hint'>
                <i
                  class='icon-monitor icon-hint ag-hint-icon'
                  aria-hidden='true'
                />
                {this.t('与其他处理方式互斥')}
              </span>
            )}
          </Checkbox>
        ))}
      </div>
    );
  },
});

export const NoiseFields = defineComponent({
  name: 'GovernanceNoiseFields',
  props: {
    /** 当前编辑的规则数据 */
    rule: { type: Object as PropType<Rule>, required: true },
    /** 字段级校验错误集合 */
    errors: { type: Object as PropType<RuleErrors>, default: () => ({}) },
  },
  emits: {
    /** 携带更新后的规则 */
    change: (_row: Rule) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /**
     * 增删降噪方向
     * @description 不允许清空到零个方向，否则忽略本次操作
     * @param {NoiseScope} scope - 待切换的降噪方向
     * @param {boolean} active - 是否勾选该方向：true 添加，false 移除
     */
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
    /** 仅剩一个降噪方向时记录该方向，用于禁用对应复选框防止取消 */
    const retained = rule.noise.scopes.length === 1 ? rule.noise.scopes[0] : undefined;
    return (
      <div class='ag-noise'>
        <ValidationField
          class='ag-validation-inset'
          message={this.errors.scopes}
        >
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
        {retained && <span class='ag-noise-scope-hint'>{t('请至少选择一个降噪方向')}</span>}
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
    /** 当前编辑的规则数据 */
    rule: { type: Object as PropType<Rule>, required: true },
    /** 需要渲染的字段键 */
    field: { type: String as PropType<BatchKey>, required: true },
    /** 字段级校验错误集合 */
    errors: { type: Object as PropType<RuleErrors>, default: () => ({}) },
    /** 是否处于批量编辑场景 */
    batch: Boolean,
  },
  emits: {
    /** 携带字段变更后的规则 */
    change: (_row: Rule) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 治理状态仓库：提供告警组与流程候选项、查看权限和数据来源 */
    const store = useGovernanceStore();
    /**
     * 合并字段片段并派发新规则
     * @description 不修改原规则对象，派发浅合并后的新对象
     * @param {Partial<Rule>} data - 待合并的字段片段
     */
    const patch = (data: Partial<Rule>) => emit('change', { ...props.rule, ...data });
    // 仅首次开启时使用默认间隔，重新开启要保留已配置的间隔和通知顺序。
    /**
     * 更新通知升级配置
     * @description 同时确保通知与升级开启，保留原有间隔与通知组顺序
     * @param {Partial<Upgrade>} data - 待合并的升级配置片段
     */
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
    /**
     * 渲染字段标签
     * @param {string} text - 标签文案键
     * @param {boolean} [required] - 是否标记为必填
     * @returns {VNode} 标签节点
     */
    const label = (text: string, required = false) => <label class={{ 'ag-field-required-label': required }}>{t(text)}</label>;
    /**
     * 渲染多选下拉框
     * @description 候选项不完整时补回规则已有标识，避免编辑其他字段时误清空；无告警组查看权限时禁用
     * @param {Candidate[]} options - 可选候选项列表
     * @param {number[]} ids - 当前已选标识列表
     * @param {(ids: number[]) => void} onChange - 选中项变更回调，接收新的标识列表
     * @param {number[]} [disabled] - 禁用选项的标识列表，默认不禁用
     * @returns {VNode} 多选下拉节点
     */
    const select = (
      options: Candidate[],
      ids: number[],
      onChange: (ids: number[]) => void,
      disabled: number[] = []
    ) => {
      // 候选可能因权限或加载失败而不完整。补回规则已有的 ID，避免编辑其他字段时误清空告警组。
      /** 候选项中缺失但规则已引用的标识 */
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
    /**
     * 渲染标签输入控件
     * @param {string[]} values - 当前标签值列表
     * @param {string} placeholder - 输入占位文案
     * @param {(v: string[]) => void} update - 标签变更回调，接收新的标签列表
     * @returns {VNode} 标签输入节点
     */
    const tags = (values: string[], placeholder: string, update: (v: string[]) => void) => (
      <RuleTagInput
        placeholder={placeholder}
        value={values}
        onChange={update}
      />
    );
    /**
     * 按字段键分发渲染对应表单项
     * @description 覆盖匹配条件、状态、告警组、流程套餐、标签、通知升级、等级调整与智能分析
     * @returns {VNode | undefined} 当前字段对应的表单内容，未匹配时返回 undefined
     */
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
              {batch && <div class='ag-field-batch-warning'>{t('此操作会整套替换选中规则的匹配条件')}</div>}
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
              {!batch && (
                <Checkbox
                  modelValue={!!rule.notice?.enabled}
                  onChange={enabled => patch({ notice: { ...rule.notice, enabled } })}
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
                {tags(rule.tags.map(tagText), t('按回车添加，格式为 key:value'), values =>
                  patch({ tags: parseTags(values, rule.tags) })
                )}
              </ValidationField>
            </>
          );
        case 'upgrade': {
          /** 当前规则的通知升级配置，未配置时为空 */
          const upgrade = rule.notice?.upgrade;
          /** 通知与升级是否同时开启，决定展开详细配置 */
          const active = rule.notice?.enabled && upgrade?.enabled;
          /** 非激活（折叠）或批量场景下归集到开关上的错误提示 */
          const switchError = [batch && errors.modes, !active && errors.upgradeInterval, !active && errors.upgradeTeams]
            .filter(Boolean)
            .join(' · ');
          return (
            <>
              <ValidationField
                class='ag-validation-inset'
                message={switchError}
              >
                <Checkbox
                  disabled={!rule.notice?.enabled}
                  modelValue={!!active}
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
              class='ag-severity-field ag-validation-inset'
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
                      <span class={`ag-severity-option level-${level}`}>
                        <i
                          class={['icon-monitor', 'ag-option-severity-icon', severityIcons[level]]}
                          aria-hidden='true'
                        />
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
                  class='ag-validation-inset'
                  message={
                    rule.ai ? errors.modes : errors.modes || errors.analysis || errors.alertChatIds || errors.incidentChatIds
                  }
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
                <ValidationField
                  class='ag-ai-fields ag-validation-inset'
                  message={errors.analysis}
                >
                  <div class='ag-ai-tip'>
                    <i
                      class='icon-monitor icon-hint ag-ai-tip-icon'
                      aria-hidden='true'
                    />
                    <span class='ag-ai-tip-text'>
                      {t('可前往 BKFARA 配置业务智能体、Skills、知识库和源码库。未配置业务智能体时，使用通用智能体分析。')}
                    </span>
                    {store.source?.resourceUrl ? (
                      <a
                        class='ag-ai-tip-action'
                        href={store.source.resourceUrl}
                        rel='noopener noreferrer'
                        target='_blank'
                      >
                        {t('前往资源管理')}
                      </a>
                    ) : (
                      <span
                        class='ag-ai-tip-action'
                        v-tippy={{ content: t('未配置 BKFARA 资源管理地址'), theme: 'dark' }}
                      >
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
                    <ValidationField
                      class='ag-validation-inset'
                      message={errors.legacy || errors.alertChatIds || errors.incidentChatIds}
                    >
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
                </ValidationField>
              )}
            </>
          );
      }
    };
    return <div class={['ag-field', `ag-field-${this.field}`]}>{renderField()}</div>;
  },
});
