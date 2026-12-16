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
import { type RuleErrors, modeList, modeNames, modes, retainFieldErrors, ruleErrors } from '../utils/rules';
import PriorityBadge from './priority-badge';
import RuleFields, { ModePicker, NoiseFields } from './rule-fields';
import { selectPopoverOptions, selectSlots } from './select-options';
import ValidationField, { focusFirstError } from './validation-field';

import type { BatchKey, Mode, Rule } from '../typings';

const fields: BatchKey[] = ['teams', 'process', 'tags', 'upgrade', 'severity'];
const sectionFields: Record<Mode, (keyof RuleErrors)[]> = {
  dispatch: ['teams', 'process', 'tags', 'upgradeInterval', 'upgradeTeams', 'severity'],
  ai: ['legacy', 'alertChatIds', 'incidentChatIds'],
  noise: ['scopes', 'remark'],
};

export default defineComponent({
  name: 'GovernanceRuleEditor',
  props: {
    initial: { type: Object as PropType<Rule>, required: true },
    actionsOnly: Boolean,
    showErrors: Boolean,
    fieldErrors: Object as PropType<RuleErrors>,
    busy: Boolean,
    requestError: String,
  },
  emits: { save: (_row: Rule) => true, cancel: () => true, edit: () => true },
  setup(props, { emit }) {
    const { t } = useI18n();
    const store = useGovernanceStore();
    // 切换处理方式会清除互斥配置，抽屉内只改副本，取消时保留列表或组草稿中的原值。
    const row = shallowRef(cloneDeep(props.initial));
    const form = useTemplateRef<HTMLElement>('form');
    const submitted = shallowRef(props.showErrors);
    const remote = shallowRef<RuleErrors>(props.fieldErrors);
    const local = computed<RuleErrors>(() => {
      if (!submitted.value) return {};
      const issues = ruleErrors(row.value, t, props.actionsOnly ? 'actions' : 'rule');
      if (!props.actionsOnly && !store.editable(store.groupMap.get(row.value.groupId))) {
        issues.groupId = t('请选择可编辑的规则组');
      }
      return issues;
    });
    const errors = computed(() => {
      const messages = { ...remote.value, ...local.value };
      // 历史配置可能仍带有已停用动作的参数。没有对应面板时，把原因放在可重新开启该动作的入口。
      for (const mode of modes) {
        if (row.value[mode]) continue;
        const hidden = sectionFields[mode].map(key => messages[key]).filter(Boolean);
        if (hidden.length) {
          messages.modes = [messages.modes, t(modeNames[mode]), ...hidden].filter(Boolean).join(' · ');
        }
      }
      return messages;
    });
    const collapsed = shallowRef<Mode[]>([]);
    const groups = computed(() => store.data.groups.filter(group => store.editable(group)));
    const patch = (value: Rule) => {
      if (remote.value) remote.value = retainFieldErrors(remote.value, row.value, value);
      row.value = value;
      emit('edit');
    };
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
    function submit() {
      submitted.value = true;
      if (Object.keys(local.value).length) return reveal();
      emit('save', cloneDeep(row.value));
    }
    return { store, t, row, errors, groups, collapsed, patch, submit };
  },
  render() {
    const { t, row, store, patch, errors } = this;
    const priority = store.groupMap.get(row.groupId)?.priority;
    const actionField = (field: BatchKey) => (
      <RuleFields
        key={field}
        errors={errors}
        field={field}
        rule={row}
        onChange={patch}
      />
    );
    const block = (mode: Mode) => {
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
        class='ag-slider ag-rule-editor'
        beforeClose={() => !this.busy}
        escClose={false}
        isShow={true}
        quickClose={false}
        title={this.actionsOnly ? t('配置处理方式') : row.id ? t('编辑规则') : t('新增规则')}
        transfer={false}
        onClosed={() => this.$emit('cancel')}
      >
        {{
          default: () => (
            <div class='ag-drawer-body'>
              {this.requestError && (
                <div
                  class='ag-banner'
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
                    <div class='ag-field'>
                      <label class='is-required'>{t('所属规则组')}</label>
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
                <div class='ag-field'>
                  <label class='is-required'>{t('处理方式')}</label>
                  <ValidationField message={errors.modes}>
                    <ModePicker
                      rule={row}
                      onChange={patch}
                    />
                  </ValidationField>
                </div>
                {store.lookupError && (
                  <div class='ag-error'>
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
              </div>
              <div class='ag-drawer-footer'>
                <Button
                  loading={this.busy}
                  theme='primary'
                  onClick={this.submit}
                >
                  {t('保存')}
                </Button>
                <Button
                  disabled={this.busy}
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
