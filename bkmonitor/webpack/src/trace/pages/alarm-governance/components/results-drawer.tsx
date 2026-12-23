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
import { type PropType, computed, defineComponent, useTemplateRef, watch } from 'vue';

import { useEventListener } from '@vueuse/core';
import { Button, Checkbox, Collapse, Sideslider, Tab } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { useResultAlertDetails } from '../hooks/use-result-alert-details';
import { useResultAlertPopover } from '../hooks/use-result-alert-popover';
import { useResultLimit } from '../hooks/use-result-limit';
import { useResults } from '../hooks/use-results';
import { useGovernanceStore } from '../store/governance';
import { modeNames, modes } from '../utils/rules';
import ActionSummary, { modeIcons } from './action-summary';
import PriorityBadge from './priority-badge';
import ResultLoadMore from './result-load-more';
import ResultTable from './result-table';
import SearchInput from './search-input';
import ValidationField from './validation-field';
import EmptyStatus from '@/components/empty-status/empty-status';
import TimeRangePicker from '@/components/time-range/time-range';
import { TraceCellSkeleton } from '@/pages/trace-explore/components/trace-explore-skeleton';

import type { DraftErrors, Mode, ResultGroup, ResultRequest } from '../typings';

import './results-drawer.scss';

/** 聚合视图中每个分组初始展示及每批追加的规则数。 */
const rulesPerPage = 5;

/** 历史窗口不完整的原因码与提示文案。截断数量取接口返回的去重告警数。 */
const partialReasonLabels = {
  scan_limit: '仅检索了最近 1000 条告警，请缩小时间范围',
  alert_limit: '仅展示最近 {count} 条命中告警',
  old_snapshot_missing: '部分历史配置不可用',
  snapshot_incomplete: '部分告警的历史记录不完整',
  evaluation_failed: '部分告警的建档评估失败',
  search_partial: '历史检索未完成，结果可能不完整',
  index_retention: '部分时间早于索引保留范围，结果可能不完整',
};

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
    const store = useGovernanceStore();
    const bizId = computed(() => store.bizId);
    /** 平铺表及各展开规则表共用告警存档缓存，随抽屉一起释放。 */
    const alertDetails = useResultAlertDetails({
      bizId,
      range: results.resultRange,
      queryLoading: results.loading,
    });
    const alertPopover = useResultAlertPopover(alertDetails);
    const scrollContainer = useTemplateRef<HTMLElement>('resultScrollContainer');
    // 捕获结果区和子表滚动，滚动或切换视图时收起旧锚点上的浮层。
    useEventListener(scrollContainer, 'scroll', alertPopover.close, { capture: true, passive: true });
    watch(
      [bizId, results.expanded, results.mode, results.search, results.aggregate, results.loading],
      alertPopover.close
    );
    /** 当前展开分组的规则数上限与本地追加状态。 */
    const {
      limit: ruleLimit,
      loading: loadingMoreRules,
      loadMore: loadMoreRules,
      reset,
    } = useResultLimit(rulesPerPage);
    watch([results.expanded, results.mode, results.aggregate], reset);
    return {
      t,
      ...results,
      alertDetails,
      alertPopover,
      ruleLimit,
      loadingMoreRules,
      loadMoreRules,
    };
  },
  render() {
    const { t, request, historyFailure, historyMeta, search, panels, rows, alertDetails, alertPopover } = this;
    /** 抽屉标题：历史命中或全局调试，由 request.history 决定 */
    const title = request.history ? t('历史命中') : t('全局调试');
    // 完整性提示独立于当前页签和关键字。时间输入无效时，隐藏上一次查询的提示。
    const partialReasons = this.timeError ? [] : (historyMeta?.partial_reasons ?? []);
    const historyNotices = new Set(
      partialReasons.map(reason =>
        t(partialReasonLabels[reason] ?? '历史查询结果不完整', {
          count: historyMeta.returned_alert_count,
        })
      )
    );
    if (
      !this.timeError &&
      historyMeta &&
      (!historyMeta.history_complete || historyMeta.truncated) &&
      !historyNotices.size
    ) {
      historyNotices.add(t('历史查询结果不完整'));
    }
    if (!this.timeError && this.unclassifiedHistory) historyNotices.add(t('部分历史记录缺少可用于归类的信息'));
    /**
     * 渲染折叠面板标题
     * @description 展示分组名、规则数、优先级与命中告警数
     * @param {ResultGroup} group - 聚合分组数据
     * @returns {VNode} 面板标题节点
     */
    const panelTitle = (group: ResultGroup, index: number) => (
      <div class='ag-panel-title'>
        <span class='ag-panel-group-name'>
          <i
            class={[
              'ag-panel-arrow',
              'icon-monitor',
              this.expanded.includes(index) ? 'icon-mc-arrow-down' : 'icon-mc-arrow-right',
            ]}
            aria-hidden='true'
          />
          <b
            class='ag-result-group-label'
            v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
          >
            {group.name}
          </b>
          <span class='ag-panel-rule-count'>{group.rules.length}</span>
        </span>
        <span class='ag-panel-priority'>
          {t('优先级：')}
          <PriorityBadge
            value={group.priority}
            variant='emphasis'
          />
        </span>
        <span
          v-tippy={{
            content: t('按当前页签命中记录数统计，同一告警命中多条规则会分别计数'),
            theme: 'dark',
          }}
        >
          {t('命中告警：')}
          <b>{group.rowCount}</b>
        </span>
      </div>
    );
    /**
     * 渲染折叠面板内容
     * @description 仅当分组索引位于展开列表时渲染；逐条展示变更标记、动作摘要与结果表格，并支持分批加载更多规则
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
                  groupedDispatch={this.mode === 'dispatch'}
                  mode={this.mode}
                  rule={match.rule}
                  compact
                />
                {match.changed && <span class='ag-result-changed-label'>{t('已修改')}</span>}
              </div>
              <ResultTable
                alertDetails={alertDetails}
                rows={match.rows}
                timezone={this.timezone}
                groupedDebug
                onCloseAlertContent={alertPopover.close}
                onShowAlertContent={alertPopover.show}
              />
            </div>
          ))}
          {group.rules.length > this.ruleLimit && (
            <ResultLoadMore
              hasMore={group.rules.length > this.ruleLimit}
              loading={this.loadingMoreRules}
              onLoad={this.loadMoreRules}
            />
          )}
        </div>
      );
    /**
     * 按当前状态选择结果区内容
     * @description 历史视图区分无权限、路由不可用、完整空窗和筛选无结果。调试校验的行级反馈随抽屉关闭带回草稿。
     * @returns {VNode | null} 结果区节点；时间无效时仅在控件旁提示。
     */
    const content = () => {
      if (historyFailure === 'unsupported')
        return (
          <EmptyStatus
            showOperation={false}
            textMap={{ empty: t('当前环境暂不支持历史命中查询') }}
            type='empty'
          />
        );
      if (historyFailure === 'permission')
        return (
          <EmptyStatus
            textMap={{ 403: t('查看历史命中需要策略查看和事件查看权限') }}
            type='403'
          >
            <Button
              theme='primary'
              text
              onClick={this.applyHistoryPermission}
            >
              {t('申请权限')}
            </Button>
          </EmptyStatus>
        );
      if (request.history && this.timeError) return null;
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
        let empty = t('当前范围内暂无命中');
        if (request.history) {
          empty = this.completeEmpty ? t('该时间段内无命中记录') : t('当前页签暂无可展示的历史记录');
        }
        return (
          <EmptyStatus
            textMap={{ empty }}
            type={search && !this.completeEmpty ? 'search-empty' : 'empty'}
            onOperation={() => {
              this.search = '';
            }}
          />
        );
      }
      if (!this.aggregate)
        return (
          <ResultTable
            alertDetails={alertDetails}
            history={request.history}
            rows={rows}
            timezone={this.timezone}
            flat
            onCloseAlertContent={alertPopover.close}
            onShowAlertContent={alertPopover.show}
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
        class={['ag-results', { 'is-grouped-debug': this.aggregate }]}
        isShow={true}
        transfer={false}
        onClosed={() => this.$emit('close', this.draftErrors)}
      >
        {{
          header: () => (
            <div class='ag-results-title'>
              <span>{title}</span>
              {!request.history && <span>{t('调试数据范围，取当前时间窗口前 1000 条数据')}</span>}
            </div>
          ),
          default: () => (
            <div class={['ag-results-body', { 'is-history': request.history }]}>
              <div class='ag-result-search'>
                <ValidationField message={this.timeError}>
                  <TimeRangePicker
                    modelValue={this.time}
                    timezone={this.timezone}
                    onUpdate:modelValue={value => this.query(value)}
                    onUpdate:timezone={value => {
                      this.timezone = value;
                      // 历史时间按相同秒值换算展示时区，改时区无需重新查询。
                      if (!request.history) void this.query();
                    }}
                  />
                </ValidationField>
                <SearchInput
                  placeholder={t('搜索 告警名称、命中规则')}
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
                            <b
                              v-tippy={{
                                content: t('按当前页签命中记录数统计，同一告警命中多条规则会分别计数'),
                                theme: 'dark',
                              }}
                            >
                              {this.loading || this.error || (request.history && this.timeError)
                                ? '--'
                                : this.totals.get(mode)}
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
              {!!historyNotices.size && (
                <div
                  class='ag-history-notices'
                  role='status'
                >
                  {[...historyNotices].map(notice => (
                    <div key={notice}>{notice}</div>
                  ))}
                  {partialReasons.includes('search_partial') && (
                    <Button
                      theme='primary'
                      text
                      onClick={() => this.query()}
                    >
                      {t('重试')}
                    </Button>
                  )}
                </div>
              )}
              <div
                ref='resultScrollContainer'
                class='ag-result-content'
                aria-busy={this.loading}
              >
                {content()}
              </div>
              {alertPopover.renderPopover()}
            </div>
          ),
        }}
      </Sideslider>
    );
  },
});
