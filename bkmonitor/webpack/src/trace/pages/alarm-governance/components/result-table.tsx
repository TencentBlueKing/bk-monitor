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
/** @jsxImportSource vue */
import { type PropType, computed, defineComponent, shallowRef, watch } from 'vue';

import { dayjs } from '@blueking/date-picker';
import { type TableProps, type TableSort, PrimaryTable } from '@blueking/tdesign-ui';
import { Button } from 'bkui-vue';
import { getAlarmCenterDetailUrl } from 'monitor-common/utils/alarm-center-router';
import { useI18n } from 'vue-i18n';

import { useGovernanceStore } from '../store/governance';
import { reasonKeys, resolveNoiseScopes } from '../utils/matches';
import { modeNames, severityNames } from '../utils/rules';
import RuleConditions from './rule-conditions';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { MatchRow } from '../typings';

import './result-table.scss';

/** 动作键与展示文案的映射，文案值会传入 t 作为国际化键 */
const actionLabels = { notice: '告警通知', itsm: '流程套餐', ai_analysis: 'AI 分析', noise: '标记为噪声' };
const assignModeLabels = { by_rule: '按规则分派', only_notice: '策略默认通知' };

export default defineComponent({
  name: 'GovernanceResultTable',
  props: {
    /** 命中结果行，必传 */
    rows: { type: Array as PropType<MatchRow[]>, required: true },
    /** 是否为历史命中视图；历史视图隐藏生效状态与裁决明细并追加匹配规则列 */
    history: Boolean,
    /** 是否为平铺视图（不按规则组聚合）；平铺时追加匹配规则组列 */
    flat: Boolean,
    /** 时间列展示所用时区，可选 */
    timezone: String,
  },
  setup(props) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 告警治理状态仓库，用于查询告警组与流程名称及告警详情跳转 */
    const store = useGovernanceStore();
    /** 当前展示的条数上限，初始 50；加载更多时递增，数据变化后重置 */
    const limit = shallowRef(50);
    /** 当前表格排序状态 */
    const sort = shallowRef<TableSort>();
    // 部分调试样本不带时间。全部缺失时禁用时间排序，混合数据无论升降序都把缺失项放在末尾。
    /** 是否至少有一条结果带有效时间戳，用于决定是否启用时间列排序 */
    const hasTimes = computed(() => props.rows.some(row => Number.isFinite(row.sample.time)));
    /** 按当前排序状态派生且不修改原始数据的结果集 */
    const sorted = computed(() => {
      const value = Array.isArray(sort.value) ? sort.value[0] : sort.value;
      if (!value) return props.rows;
      const factor = value.descending ? -1 : 1;
      return [...props.rows].sort((a, b) => {
        if (value.sortBy === 'time') {
          if (a.sample.time == null || b.sample.time == null)
            return Number(a.sample.time == null) - Number(b.sample.time == null);
          return (a.sample.time - b.sample.time) * factor;
        }
        return (a.priority - b.priority || a.groupName.localeCompare(b.groupName)) * factor;
      });
    });
    watch(
      () => props.rows,
      () => {
        limit.value = 50;
      }
    );
    return { t, store, sort, sorted, limit, hasTimes };
  },
  render() {
    const { t, store } = this;
    /**
     * 将告警组标识列表拼接为展示名称
     * @param {number[]} ids - 告警组标识列表
     * @returns {string} 以 ', ' 连接的名称，未匹配时回退为原始标识
     */
    const team = (ids: number[]) => ids.map(id => store.teams.get(id) ?? id).join(', ');
    const level = (id: number) => severityNames[id] ? t(severityNames[id]) : String(id);
    /**
     * 渲染告警内容单元格的可展开裁决明细
     * @description 汇总压制与降噪原因判定生效状态；非历史视图展开后额外展示压制原因、本条规则动作与最终裁决
     * @param {MatchRow} row - 命中结果行
     * @returns {VNode} 详情折叠节点
     */
    const renderOutcome = (row: MatchRow) => {
      const { sample } = row;
      // 同一告警的最终裁决由多条规则共同产生，只用本行的生效状态和压制原因判断是否部分生效。
      const reasons = [
        ...Object.entries(sample.suppressed).map(([key, code]) => [t(actionLabels[key] ?? key), code]),
        ...Object.entries(sample.blockedScopes).map(([key, code]) => [
          `${t('降噪范围')} · ${t(modeNames[key] ?? key)}`,
          code,
        ]),
      ];
      const result = sample.result;
      const ai = result?.ai_analysis;
      const scopes = resolveNoiseScopes(result);
      // 只改属性或兼容旧配置的行也会进入 alerts，不能从空动作推断已接管普通通知。
      const matched = sample.actions.length || sample.noiseScopes.length ? t('生效') : t('已命中，未返回生效动作');
      // 当前分类没有生效动作时，整条规则仍可在另一方向生效。只有 suppressed_alerts 表示完全被压制。
      const status = sample.inactive ? t('已被压制') : reasons.length ? t('部分生效') : matched;
      return (
        <details class='ag-outcome'>
          <summary>
            {!this.history && (sample.inactive || !!reasons.length) && <span class='ag-suppressed'>{status}</span>}
            <span
              class='ag-result-content-preview'
              v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
            >
              {sample.content || '--'}
            </span>
          </summary>
          <div class='ag-outcome-detail'>
            {sample.content && <p>{sample.content}</p>}
            {!this.history && (
              <>
                {!!sample.assignMode.length && (
                  <p>
                    {t('样本通知来源')} ·{' '}
                    {sample.assignMode.map(mode => assignModeLabels[mode] ? t(assignModeLabels[mode]) : mode).join(', ')}
                  </p>
                )}
                {!!sample.metrics.length && (
                  <p>
                    {t('指标')} · {sample.metrics.map(metric => metric.name || metric.id).join(', ')}
                  </p>
                )}
                {sample.originSeverity != null && sample.severity != null && sample.originSeverity !== sample.severity && (
                  <p>
                    {t('等级调整')} · {level(sample.originSeverity)} → {level(sample.severity)}
                  </p>
                )}
                <p>
                  {t('本条规则')} · {status} {sample.actions.map(key => t(actionLabels[key] ?? key)).join(', ')}
                </p>
                {!!sample.noiseScopes.length && (
                  <p>
                    {t('实际拦截')} · {sample.noiseScopes.map(scope => t(modeNames[scope] ?? scope)).join(', ')}
                  </p>
                )}
                {reasons.map(([name, code], i) => (
                  <p
                    key={i}
                    class='ag-result-suppression-reason'
                  >
                    {name} · {reasonKeys[code] ? t(reasonKeys[code]) : code}
                  </p>
                ))}
                <b>{t('告警最终裁决')}</b>
                {scopes !== undefined ? (
                  <>
                    <p>
                      {t('实际拦截')} ·{' '}
                      {scopes === 'all'
                        ? t('全部')
                        : scopes.map(scope => t(modeNames[scope] ?? scope)).join(', ') || t('无')}
                    </p>
                    {ai?.alert_chat_ids && (
                      <p>
                        {t('告警分析通知给')} · {ai.alert_chat_ids.join(', ') || '--'}
                      </p>
                    )}
                    {ai?.incident_chat_ids && (
                      <p>
                        {t('故障分析通知给')} · {ai.incident_chat_ids.join(', ') || '--'}
                      </p>
                    )}
                    {ai?.user_groups && (
                      <p>
                        {t('历史告警组配置')} · {team(ai.user_groups) || '--'}
                      </p>
                    )}
                  </>
                ) : (
                  <p>{t('暂无裁决信息')}</p>
                )}
              </>
            )}
          </div>
        </details>
      );
    };
    /** 表格列定义，按平铺与历史视图追加额外列 */
    const columns: TableProps['columns'] = [
      {
        colKey: 'name',
        title: t('告警名称'),
        width: '24%',
        minWidth: 180,
        cell: (_, { row }) => (
          <a
            class={['ag-alert-name', `level-${row.sample.severity}`]}
            v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
            href={getAlarmCenterDetailUrl(row.sample.id, {}, store.bizId)}
            rel='noopener noreferrer'
            target='_blank'
          >
            {row.sample.name}
          </a>
        ),
      },
      {
        colKey: 'time',
        title: t('告警时间'),
        width: 156,
        sorter: this.hasTimes,
        cell: (_, { row }) =>
          Number.isFinite(row.sample.time)
            ? dayjs.unix(row.sample.time).tz(this.timezone).format('YYYY-MM-DD HH:mm:ss')
            : '--',
      },
      { colKey: 'content', title: t('告警内容'), minWidth: 200, cell: (_, { row }) => renderOutcome(row as MatchRow) },
    ];
    if (this.flat)
      columns.push({
        colKey: 'groupName',
        title: t('匹配规则组'),
        sorter: true,
        width: 145,
        cell: (_, { row }) => (
          <span
            class='ag-result-group-name'
            v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
          >
            {row.groupName}
          </span>
        ),
      });
    if (this.history)
      columns.push({
        colKey: 'match',
        title: t('匹配规则'),
        width: '28%',
        minWidth: 230,
        cell: (_, { row }) => <RuleConditions value={row.rule.conditions} />,
      });
    return (
      <div class='ag-result-table'>
        <PrimaryTable
          v-slots={{
            empty: () => (
              <EmptyStatus
                textMap={{ empty: t('当前范围内暂无命中') }}
                type='empty'
              />
            ),
          }}
          columns={columns}
          data={this.sorted.slice(0, this.limit)}
          needCustomScroll={false}
          rowKey='key'
          sort={this.sort}
          onSortChange={value => {
            this.sort = value;
          }}
        />
        {this.rows.length > this.limit && (
          <Button
            theme='primary'
            text
            onClick={() => {
              this.limit += 50;
            }}
          >
            {t('加载更多')}
          </Button>
        )}
      </div>
    );
  },
});
