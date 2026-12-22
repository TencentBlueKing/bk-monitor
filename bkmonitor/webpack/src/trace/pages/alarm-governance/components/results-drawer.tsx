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
import { type PropType, defineComponent, shallowRef, watch } from 'vue';

import { Button, Checkbox, Collapse, Sideslider, Tab } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useResults } from '../hooks/use-results';
import { modeNames, modes } from '../utils/rules';
import ActionSummary, { modeIcons } from './action-summary';
import PriorityBadge from './priority-badge';
import ResultTable from './result-table';
import SearchInput from './search-input';
import ValidationField from './validation-field';
import EmptyStatus from '@/components/empty-status/empty-status';
import TimeRangePicker from '@/components/time-range/time-range';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { DraftErrors, Mode, ResultGroup, ResultRequest } from '../typings';

import './results-drawer.scss';

export default defineComponent({
  name: 'GovernanceResultsDrawer',
  props: {
    /** 结果查询请求参数，必传；携带草稿、初始样本、时间窗口与聚焦组，并按 history 区分历史命中与调试 */
    request: { type: Object as PropType<ResultRequest>, required: true },
  },
  emits: {
    /** 关闭抽屉，可携带草稿校验错误以便返回修改 */
    close: (_errors?: DraftErrors) => true,
  },
  setup(props) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 结果查询的状态引用、派生数据与查询方法 */
    const results = useResults(props.request);
    // 手风琴一次只渲染当前组的规则。切组时重置条数，避免沿用上一组已展开的大量明细。
    /** 当前展开分组内展示的规则条数上限，初始 10；加载更多时递增，切组后重置 */
    const ruleLimit = shallowRef(10);
    watch(results.expanded, () => {
      ruleLimit.value = 10;
    });
    return { t, ...results, ruleLimit };
  },
  render() {
    const { t, request, unsupported, search, panels, rows } = this;
    /** 抽屉标题：历史命中或全局调试，由 request.history 决定 */
    const title = request.history ? t('历史命中') : t('全局调试');
    /**
     * 渲染折叠面板标题
     * @description 展示分组名、规则数、优先级与命中告警数
     * @param {ResultGroup} group - 聚合分组数据
     * @returns {VNode} 面板标题节点
     */
    const panelTitle = (group: ResultGroup) => (
      <div class='ag-panel-title'>
        <b
          class='ag-result-group-label'
          v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
        >
          {group.name}
        </b>
        <span class='ag-panel-rule-count'>{group.rules.length}</span>
        <span class='ag-panel-priority'>
          {t('优先级')}
          <PriorityBadge
            value={group.priority}
            variant='emphasis'
          />
        </span>
        <span v-tippy={{ content: t('按所有处理方式的生效次数统计'), theme: 'dark' }}>
          {t('命中告警')} <b>{group.count}</b>
        </span>
      </div>
    );
    /**
     * 渲染折叠面板内容
     * @description 仅当分组索引位于展开列表时渲染；逐条展示变更标记、动作摘要与结果表格，并支持每次再加载 10 条规则
     * @param {ResultGroup} group - 聚合分组数据
     * @param {number} index - 分组在折叠列表中的索引，用于判断是否展开
     * @returns {VNode | false} 面板内容节点，未展开时返回 false
     */
    const panelContent = (group: ResultGroup, index: number) =>
      this.expanded.includes(index) && (
        <div class='ag-panel-content'>
          {group.rules.slice(0, this.ruleLimit).map(match => (
            <div key={match.rule.key}>
              <div class='ag-match-line'>
                <ActionSummary
                  mode={this.mode}
                  rule={match.rule}
                  compact
                />
                {match.changed && <span class='ag-result-changed-label'>{t('已修改')}</span>}
              </div>
              <ResultTable
                rows={match.rows}
                timezone={this.timezone}
              />
            </div>
          ))}
          {group.rules.length > this.ruleLimit && (
            <Button
              theme='primary'
              text
              onClick={() => {
                this.ruleLimit += 10;
              }}
            >
              {t('加载更多')}
            </Button>
          )}
        </div>
      );
    /**
     * 按当前状态选择结果区内容
     * @description 校验失败时在结果区直接展示跨字段反馈，细分到行的反馈随抽屉关闭带回草稿。
     * @returns {VNode} 结果区节点
     */
    const content = () => {
      if (unsupported)
        return (
          <EmptyStatus
            showOperation={false}
            textMap={{ empty: t('历史命中查询接口尚未接入，暂时无法查看历史记录') }}
            type='empty'
          />
        );
      if (this.draftErrors)
        return (
          <ValidationField
            class='ag-validation-inset'
            message={this.draftErrors.form ? undefined : this.error}
          >
            <div
              class='ag-result-validation-note'
              role='alert'
            >
              {t('规则校验未通过')}
              {this.draftErrors.form && <span>{this.error}</span>}
              <Button
                theme='primary'
                text
                onClick={() => this.$emit('close', this.draftErrors)}
              >
                {t('返回修改')}
              </Button>
            </div>
          </ValidationField>
        );
      if (this.error)
        return (
          <EmptyStatus
            textMap={{ 500: this.error }}
            type='500'
            onOperation={() => this.query()}
          />
        );
      if (this.loading)
        return (
          <div class='ag-result-skeleton'>
            {Array.from({ length: 8 }, (_, i) => (
              <TraceCellSkeleton
                key={i}
                field='name'
                index={i}
              />
            ))}
          </div>
        );
      if (this.aggregate ? !panels.length : !rows.length) {
        return (
          <EmptyStatus
            textMap={{ empty: t('当前范围内暂无命中') }}
            type={search ? 'search-empty' : 'empty'}
            onOperation={() => {
              this.search = '';
            }}
          />
        );
      }
      if (!this.aggregate)
        return (
          <ResultTable
            history={request.history}
            rows={rows}
            timezone={this.timezone}
            flat
          />
        );
      return (
        <Collapse
          class='ag-panels'
          v-slots={{ default: panelTitle, content: panelContent }}
          list={panels}
          modelValue={this.expanded}
          accordion
          onUpdate:modelValue={value => {
            this.expanded = Array.isArray(value) ? value : typeof value === 'number' ? [value] : [];
          }}
        />
      );
    };
    return (
      <Sideslider
        width={request.history ? 'min(1200px, 100vw)' : 'min(960px, 100vw)'}
        class='ag-results'
        isShow={true}
        transfer={false}
        onClosed={() => this.$emit('close', this.draftErrors)}
      >
        {{
          header: () => (
            <div class='ag-results-title'>
              <span>{title}</span>
              {!request.history && <span>{t('调试数据范围，取当前时间窗口最新 1000 条数据')}</span>}
            </div>
          ),
          default: () => (
            <div class={['ag-results-body', { 'is-history': request.history }]}>
              <div class='ag-result-search'>
                <ValidationField message={this.timeError}>
                  <TimeRangePicker
                    disabledTip={unsupported ? t('历史命中查询接口尚未接入') : ''}
                    modelValue={this.time}
                    timezone={this.timezone}
                    onUpdate:modelValue={value => this.query(value)}
                    onUpdate:timezone={value => {
                      this.timezone = value;
                      void this.query();
                    }}
                  />
                </ValidationField>
                <SearchInput
                  placeholder={t('搜索告警名称、命中规则')}
                  value={search}
                  onChange={value => {
                    this.search = value;
                  }}
                />
              </div>
              <div class='ag-result-tabs'>
                <Tab
                  active={this.mode}
                  activeBarSize={0}
                  labelHeight={42}
                  type='unborder-card'
                  onChange={(mode: Mode) => {
                    this.mode = mode;
                  }}
                >
                  {modes.map(mode => (
                    <Tab.TabPanel
                      key={mode}
                      v-slots={{
                        label: () => (
                          <span class='ag-tab-label'>
                            <i
                              class={['icon-monitor', modeIcons[mode], 'ag-tab-icon']}
                              aria-hidden='true'
                            />
                            {t(modeNames[mode])}
                            <b v-tippy={{ content: t('按生效告警 ID 去重统计'), theme: 'dark' }}>
                              {this.loading || this.error || unsupported ? '--' : this.totals.get(mode)}
                            </b>
                          </span>
                        ),
                      }}
                      label={t(modeNames[mode])}
                      name={mode}
                    />
                  ))}
                </Tab>
                {!request.history && (
                  <Checkbox
                    modelValue={this.aggregate}
                    onChange={checked => {
                      this.aggregate = !!checked;
                    }}
                  >
                    {t('按匹配规则聚合')}
                  </Checkbox>
                )}
              </div>
              <div
                class='ag-result-content'
                aria-busy={this.loading}
              >
                {content()}
              </div>
            </div>
          ),
        }}
      </Sideslider>
    );
  },
});
