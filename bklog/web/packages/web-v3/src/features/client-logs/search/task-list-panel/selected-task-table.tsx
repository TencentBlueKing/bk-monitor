/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import { Button as TButton, Table, type PrimaryTableCol } from 'tdesign-vue-next';

import { computed, defineComponent } from 'vue';

import type { LogItem } from '../types';
import { formatTimeZoneString } from '@/shared/global/utils/time';
import { t } from '@/shared/composables/use-locale';

export default defineComponent({
  name: 'SelectedTaskTable',
  props: {
    /** 当前批量选中的任务 */
    items: {
      type: Array as () => LogItem[],
      default: () => [],
    },
    /** 悬停浮层使用紧凑的月日时分格式 */
    compact: {
      type: Boolean,
      default: false,
    },
    /** 是否显示逐项移出操作 */
    removable: {
      type: Boolean,
      default: false,
    },
    /** 搜索使用的时区，与页面其他时间展示保持一致 */
    timezone: {
      type: String,
      default: '',
    },
  },
  /** 移出所选任务，由上层维护勾选状态 */
  emits: ['remove'],
  setup(props, { emit }) {
    /** 两种来源均以处理完成时间作为采集时间，UTC 值转换到当前搜索时区 */
    const getCollectionTime = (item: LogItem) => {
      if (!item.processed_at) return '--';
      const format = props.compact ? 'MM-DD HH:mm' : 'YYYY-MM-DD HH:mm:ss';
      return formatTimeZoneString(item.processed_at, props.timezone, format, false);
    };

    /** 仅当表格位于悬停浮层中时，将溢出提示挂在浮层内，避免鼠标移入提示时浮层关闭 */
    const getOverflowTipsContainer = (reference: HTMLElement) =>
      reference.closest('.task-selection-popover-root') || document.body;

    const columns = computed<PrimaryTableCol[]>(() => {
      const cols: PrimaryTableCol[] = [
        {
          colKey: 'processed_at',
          title: t('采集时间'),
          width: props.compact ? 100 : 160,
          cell: (_, { row }) => getCollectionTime(row as LogItem),
        },
        {
          colKey: 'file_name',
          title: t('任务'),
          minWidth: props.compact ? 200 : 220,
          cell: (_, { row }) => (
            <span class='selected-task-name' v-log-overflow-tips={{ appendTo: getOverflowTipsContainer }}>
              {row.file_name}
            </span>
          ),
        },
      ];
      if (props.removable) {
        cols.push({
          colKey: 'remove',
          width: 64,
          align: 'center',
          className: 'selected-task-remove-cell',
          cell: (_, { row }) => (
            <TButton
              class='selected-task-remove'
              theme='primary'
              variant='text'
              onClick={() => emit('remove', row as LogItem)}
            >
              {t('移出')}
            </TButton>
          ),
        });
      }
      return cols;
    });

    return () => (
      <Table
        class='selected-task-table'
        columns={columns.value}
        data={props.items}
        maxHeight={320}
        rowKey='selectionKey'
        empty={() => []}
        hover
      />
    );
  },
});
