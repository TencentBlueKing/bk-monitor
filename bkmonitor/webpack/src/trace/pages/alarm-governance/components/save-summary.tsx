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

import { Button, Dialog } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { sampleStats } from '../utils/matches';
import { changedRules } from '../utils/rules';
import PriorityBadge from './priority-badge';
import ValidationField from './validation-field';

import type { Workflow } from '../typings';

import './save-summary.scss';

/** 各保存状态对应的展示文案键 */
const labels = {
  /** 尚未开始调试 */
  waiting: '等待预览',
  /** 正在执行模拟调试 */
  previewing: '正在调试',
  /** 调试完成等待用户确认 */
  ready: '待确认',
  /** 正在写入规则 */
  saving: '正在保存',
  /** 写入完成且已回读核验 */
  confirmed: '已保存并核验',
  /** 调试或写入过程出错 */
  failed: '预览或保存失败',
  /** 写入结果无法确认 */
  uncertain: '保存结果未确认',
};

export default defineComponent({
  name: 'GovernanceSaveSummary',
  props: {
    /** 保存流程对象，提供分组条目、忙碌状态与预览、提交、取消等方法 */
    flow: { type: Object as PropType<Workflow>, required: true },
  },
  setup(props) {
    const { t } = useI18n();
    // 确认被拒的字段可返回原表单修正。其他失败或未确认的写入先回读核验，再重新预览。
    const retry = computed(() => props.flow.entries.value.some(item => ['failed', 'uncertain'].includes(item.state)));
    /** 本次保存是否将清空某组的全部规则 */
    const destructive = computed(() => props.flow.entries.value.some(item => !item.change.draft.rules.length));
    return { t, retry, destructive };
  },
  render() {
    const { t, flow } = this;
    /** 本次保存涉及的全部分组条目 */
    const entries = flow.entries.value;
    const revise = flow.canRevise.value;
    const confirmText = this.destructive ? t('确认清空并保存') : t('确认保存');
    return (
      <Dialog
        width={580}
        class='ag-summary-dialog'
        closeIcon={false}
        escClose={false}
        isShow={true}
        quickClose={false}
        title={t('确认保存规则？')}
        transfer={false}
      >
        {{
          /** 渲染弹窗主体，逐组展示变更计数、清空警告、调试统计与错误提示 */
          default: () => (
            <div class='ag-preview-list'>
              <p>{t('基于最近 7 天内最新 1000 条告警模拟，不会发送通知或触发分析。')}</p>
              {entries.length > 1 && (
                <p class='ag-preview-multi-group-note'>
                  {t('各组独立模拟，结果不可相加。确认后逐组保存，已成功的组不会重复提交。')}
                </p>
              )}
              {entries.map(entry => {
                const { change, preview, state } = entry;
                const { group, rules } = change.draft;
                /** 本组相对原值发生变化的规则 */
                const edited = changedRules(change);
                /** 其中新增规则（id 为空）的条数 */
                const added = edited.filter(row => row.id == null).length;
                /** 调试结果的全局汇总统计 */
                const stats = preview && sampleStats(preview);
                /** 调试结果中对应本组的统计条目（新分组按 createdId 匹配） */
                const target = preview?.find(item => item.id === (group.id ?? entry.createdId ?? null));
                return (
                  <section
                    key={group.id || 'new'}
                    class='ag-preview-item'
                  >
                    <ValidationField
                      class='ag-validation-inset'
                      message={entry.fieldErrors && !entry.fieldErrors.form ? entry.error : undefined}
                    >
                      <div class='ag-save-preview-title'>
                        <b>{group.name}</b>
                        <PriorityBadge value={group.priority} />
                        {state !== 'ready' && <span class={['ag-preview-state', state]}>{t(labels[state])}</span>}
                      </div>
                    </ValidationField>
                    {/* 表单级反馈和通用请求错误直接显示在摘要顶部。 */}
                    {entry.error && (!entry.fieldErrors || entry.fieldErrors.form) && (
                      <div
                        class='ag-preview-request-error'
                        role='alert'
                      >
                        {entry.error}
                      </div>
                    )}
                    <div>
                      {t('新增 {add} 条，修改 {edit} 条，删除 {remove} 条', {
                        add: added,
                        edit: edited.length - added,
                        remove: change.deleted.length,
                      })}
                    </div>
                    {change.deleted.length > 0 && (
                      <div class='ag-preview-delete-warning'>
                        {t('将删除规则')} #{change.deleted.join(', #')}
                      </div>
                    )}
                    {!rules.length && (
                      <div class='ag-preview-empty-warning'>{t('将清空该组的全部规则，操作无法撤销')}</div>
                    )}
                    {stats && (
                      <>
                        <div>
                          {t('模拟后全局生效 {count} 次，涉及 {unique} 条告警，另有 {suppressed} 次匹配被压制', {
                            count: stats.count,
                            unique: stats.unique,
                            suppressed: stats.suppressed,
                          })}
                        </div>
                        <div class='ag-preview-result'>
                          {target && (
                            <span>
                              {t('本组命中 {count} 次，涉及 {unique} 条告警', {
                                count: target.count,
                                unique: sampleStats([target]).unique,
                              })}
                            </span>
                          )}
                          <Button
                            disabled={flow.busy.value}
                            theme='primary'
                            text
                            onClick={() => flow.showPreview(entry)}
                          >
                            {t('查看完整调试结果')}
                          </Button>
                        </div>
                      </>
                    )}
                    {entry.createdId && state !== 'confirmed' && (
                      <div>{t('规则组已创建，ID 为 {id}', { id: entry.createdId })}</div>
                    )}
                  </section>
                );
              })}
            </div>
          ),
          /** 渲染弹窗底部操作区，依据重试与清空标记切换主按钮主题、文案与动作 */
          footer: () => (
            <div class='ag-preview-footer'>
              <Button
                loading={flow.busy.value}
                theme={this.destructive && !this.retry && !revise ? 'danger' : 'primary'}
                onClick={() => (revise ? flow.dismissSummary() : flow.run(this.retry ? 'preview' : 'commit'))}
              >
                {revise ? t('返回修改') : this.retry ? t('重新核对并预览') : confirmText}
              </Button>
              {!revise && (
                <Button
                  disabled={flow.busy.value}
                  onClick={flow.dismissSummary}
                >
                  {t('取消')}
                </Button>
              )}
            </div>
          ),
        }}
      </Dialog>
    );
  },
});
