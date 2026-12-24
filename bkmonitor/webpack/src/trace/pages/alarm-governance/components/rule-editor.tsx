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
import { type PropType, computed, defineComponent, nextTick, shallowRef, useTemplateRef, watch } from 'vue';

import { Button, Select, Sideslider } from 'bkui-vue';
import { cloneDeep } from 'lodash';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { modeList, modeNames, modes, retainFieldErrors, ruleErrors } from '../utils/rules';
import PriorityBadge from './priority-badge';
import RuleFields, { ModePicker, NoiseFields } from './rule-fields';
import { selectPopoverOptions, selectSlots } from './select-options';
import ValidationField, { focusFirstError } from './validation-field';

import type { BatchKey, Mode, Rule, RuleErrors } from '../typings';

import './rule-editor.scss';

/** 告警分派处理方式下按顺序渲染的字段键 */
const fields: BatchKey[] = ['teams', 'process', 'tags', 'upgrade', 'severity'];
/** 各处理方式配置区的校验字段，用于归集隐藏区错误并判断出错配置区 */
const sectionFields: Record<Mode, (keyof RuleErrors)[]> = {
  dispatch: ['teams', 'process', 'tags', 'upgradeInterval', 'upgradeTeams', 'severity'],
  ai: ['analysis', 'legacy', 'alertChatIds', 'incidentChatIds'],
  noise: ['scopes', 'remark'],
};

export default defineComponent({
  name: 'GovernanceRuleEditor',
  props: {
    /** 编辑起始的规则数据，抽屉内会深拷贝为副本 */
    initial: { type: Object as PropType<Rule>, required: true },
    /** 是否仅编辑处理方式，隐藏规则组、匹配条件与状态字段 */
    actionsOnly: Boolean,
    /** 是否初始即启用本地校验并展示错误 */
    showErrors: Boolean,
    /** 服务端返回的字段级校验错误 */
    fieldErrors: Object as PropType<RuleErrors>,
    /** 是否处于提交等忙碌状态，为真时禁止关闭抽屉与取消 */
    busy: Boolean,
    /** 请求级错误提示，展示在抽屉顶部横幅 */
    requestError: String,
  },
  emits: {
    /** 携带编辑后的规则副本 */
    save: (_row: Rule) => true,
    /** 表示取消 */
    cancel: () => true,
    /** 表示副本已修改 */
    edit: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 治理状态仓库：提供规则组、可编辑性判断与候选项加载状态 */
    const store = useGovernanceStore();
    /** 抽屉内编辑的规则深拷贝副本 */
    const row = shallowRef(cloneDeep(props.initial));
    /** 表单滚动容器引用，用于定位首个错误提示 */
    const form = useTemplateRef<HTMLElement>('form');
    /** 是否已启用校验：初始取 showErrors，提交后置为 true */
    const submitted = shallowRef(props.showErrors);
    /** 服务端返回的字段级校验错误，字段修改后仅保留仍适用的项 */
    const remote = shallowRef<RuleErrors>(props.fieldErrors);
    /** 启用校验后按当前副本计算的本地校验错误，含规则组可编辑性 */
    const local = computed<RuleErrors>(() => {
      if (!submitted.value) return {};
      const issues = ruleErrors(row.value, t, props.actionsOnly ? 'actions' : 'rule');
      if (!props.actionsOnly && !store.editable(store.groupMap.get(row.value.groupId))) {
        issues.groupId = t('请选择可编辑的规则组');
      }
      return issues;
    });
    /** 存量规则可保留独立属性，继续编辑这些属性时不需要开启普通分派。 */
    const standaloneAttributes = computed(
      () =>
        !!props.initial.id &&
        !props.initial.dispatch &&
        !row.value.dispatch &&
        !row.value.noise &&
        !!(props.initial.tags.length || props.initial.severity)
    );
    /** 合并远端与本地错误（本地优先），并把禁用配置区的原因归集到处理方式入口 */
    const errors = computed(() => {
      const messages = { ...remote.value, ...local.value };
      // 历史配置可能仍带有已停用动作的参数。没有对应面板时，把原因放在可重新开启该动作的入口。
      for (const mode of modes) {
        if (row.value[mode]) continue;
        const hidden = sectionFields[mode]
          .filter(key => !standaloneAttributes.value || (key !== 'tags' && key !== 'severity'))
          .map(key => messages[key])
          .filter(Boolean);
        if (hidden.length) {
          messages.modes = [messages.modes, t(modeNames[mode]), ...hidden].filter(Boolean).join(' · ');
        }
      }
      return messages;
    });
    /** 当前处于折叠状态的处理方式列表 */
    const collapsed = shallowRef<Mode[]>([]);
    /** 当前用户可编辑的规则组候选 */
    const groups = computed(() => store.data.groups.filter(group => store.editable(group)));
    /**
     * 以新副本替换当前编辑的规则
     * @description 不修改原对象；保留仍适用的远端字段错误，并派发 edit 通知副本已修改
     * @param {Rule} value - 字段变更后的新规则副本
     */
    const patch = (value: Rule) => {
      if (remote.value) remote.value = retainFieldErrors(remote.value, row.value, value);
      row.value = value;
      emit('edit');
    };
    /**
     * 展开出错的折叠配置区并聚焦首个错误提示
     * @description 折叠时字段已卸载，需等待控件重新挂载后再聚焦
     */
    function reveal() {
      // 折叠时字段会卸载，先展开出错的配置区，等控件重新挂载后再聚焦提示。
      collapsed.value = collapsed.value.filter(mode => !sectionFields[mode].some(key => errors.value[key]));
      void nextTick(() => focusFirstError(form.value));
    }
    watch(
      () => props.fieldErrors,
      value => {
        remote.value = value;
        if (value) reveal();
      }
    );
    /**
     * 提交当前编辑副本
     * @description 先置已提交标记启用本地校验；有错误时展开并聚焦，否则派发副本深拷贝
     */
    function submit() {
      submitted.value = true;
      if (Object.keys(local.value).length) return reveal();
      const saved = cloneDeep(row.value);
      if (saved.noise) delete saved.noise.previous;
      emit('save', saved);
    }
    return { store, t, row, errors, groups, collapsed, patch, submit, standaloneAttributes };
  },
  render() {
    const { t, row, store, patch, errors } = this;
    /** 当前所属规则组的优先级，用于选择器前缀徽标 */
    const priority = store.groupMap.get(row.groupId)?.priority;
    /**
     * 渲染指定通用字段的编辑项
     * @param {BatchKey} field - 待渲染的字段键
     * @returns {VNode} 绑定当前副本与错误状态的字段控件
     */
    const actionField = (field: BatchKey) => (
      <RuleFields
        key={field}
        errors={errors}
        field={field}
        rule={row}
        onChange={patch}
      />
    );
    /**
     * 渲染单个处理方式的折叠配置区
     * @description 按处理方式选择通用字段列表或专用配置组件，折叠时卸载内部控件
     * @param {Mode} mode - 处理方式标识
     * @returns {VNode} 可折叠的配置区
     */
    const block = (mode: Mode) => {
      /** 当前配置区是否处于折叠状态 */
      const closed = this.collapsed.includes(mode);
      return (
        <section
          key={mode}
          class='ag-action-block'
        >
          <button
            class='ag-action-title'
            aria-expanded={!closed}
            type='button'
            onClick={() => {
              this.collapsed = closed ? this.collapsed.filter(key => key !== mode) : [...this.collapsed, mode];
            }}
          >
            <i class={['icon-monitor', closed ? 'icon-mc-arrow-right' : 'icon-mc-arrow-down']} />
            {t(modeNames[mode])} - {t('配置')}
          </button>
          {!closed && (
            <div class='ag-action-content'>
              {mode === 'dispatch' ? (
                fields.map(actionField)
              ) : mode === 'ai' ? (
                actionField('ai')
              ) : (
                <NoiseFields
                  errors={errors}
                  rule={row}
                  onChange={patch}
                />
              )}
            </div>
          )}
        </section>
      );
    };
    return (
      <Sideslider
        width='min(640px, 100vw)'
        class='ag-rule-editor'
        beforeClose={() => !this.busy}
        escClose={false}
        isShow={true}
        quickClose={false}
        title={this.actionsOnly ? t('配置处理方式') : row.id ? t('编辑规则') : t('新增规则')}
        transfer={false}
        onClosed={() => this.$emit('cancel')}
      >
        {{
          /** 渲染抽屉主体，按 actionsOnly 决定字段展示范围并列出处理方式配置区 */
          default: () => (
            <div class='ag-drawer-body'>
              {this.requestError && (
                <div
                  class='ag-editor-request-error'
                  role='alert'
                >
                  {this.requestError}
                </div>
              )}
              <div
                ref='form'
                class='ag-drawer-scroll'
              >
                {!this.actionsOnly && (
                  <>
                    <div class='ag-editor-field'>
                      <label class='ag-editor-required-label'>{t('所属规则组')}</label>
                      <ValidationField message={errors.groupId}>
                        <Select
                          v-slots={{
                            ...selectSlots,
                            prefix:
                              priority != null
                                ? () => (
                                    <PriorityBadge
                                      value={priority}
                                      variant='folder'
                                    />
                                  )
                                : undefined,
                          }}
                          clearable={false}
                          disabled={!!row.id}
                          modelValue={row.groupId}
                          popoverOptions={selectPopoverOptions}
                          filterable
                          onUpdate:modelValue={groupId => patch({ ...row, groupId })}
                        >
                          {this.groups.map(group => (
                            <Select.Option
                              id={group.id}
                              key={group.id}
                              name={group.name}
                            />
                          ))}
                        </Select>
                      </ValidationField>
                    </div>
                    {actionField('conditions')}
                    {actionField('enabled')}
                  </>
                )}
                <div class='ag-editor-field'>
                  <label class='ag-editor-required-label'>{t('处理方式')}</label>
                  <ValidationField
                    class='ag-validation-inset'
                    message={errors.modes}
                  >
                    <ModePicker
                      origin={this.initial}
                      rule={row}
                      onChange={patch}
                    />
                  </ValidationField>
                </div>
                {store.lookupsLoading && <div role='status'>{t('加载中…')}</div>}
                {store.lookupError && (
                  <div class='ag-editor-lookup-error'>
                    {store.lookupError}
                    <Button
                      text
                      onClick={store.loadLookups}
                    >
                      {t('重试')}
                    </Button>
                  </div>
                )}
                {modeList(row).map(block)}
                {this.standaloneAttributes && (
                  <div class='ag-action-block'>
                    <div class='ag-action-content'>
                      {actionField('tags')}
                      {actionField('severity')}
                    </div>
                  </div>
                )}
              </div>
              <div class='ag-drawer-footer'>
                <Button
                  disabled={this.busy}
                  loading={this.busy}
                  theme='primary'
                  onClick={this.submit}
                >
                  {t('保存')}
                </Button>
                <Button
                  disabled={this.busy}
                  loading={this.busy}
                  onClick={() => this.$emit('cancel')}
                >
                  {t('取消')}
                </Button>
              </div>
            </div>
          ),
        }}
      </Sideslider>
    );
  },
});
