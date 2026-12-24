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
import {
  type PropType,
  computed,
  defineComponent,
  onBeforeUnmount,
  onMounted,
  shallowRef,
  useTemplateRef,
  watch,
  withDirectives,
} from 'vue';

import { dayjs } from '@blueking/date-picker';
import { type TableProps, type TableSort, PrimaryTable } from '@blueking/tdesign-ui';
import { getAlarmCenterDetailUrl } from 'monitor-common/utils/alarm-center-router';
import { useI18n } from 'vue-i18n';

import { useResultLimit } from '../hooks/use-result-limit';
import { useVisibleResultRows } from '../hooks/use-visible-result-rows';
import { useGovernanceStore } from '../store/governance';
import { compareHistoryAlerts } from '../utils/matches';
import ResultAlertCell from './result-alert-cell';
import ResultLoadMore from './result-load-more';
import RuleConditions from './rule-conditions';
import EmptyStatus from '@/components/empty-status/empty-status';

import type { ResultRow, UseResultAlertDetailsReturn } from '../typings';

import './result-table.scss';

const pageSize = 50;
const groupedRowHeight = 36;
const groupedVisibleRows = 8;
const groupedMaxHeight = (groupedVisibleRows + 1) * groupedRowHeight;
const groupedScroll: TableProps['scroll'] = {
  type: 'virtual',
  isFixedRowHeight: true,
  rowHeight: groupedRowHeight,
  threshold: groupedVisibleRows,
  bufferSize: 4,
};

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
    /** 使用全局调试聚合视图的表格列宽、样式与虚拟滚动加载。 */
    groupedDebug: Boolean,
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
    // TDesign 会写入虚拟行索引，复制行对象以隔离复用同一份数据的平铺视图。
    const tableRows = computed(() =>
      props.groupedDebug ? sorted.value.map(row => ({ ...row })) : sorted.value.slice(0, limit.value)
    );
    const tableKey = Symbol();
    const setDetailRows = (rows: ResultRow[]) => props.alertDetails.setRows(tableKey, rows);
    const observeRow = props.groupedDebug ? useVisibleResultRows(tableRows, setDetailRows) : undefined;
    const container = useTemplateRef<HTMLElement>('resultTable');

    if (observeRow) {
      watch(
        sorted,
        () => {
          const scroller = container.value?.querySelector('.t-table__content');
          if (scroller) scroller.scrollTop = 0;
        },
        { flush: 'post' }
      );
    } else {
      onMounted(() => setDetailRows(tableRows.value));
      watch(tableRows, setDetailRows, { flush: 'post' });
    }
    onBeforeUnmount(() => setDetailRows([]));
    watch(
      () => props.rows,
      () => {
        reset();
        emit('closeAlertContent');
      }
    );
    watch(sort, () => emit('closeAlertContent'));
    return { t, store, sort, tableRows, observeRow, limit, hasTimes, loadingMore, loadMore };
  },
  render() {
    const { t, store, groupedDebug } = this;
    const virtualScrolling = groupedDebug && this.rows.length > groupedVisibleRows;
    const defaultNameWidth = this.history ? '17%' : this.flat ? '32.23%' : '24%';
    /** 按抽屉当前选择的时区格式化秒级时间。 */
    const formatTime = (time: number) => dayjs.unix(time).tz(this.timezone).format('YYYY-MM-DD HH:mm:ss');
    /** 表格列定义，按平铺与历史视图追加额外列 */
    const columns: TableProps['columns'] = [
      {
        colKey: 'name',
        title: t('告警名称'),
        width: groupedDebug ? '35.2%' : defaultNameWidth,
        minWidth: 180,
        cell: (_, { row }) => {
          const link = (
            <a
              class={['ag-alert-name', `level-${row.sample.severity}`]}
              v-overflow-tips={{ theme: 'dark text-wrap', allowHTML: false }}
              href={getAlarmCenterDetailUrl(row.sample.id, {}, store.bizId)}
              rel='noopener noreferrer'
              target='_blank'
            >
              {row.sample.name}
            </a>
          );
          return this.observeRow ? withDirectives(link, [[this.observeRow, row]]) : link;
        },
      },
      {
        colKey: 'time',
        title: t('告警时间'),
        width: 144,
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
        width: this.history ? 135 : 168,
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
      <div
        ref='resultTable'
        class={[
          'ag-result-table',
          {
            'is-history': this.history,
            'is-grouped-debug': groupedDebug,
            'has-inner-scroll': virtualScrolling,
          },
        ]}
      >
        <PrimaryTable
          v-slots={{
            empty: () => (
              <EmptyStatus
                textMap={{ empty: t(groupedDebug ? '当前页签暂无可展示告警' : '当前范围内暂无命中') }}
                type='empty'
              />
            ),
          }}
          columns={columns}
          data={this.tableRows}
          height={virtualScrolling ? groupedMaxHeight : undefined}
          maxHeight={virtualScrolling ? groupedMaxHeight : undefined}
          needCustomScroll={false}
          rowKey='key'
          scroll={virtualScrolling ? groupedScroll : undefined}
          sort={this.sort}
          onSortChange={value => {
            this.sort = value;
          }}
        />
        {!groupedDebug && this.rows.length > pageSize && (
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
