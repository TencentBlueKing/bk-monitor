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
import { type PropType, computed, defineComponent, onBeforeUnmount, onMounted, shallowRef, watch } from 'vue';

import { dayjs } from '@blueking/date-picker';
import { type TableProps, type TableSort, PrimaryTable } from '@blueking/tdesign-ui';
import { getAlarmCenterDetailUrl } from 'monitor-common/utils/alarm-center-router';
import { useI18n } from 'vue-i18n';

import { useResultLimit } from '../hooks/use-result-limit';
import { useGovernanceStore } from '../store/governance';
import { compareHistoryAlerts } from '../utils/matches';
import ResultAlertCell from './result-alert-cell';
import ResultLoadMore from './result-load-more';
import RuleConditions from './rule-conditions';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { ResultRow, UseResultAlertDetailsReturn } from '../typings';

import './result-table.scss';

const pageSize = 50;

export default defineComponent({
  name: 'GovernanceResultTable',
  props: {
    /** 命中结果行，必传 */
    rows: { type: Array as PropType<ResultRow[]>, required: true },
    /** 当前抽屉共用的告警存档查询状态。 */
    alertDetails: { type: Object as PropType<UseResultAlertDetailsReturn>, required: true },
    /** 历史视图追加匹配规则列。 */
    history: Boolean,
    /** 是否为平铺视图（不按规则组聚合）；平铺时追加匹配规则组列 */
    flat: Boolean,
    /** 时间列展示所用时区，可选 */
    timezone: String,
  },
  emits: {
    /** 将正文点击事件和命中行交给抽屉，定位共用的告警浮层。 */
    showAlertContent: (_event: MouseEvent, _row: ResultRow) => true,
    /** 表格行或排序变化时收起已有浮层。 */
    closeAlertContent: () => true,
  },
  setup(props, { emit }) {
    /** 国际化翻译函数 */
    const { t } = useI18n();
    /** 当前业务用于构造告警详情链接。 */
    const store = useGovernanceStore();
    /** 当前展示的条数上限与本地追加状态；加载时先展示反馈，数据变化后重置。 */
    const { limit, loading: loadingMore, loadMore, reset } = useResultLimit(pageSize);
    /** 当前表格排序状态 */
    const sort = shallowRef<TableSort>();
    /** 至少有一条结果带有效时间戳时启用时间列排序。 */
    const hasTimes = computed(() => props.rows.some(row => Number.isFinite(row.sample.time)));
    /** 按当前排序状态派生且不修改原始数据的结果集 */
    const sorted = computed(() => {
      const value = Array.isArray(sort.value) ? sort.value[0] : sort.value;
      if (!value) return props.rows;
      const factor = value.descending ? -1 : 1;
      return [...props.rows].sort((a, b) => {
        if (value.sortBy === 'time') {
          // 调试样本可能缺少时间，无论升降序都将缺失项放在末尾。
          if (a.sample.time == null || b.sample.time == null)
            return Number(a.sample.time == null) - Number(b.sample.time == null);
          if ('history' in a && 'history' in b) return compareHistoryAlerts(a.sample, b.sample) * factor;
          return (a.sample.time - b.sample.time) * factor;
        }
        // 历史记录可能缺少优先级，升降序均将这类记录排在末尾。
        if ((a.priority == null) !== (b.priority == null))
          return Number(a.priority == null) - Number(b.priority == null);
        return ((a.priority ?? 0) - (b.priority ?? 0) || a.groupName.localeCompare(b.groupName)) * factor;
      });
    });
    /** 表格渲染与存档补查复用同一份排序、截取后的结果。 */
    const visibleRows = computed(() => sorted.value.slice(0, limit.value));
    /** 聚合视图下每张子表独立登记，折叠卸载时注销对应的行。 */
    const tableKey = Symbol();
    onMounted(() => props.alertDetails.setRows(tableKey, visibleRows.value));
    watch(visibleRows, rows => props.alertDetails.setRows(tableKey, rows), { flush: 'post' });
    onBeforeUnmount(() => props.alertDetails.setRows(tableKey, []));
    watch(
      () => props.rows,
      () => {
        reset();
        emit('closeAlertContent');
      }
    );
    watch(sort, () => emit('closeAlertContent'));
    return { t, store, sort, visibleRows, limit, hasTimes, loadingMore, loadMore };
  },
  render() {
    const { t, store } = this;
    /** 按抽屉当前选择的时区格式化秒级时间。 */
    const formatTime = (time: number) => dayjs.unix(time).tz(this.timezone).format('YYYY-MM-DD HH:mm:ss');
    /** 表格列定义，按平铺与历史视图追加额外列 */
    const columns: TableProps['columns'] = [
      {
        colKey: 'name',
        title: t('告警名称'),
        width: this.history ? '17%' : '24%',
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
        width: this.history ? 144 : 156,
        sorter: this.hasTimes,
        cell: (_, { row }) => (
          <span class='ag-result-time'>{Number.isFinite(row.sample.time) ? formatTime(row.sample.time) : '--'}</span>
        ),
      },
      {
        colKey: 'content',
        title: t('告警内容'),
        minWidth: 200,
        cell: (_, { row }) => {
          const result = row as ResultRow;
          const alert = this.alertDetails.getAlert(result.sample.id);
          // 新增行在下一批请求开始前也处于等待状态，避免点击打开尚无数据的浮层。
          const loading = !!result.sample.id && (!alert || alert.status === 'loading');
          return (
            <ResultAlertCell
              content={result.sample.content}
              dataType={alert?.dataType || ('history' in result ? result.sample.dataType : undefined)}
              loading={loading}
              onClick={event => this.$emit('showAlertContent', event, result)}
            />
          );
        },
      },
    ];
    if (this.flat)
      columns.push({
        colKey: 'groupName',
        title: t('匹配规则组'),
        sorter: true,
        width: this.history ? 135 : 145,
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
        width: 326,
        minWidth: 230,
        cell: (_, { row }) =>
          row.rule.conditions ? (
            <RuleConditions value={row.rule.conditions} />
          ) : (
            <span>
              {t('规则 ID')} · {row.rule.id}
            </span>
          ),
      });
    return (
      <div class={['ag-result-table', { 'is-history': this.history }]}>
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
          data={this.visibleRows}
          needCustomScroll={false}
          rowKey='key'
          sort={this.sort}
          onSortChange={value => {
            this.sort = value;
          }}
        />
        {this.rows.length > pageSize && (
          <ResultLoadMore
            hasMore={this.rows.length > this.limit}
            loading={this.loadingMore}
            onLoad={this.loadMore}
          />
        )}
      </div>
    );
  },
});
