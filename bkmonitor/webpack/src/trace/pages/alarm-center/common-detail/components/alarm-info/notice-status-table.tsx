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
import { type PropType, computed, defineComponent } from 'vue';

import { type TdPrimaryTableProps, PrimaryTable } from '@blueking/tdesign-ui';
import { useI18n } from 'vue-i18n';

import type { NoticeRow, NoticeTable } from '../../../services/notice-detail';

import './notice-status-table.scss';

export default defineComponent({
  name: 'NoticeStatusTable',
  props: {
    tableData: { type: Array as PropType<NoticeRow[]>, required: true },
    tableColumns: { type: Array as PropType<NoticeTable['tableColumns']>, required: true },
  },
  setup(props) {
    const { t } = useI18n();
    const statusIcons = new Map([
      ['失败', 'notice-failed'],
      ['成功', 'notice-success'],
    ]);
    const columns = computed<TdPrimaryTableProps['columns']>(() => {
      const channels: TdPrimaryTableProps['columns'] = props.tableColumns.map(({ prop, label }) => ({
        colKey: `channel-${prop}`,
        title: label,
        align: 'center',
        cell: (_h, { row }) => {
          const status: NoticeRow['channels'][string] = row.channels[prop];
          const icon = statusIcons.get(status?.label);
          const tip = status?.tip || (icon && status.label);
          return (
            <div class='cell'>
              <span
                class={icon}
                v-bk-tooltips={{
                  allowHTML: false,
                  extCls: 'notice-status-tooltips-w200',
                  content: tip,
                  placements: ['top'],
                  disabled: !tip,
                }}
                aria-label={icon ? status.label : undefined}
                role={icon ? 'img' : undefined}
              >
                {!icon && (status?.label || '--')}
              </span>
            </div>
          );
        },
      }));
      return [
        {
          colKey: 'target',
          title: t('通知对象'),
          cell: (_h, { row }) => (
            <div class='cell'>
              {row.target
                ? String(row.target)
                    .split(',')
                    .map((id, index) => (
                      <span key={index}>
                        {index > 0 && '、'}
                        <bk-user-display-name user-id={id.trim()} />
                      </span>
                    ))
                : '--'}
            </div>
          ),
        },
        ...channels,
      ];
    });

    return {
      columns,
    };
  },
  render() {
    return (
      <div class='trace-notice-status-table'>
        <PrimaryTable
          bordered={false}
          columns={this.columns}
          data={this.tableData}
          rowKey='target'
        />
      </div>
    );
  },
});
