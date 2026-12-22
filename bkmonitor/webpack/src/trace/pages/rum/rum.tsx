/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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
import { computed, defineComponent } from 'vue';

import { Button, SearchSelect, Tag } from 'bkui-vue';
import { useI18n } from 'vue-i18n';
import { useRouter } from 'vue-router';

import CommonTable from '../alarm-center/components/alarm-table/components/common-table/common-table';
import { renderRumTableSkeletonCell } from './components/rum-content-skeleton';
import RumLoadStatus from './components/rum-load-status';
import { useRumList } from './hooks/use-rum-list';
import { useRumTable } from './hooks/use-rum-table';
import { METRIC_COLUMN_TIPS, METRIC_COLUMN_TITLES, SORTABLE_METRIC_KEYS } from './typings/home';
import CommonHeader from '@/components/common-header/common-header';
import EmptyStatus from '@/components/empty-status/empty-status';
import { isEn } from '@/i18n/i18n';
import HasData from '@/static/img/rum/has-data.svg';
import NoData from '@/static/img/rum/no-data.svg';
import Plus from '@/static/img/rum/plus.svg';
import QuickAccess from '@/static/img/rum/quick-access.svg';
import Web from '@/static/img/rum/web.svg';

import type { BaseTableColumn } from '../trace-explore/components/trace-explore-table/typing';
import type { AccessMode, RumAccessApp } from './typings/access';
import type { RumAppRow } from './typings/home';
import type { BkUiSettings } from '@blueking/tdesign-ui';

import './rum.scss';

const METRIC_API_KEYS = { lcpP75: 'lcp_p75', jsErrorRate: 'js_error_rate', apiFailRate: 'api_fail_rate' };

export default defineComponent({
  name: 'RumList',
  emits: {
    create: (_mode: AccessMode) => true,
    guide: (_app: RumAccessApp) => true,
  },
  setup(_, { emit }) {
    const { t } = useI18n();
    const router = useRouter();
    const list = useRumList();
    const { tableData, metricLoading } = list;
    const table = useRumTable(tableData);

    function openGuide(row: RumAppRow) {
      emit('guide', {
        app_name: row.appName,
        app_alias: row.appAlias,
        bk_biz_id: row.bkBizId,
        permission: row.permission,
      });
    }

    const handleConfigure = (row: RumAppRow) => {
      row.appName?.length &&
        router.push({
          name: 'rumAppConfig',
          params: {
            appName: row.appName,
          },
        });
    };

    const columns = computed<BaseTableColumn[]>(() => {
      const dataStatusFilters = [
        { label: t('有数据'), value: 'normal' },
        { label: t('无数据'), value: 'no_data' },
        { label: t('已禁用'), value: 'disabled' },
      ];
      const metrics: BaseTableColumn[] = SORTABLE_METRIC_KEYS.map(key => ({
        colKey: key,
        title: () => (
          <span
            v-tippy={{
              content: [METRIC_COLUMN_TIPS[key].tip, METRIC_COLUMN_TIPS[key].expression].join(' '),
              delay: [300, 0],
              placement: 'top',
            }}
          >
            {t(METRIC_COLUMN_TITLES[key])}
          </span>
        ),
        width: isEn ? 146 : 128,
        sorter: true,
        cellRenderer: (row: RumAppRow) => {
          if (metricLoading.value[METRIC_API_KEYS[key]]) return renderRumTableSkeletonCell(key, 0);
          const metric = row[key];
          return <span class={['rum-metric', `rum-metric--${metric.tier}`]}>{metric.display}</span>;
        },
      }));
      return [
        {
          colKey: 'appName',
          title: t('应用'),
          minWidth: 220,
          cellEllipsis: false,
          cellRenderer: (row: RumAppRow) => (
            <div class='rum-app-name-cell'>
              <span class='rum-app-icon'><img alt='' src={Web} /></span>
              <div class='rum-app-name-text'>
                <div class='rum-app-alias' v-overflow-tips>{row.appAlias || row.appName}</div>
                <div class='rum-app-domain' v-overflow-tips>{row.appName}</div>
              </div>
            </div>
          ),
        },
        {
          colKey: 'appStatus',
          title: t('应用状态'),
          width: isEn ? 166 : 115,
          filter: { type: 'multiple', list: table.appStatusFilters.value, resetValue: [], showConfirmAndReset: true },
          cellRenderer: (row: RumAppRow) => (
            <Tag class={['rum-app-status', { 'is-enabled': row.isEnabled }]}>{row.appStatus}</Tag>
          ),
        },
        {
          colKey: 'description',
          title: t('描述'),
          minWidth: 160,
          cellRenderer: (row: RumAppRow) => <div class='rum-description' v-overflow-tips>{row.description || '--'}</div>,
        },
        ...metrics,
        {
          colKey: 'dataStatus',
          title: t('数据状态'),
          width: isEn ? 176 : 158,
          filter: { type: 'multiple', list: dataStatusFilters, resetValue: [], showConfirmAndReset: true },
          cellRenderer: (row: RumAppRow) => (
            <span class='rum-data-status'>
              {row.dataStatus === 'normal' && <img alt='' src={HasData} />}
              {row.dataStatus === 'no_data' && <img alt='' src={NoData} />}
              <span>{row.dataStatus === 'no_data' ? t('无数据，') : row.dataStatusText}</span>
              {row.dataStatus === 'no_data' && (
                <Button
                  class='rum-op-link'
                  theme='primary'
                  text
                  onClick={() => openGuide(row)}
                >
                  {t('接入指引')}
                </Button>
              )}
            </span>
          ),
        },
        {
          colKey: 'operations',
          title: t('操作'),
          width: isEn ? 98 : 60,
          cellRenderer: (row: RumAppRow) => (
            <Button class='rum-op-link' theme='primary' text onClick={() => handleConfigure(row)}>
              {t('配置')}
            </Button>
          ),
        },
      ];
    });

    const tableSettings: BkUiSettings = {
      fields: [
        { label: t('应用'), field: 'appName', disabled: true },
        { label: t('应用状态'), field: 'appStatus' },
        { label: t('描述'), field: 'description' },
        ...SORTABLE_METRIC_KEYS.map(key => ({ label: t(METRIC_COLUMN_TITLES[key]), field: key })),
        { label: t('数据状态'), field: 'dataStatus' },
        { label: t('操作'), field: 'operations' },
      ],
      disabled: ['appName'],
    };

    return { ...list, ...table, t, columns, tableSettings };
  },
  render() {
    return (
      <div class='rum-page'>
        <CommonHeader
          hideFeature={['gotoOld']}
          refreshImmediate={this.refreshImmediate}
          refreshInterval={this.refreshInterval}
          timeRange={this.timeRange}
          timezone={this.timezone}
          onImmediateRefreshChange={this.handleImmediateRefreshChange}
          onRefreshIntervalChange={this.handleRefreshIntervalChange}
          onTimeRangeChange={this.handleTimeRangeChange}
          onTimezoneChange={this.handleTimezoneChange}
        >
          {{ left: () => <div class='rum-page-title'>{this.t('route-RUM')}</div> }}
        </CommonHeader>
        <div class='rum-content'>
          <div class='rum-card'>
            <div class='rum-toolbar'>
              <Button theme='primary' onClick={() => this.$emit('create', 'manual')}>
                <img alt='' src={Plus} />
                {this.t('新建应用')}
              </Button>
              <Button class='rum-ai-btn' onClick={() => this.$emit('create', 'ai')}>
                <img alt='' src={QuickAccess} />
                <span>{this.t('AI 快速接入')}</span>
              </Button>
              <SearchSelect
                class='rum-search'
                data={this.searchSelectDataSource}
                modelValue={this.searchValues}
                placeholder={this.t('搜索 应用名称、应用别名、应用状态')}
                clearable
                onUpdate:modelValue={this.handleSearchSelectUpdate}
              />
            </div>
            <RumLoadStatus
              error={this.hasError}
              loading={this.loading && !!this.tableData.length}
              onRetry={this.getRumList}
            />
            <CommonTable
              empty={() => this.listError ? null : (
                <EmptyStatus type={this.emptyType} onOperation={this.handleEmptyOperation} />
              )}
              columns={this.columns}
              data={this.tablePageData.rows}
              filterValue={this.filterValue}
              loading={this.loading && !this.tableData.length}
              loadingCell={(column, index) => renderRumTableSkeletonCell(column.colKey, index)}
              pagination={this.tablePageData.pagination}
              rowKey='id'
              sort={this.tableSort}
              tableSettings={this.tableSettings}
              onCurrentPageChange={this.handleCurrentPageChange}
              onFilterChange={this.handleTableFilterChange}
              onPageSizeChange={this.handlePageSizeChange}
              onSortChange={this.handleSortChange}
            />
          </div>
        </div>
      </div>
    );
  },
});
