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

import { type PropType, computed, defineComponent, reactive, shallowRef, watch } from 'vue';

import { type TdPrimaryTableProps, PrimaryTable } from '@blueking/tdesign-ui';
import { Dialog, Select } from 'bkui-vue';
import dayjs from 'dayjs';
import { useI18n } from 'vue-i18n';

import NoticeStatusDetail from './notice-status-detail';

import type { ActionTableItem } from '../../../typings';

import './alarm-status-dialog.scss';
const NOTICE = 'notice';
export default defineComponent({
  name: 'AlarmStatusDialog',
  props: {
    show: {
      type: Boolean,
      default: false,
    },
    actions: {
      type: Array as PropType<ActionTableItem[]>,
      default: () => [],
    },
    total: {
      type: Number,
      default: 0,
    },
    alarmBizId: {
      type: [Number, String],
      default: null,
    },
  },
  emits: {
    'update:show': (val: boolean) => typeof val === 'boolean',
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const localActions = shallowRef<ActionTableItem[]>([]); // 告警列表
    const actionStatusMap = {
      success: window.i18n.t('成功'),
      failure: window.i18n.t('失败'),
    };
    const curHandleData = reactive({
      operator: [],
      type: '',
      check: '',
      operateTargetString: '',
      statusTip: '',
    });
    const checkedCount = shallowRef<number | string>(''); // 当前选中的
    const isNotice = shallowRef(false);

    const list = computed(() => {
      return localActions.value.map((item, index) => ({
        id: item.id,
        name: `${t('第 {n} 次', { n: props.total - index })}（${dayjs
          .tz(item.create_time * 1000)
          .format('YYYY-MM-DD HH:mm:ss')}）`,
      }));
    });

    const curTableTable = computed(() => {
      return [
        {
          operator: curHandleData.operator, // 负责人
          check: curHandleData.check, // 执行状态
          operateTargetString: curHandleData.operateTargetString, // 执行对象
          type: curHandleData.type, // 套餐类型
          statusTip: curHandleData.statusTip, // 失败是展示tips
        },
      ];
    });

    const handleSelected = id => {
      checkedCount.value = id;
      const temp = localActions.value.find(item => item.id === id);
      isNotice.value = temp?.action_plugin_type === NOTICE;
      if (isNotice.value) return;
      curHandleData.operator = temp?.operator; // 负责人
      curHandleData.type = temp?.action_plugin.name; // 套餐类型
      curHandleData.check = temp?.status; // 执行状态   operate_target_string
      curHandleData.operateTargetString = temp?.operate_target_string; // 执行对象
      curHandleData.statusTip = temp?.status_tips || '';
    };

    const tableColumns = shallowRef<TdPrimaryTableProps['columns']>([
      {
        colKey: 'type',
        title: t('套餐类型'),
      },
      {
        colKey: 'operateTargetString',
        title: t('执行对象'),
      },
      {
        colKey: 'operator',
        title: t('负责人'),
        cell: (_h, { row }) => {
          return row.operator?.map?.((id, index) => [
            <bk-user-display-name
              key={id}
              user-id={id}
            />,
            index < row?.operator?.length - 1 ? ';' : '',
          ]);
        },
      },
      {
        colKey: 'check',
        title: t('执行状态'),
        cell: (_h, { row }) => {
          return (
            <span
              class={['action-status', row.check]}
              v-bk-tooltips={{
                content: row.statusTip,
                disabled: row.check !== 'failure',
                width: 200,
                allowHtml: false,
                html: false,
                allowHTML: false,
              }}
            >
              {actionStatusMap[row.check]}
            </span>
          );
        },
      },
    ]);
    const getTableComponent = () => {
      return (
        <PrimaryTable
          class='table-wrap'
          bordered={false}
          columns={tableColumns.value}
          data={curTableTable.value}
        />
      );
    };

    const handleShowChange = (val: boolean) => {
      emit('update:show', val);
    };

    watch(
      () => [props.show, props.actions, props.alarmBizId],
      () => {
        if (!props.show) return;
        localActions.value = structuredClone(props.actions);
        isNotice.value = false;
        if (localActions.value.length) {
          handleSelected(localActions.value[localActions.value.length - 1].id);
        }
      },
      { immediate: true }
    );

    return {
      checkedCount,
      isNotice,
      list,
      handleShowChange,
      handleSelected,
      getTableComponent,
    };
  },
  render() {
    return (
      <Dialog
        width={800}
        class='alarm-status-dialog-wrap'
        header-position='left'
        isShow={this.show}
        mask-close={true}
        title={this.$t('告警状态详情')}
        onUpdate:isShow={this.handleShowChange}
      >
        <div>
          <div class='handle-status-content'>
            <div class='handle-row'>
              <div class='handel-label'>{this.$t('处理次数')}</div>
              <Select
                class='count-select'
                v-model={this.checkedCount}
                clearable={false}
                displayKey='name'
                idKey='id'
                list={this.list}
                onChange={v => this.handleSelected(v)}
              />
            </div>
            <div class='handle-label mb16'>{this.$t('处理明细')}</div>
            {this.show &&
              (this.isNotice ? (
                <NoticeStatusDetail
                  bizId={Number(this.alarmBizId)}
                  parentId={String(this.checkedCount)}
                />
              ) : (
                this.getTableComponent()
              ))}
          </div>
        </div>
      </Dialog>
    );
  },
});
