/*
 * Tencent is pleased to support the open source community by making BK-LOG 蓝鲸日志平台 available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * BK-LOG 蓝鲸日志平台 is licensed under the MIT License.
 *
 * License for BK-LOG 蓝鲸日志平台:
 * --------------------------------------------------------------------
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
 * and to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial
 * portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT
 * LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN
 * NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
 * WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE
 * SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE
 */


import { tableCell } from '@/shared/ui/table/table-state';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';


import { Table as TTable, Switch as TSwitch } from 'tdesign-vue-next';

import { Button as TButton } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import { asDictionary } from '@/shared/utils/typed-record';

import { Component, Emit, Prop, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';


import { Debounce } from '../../../../../shared/lib/util';
import {
  btnGroupList,
  operatorMapping,
  operatorSelectList,
  tableRowBaseObj,
  type ISelectItem,
  type ITableRowItem,
  type btnType,
} from './type';
import ValidatorInput from './validator-input';

import './index.scss';

type ValidatorInputInstance = { validate: () => Promise<boolean> };

const inputLogStyle = {
  backgroundColor: 'var(--bk-text-strong)',
  height: '82px',
  lineHeight: '24px',
  color: 'var(--bk-text-disabled)',
  borderRadius: '2px',
};

interface LogFilterProps {
  "conditions"?: object;
  "isCloneOrUpdate"?: boolean;
  "onUpdate:conditionsChange"?: (value: {}) => void;
}

@Component
export default class LogFilter extends tsc<LogFilterProps> {
  @Prop({ type: Object, default: () => ({}) }) conditions!: object;
  @Prop({ type: Boolean, default: false }) isCloneOrUpdate!: boolean;

  /** 日志过滤开关 */
  filterSwitcher = false;
  isFirstClickFilterType = true;
  /** 当前过滤的日志类型 字符串或分隔符  */
  activeType: btnType = 'match';
  separator = '|';
  filterData: ITableRowItem[][] = [
    [
      {
        fieldindex: '',
        word: '',
        op: '=',
        tableIndex: 0,
      },
    ],
  ];
  /** 切换数据类型缓存的过滤数据 */
  catchFilterData = asDictionary({
    match: structuredClone(this.filterData),
    separator: structuredClone(this.filterData),
  });
  originalFilterItemSelect: ISelectItem[] = [];
  /** 分隔符原始日志 */
  logOriginal = '';
  logOriginalLoading = false;

  get globalDataDelimiter() {
    return (useGlobalsStore().globalsData?.data_delimiter as { id: string; name: string }[] | undefined) || [];
  }
  get curCollect() {
    return useCollectionStore().curCollect || {};
  }
  /** 是否是字符串类型 */
  get isMatchType() {
    return this.activeType === 'match';
  }

  get shouldWatchValue() {
    return {
      filterData: this.filterData,
      switcher: this.filterSwitcher,
      separator: this.separator,
    };
  }

  get operatorShowSelectList() {
    const showSelect = structuredClone(operatorSelectList);
    for (const el of showSelect) {
      if (this.isMatchType && el.id === 'include') {
        el.id = '=';
      }
      if (!this.isMatchType && el.id === 'eq') {
        el.id = '=';
      }
    }
    return showSelect;
  }

  @Debounce(100)
  @Watch('shouldWatchValue', { immediate: true, deep: true })
  watchShouldWatchValue() {
    this.conditionsChange();
  }

  @Emit('update:conditions-change')
  conditionsChange() {
    return this.getSubmitConditionsData();
  }

  /** 初始化日志过滤table表格 */
  initContainerData() {
    const {
      type,
      separator,
      separator_filters: separatorFilters,
      match_content: matchContent,
      match_type: matchType,
    } = this.conditions as any;
    switch (type) {
      case 'none':
        this.filterSwitcher = false;
        break;
      case 'match':
        this.filterSwitcher = true;
        this.activeType = type;
        /** 旧数据当成一个新table来处理 */
        if (separatorFilters.length) {
          this.filterData = this.splitFilters(separatorFilters);
        } else {
          const op = matchType === 'include' ? matchType : '=';
          this.filterData = [
            [
              {
                fieldindex: '-1',
                word: matchContent,
                op,
                tableIndex: 0,
              },
            ],
          ];
        }
        break;
      case 'separator':
        this.filterSwitcher = true;
        this.activeType = type;
        this.separator = separator || '|';
        this.filterData = this.splitFilters(separatorFilters);
        this.isCloneOrUpdate && this.getLogOriginal();
        break;
      default:
        break;
    }
  }
  /** 设置过滤分组 */
  splitFilters(filters: ITableRowItem[]) {
    const groups: ITableRowItem[][] = [];
    let currentGroup: ITableRowItem[] = [];

    filters.forEach((filter, index) => {
      const mappingFilter = {
        ...filter,
        op: operatorMapping[filter.op] ?? filter.op, // 映射操作符
        tableIndex: groups.length, // 表格下标
      };
      currentGroup.push(mappingFilter);
      // 检查下一个 filter
      if (filters[index + 1]?.logic_op === 'or' || index === filters.length - 1) {
        groups.push(currentGroup);
        currentGroup = [];
      }
    });
    if (currentGroup.length > 0) {
      groups.push(currentGroup);
    }

    return groups;
  }
  /** 删除分组 */
  handleClickDeleteGroup(index: number) {
    if (this.filterData.length === 1) {
      return;
    }
    this.filterData.splice(index, 1);
    this.filterData.forEach((fItem, fIndex) => {
      for (const item of fItem) {
        item.tableIndex = fIndex;
      }
    });
  }
  /** 新增分组 */
  handleClickNewGroupBtn() {
    // if (this.filterData.length >= 10) {
    //   return;
    // }
    this.filterData.push([{ ...tableRowBaseObj, tableIndex: this.filterData.length }]);
  }
  /** 组内新增 */
  handleAddNewSeparator(rowIndex: number, tableIndex: number, operateType = 'add') {
    const currentGroup = this.filterData[tableIndex];
    if (operateType === 'add') {
      currentGroup.push({ ...tableRowBaseObj, tableIndex });
    } else {
      if (currentGroup.length === 1) {
        return;
      }
      currentGroup.splice(rowIndex, 1);
    }
  }
  /** 切换类型 */
  handleClickFilterType(type: btnType) {
    this.catchFilterData[this.activeType] = this.filterData;
    this.filterData = this.catchFilterData[type];
    this.activeType = type;
    if (this.isCloneOrUpdate && this.isFirstClickFilterType && type === 'separator') {
      this.isFirstClickFilterType = false;
      this.getLogOriginal(false);
    }
  }
  /** 输入框内数据Form验证 */
  async inputValidate() {
    if (!this.filterSwitcher) {
      return true;
    }
    let isCanSubmit = true;

    for (const [fIndex, fItem] of Object.entries(this.filterData)) {
      const container = this.$refs[`filterTableRef-${fIndex}`] as any;
      for (let iIndex = 0; iIndex < fItem.length; iIndex++) {
        let matchNotError = true;

        if (this.activeType === 'separator') {
          // 字符串类型过滤暂时无过滤参数（全文）
          matchNotError = await (container?.$refs[`match-${fIndex}-${fIndex}-${iIndex}`] as ValidatorInputInstance)?.validate();
        }
        const valueNotError = await (container?.$refs[`value-${fIndex}-${fIndex}-${iIndex}`] as ValidatorInputInstance)?.validate();
        if (isCanSubmit) {
          isCanSubmit = matchNotError && valueNotError;
        }
      }
    }
    if (isCanSubmit) {
      return true;
    }
    throw new Error('false');
  }

  /** 获取提交所需的conditions数据 */
  getSubmitConditionsData() {
    const filterData = this.filterData.map(fItem => fItem.filter(item => !!item.word));

    const submitData = filterData
      .filter(item => !!item.length)
      .map((fItem, fIndex) => {
        const newData = (fItem as any).map((item: ITableRowItem, index: number) => {
          const { tableIndex: _tableIndex, ...reset } = item;
          // 将数组中第一组的内容为and，后面的分组第一个logic_op参数为or来区分组与组
          return { ...reset, logic_op: fIndex === 0 || index !== 0 ? 'and' : 'or' };
        });
        return newData;
      });
    let submitFlatData = submitData.flat();
    if (this.isMatchType) {
      submitFlatData = submitFlatData.map(item => ({ ...item, fieldindex: '-1' }));
    }
    let conditions = {};
    if (this.filterSwitcher && submitFlatData.length) {
      conditions = {
        separator: this.separator,
        separator_filters: submitFlatData,
        type: this.activeType,
      };
    } else {
      conditions = { type: 'none' };
    }
    return conditions;
  }
  /** 获取分隔符调试的原始日志 */
  getLogOriginal(isDebug = true) {
    ServicesInstance.source.dataList(
        {
          params: {
            collector_config_id: this.curCollect.collector_config_id,
          },
        },
        {
          catchIsShowMessage: false,
        },
      )
      .then(res => {
        if (res.data?.length) {
          const firstData = res.data[0];
          this.logOriginal = firstData.etl.data || '';
          if (this.logOriginal && isDebug) {
            this.logOriginDebug();
          }
        }
      })
      .catch(() => {});
  }

  /** 获取分隔符调试后的下拉框 */
  async logOriginDebug() {
    try {
      this.logOriginalLoading = true;
      const res = await ServicesInstance.clean.getEtlPreview({
        data: {
          etl_config: 'bk_log_delimiter',
          etl_params: { separator: this.separator },
          data: this.logOriginal,
          bk_biz_id: useApplicationStore().bkBizId,
        },
      });
      this.originalFilterItemSelect = res.data.fields.map((item: { field_index: any; value: any; }) => ({
        name: `${this.$t('第{n}行', { n: item.field_index })} | ${item.value}`,
        id: String(item.field_index),
        value: item.value,
      }));
    } finally {
      this.logOriginalLoading = false;
    }
  }

  getOperatorDisabled(index: number, tableIndex: number) {
    return index === 0 && this.filterData[tableIndex].length === 1;
  }

  render() {
    const fieldIndexInputSlot = (groupid: number) => {
      return {
        default: ({ $index, row }: { $index: number; row: ITableRowItem }) => (
          <ValidatorInput
            ref={`match-${groupid}-${row.tableIndex}-${$index}`}
            value={row.fieldindex}
            onChange={value => { row.fieldindex = value; }}
            activeType={this.activeType}
            inputType={'number'}
            originalFilterItemSelect={this.originalFilterItemSelect}
            placeholder={this.$t('请输入列数')}
            rowData={row}
            tableIndex={row.tableIndex}
          />
        ),
      };
    };
    const valueInputSlot = (groupId: number) => {
      return {
        default: ({ $index, row }: { $index: number; row: ITableRowItem }) => (
          <div>
            <ValidatorInput
              ref={`value-${groupId}-${row.tableIndex}-${$index}`}
              value={row.word}
              onChange={value => { row.word = value; }}
              activeType={this.activeType}
              placeholder={['regex', 'nregex'].includes(row.op) ? this.$t('支持正则匹配，如18*123') : this.$t('请输入')}
              rowData={row}
            />
          </div>
        ),
      };
    };
    const selectSlot = {
      default: ({ row }: { row: ITableRowItem }) => (
        <div class='table-select'>
          <t-select
            popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
            v-model={row.op}
            clearable={false}
          >
            {() => this.operatorShowSelectList.map(option => (
              <t-option
                value={option.id}
                key={option.id}
                label={String(option.name ?? option.id ?? '')}
              />
            ))}
          </t-select>
        </div>
      ),
    };
    const operatorSlot = {
      default: ({ $index, row }: { $index: number; row: ITableRowItem }) => (
        <div class='table-operator'>
          <i
            class='bk-icon icon-plus-circle-shape'
            onClick={() => this.handleAddNewSeparator($index, row.tableIndex, 'add')}
          />
          <i
            class={['bk-icon icon-minus-circle-shape', { disabled: this.getOperatorDisabled($index, row.tableIndex) }]}
            onClick={() => this.handleAddNewSeparator($index, row.tableIndex, 'delete')}
          />
        </div>
      ),
    };

    return (
      <div class='log-filter-container'>
        <div class='switcher-container'>
          <TSwitch
            v-model={this.filterSwitcher}
            size='large'

          />
          <div class='switcher-tips'>
            <i class='bk-icon icon-info-circle' />
            <span>{this.$t('仅保留命中以下规则的日志，未命中将被丢弃。')}</span>
          </div>
        </div>
        {this.filterSwitcher && (
          <div class='filter-table-container'>
            <div class='bk-button-group' data-bklog-button-group='connected'>
              {btnGroupList.map(item => (
                <TButton
                  key={item.id}
                  aria-pressed={this.activeType === item.id}
                  size='small'
                  onClick={() => this.handleClickFilterType(item.id as btnType)}
                >
                  {item.name}
                </TButton>
              ))}
            </div>
            {!this.isMatchType && (
              <div>
                <div class='separator-select'>
                  <t-select
                    popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                    v-model={this.separator}
                    clearable={false}
                  >
                    {() => this.globalDataDelimiter.map((option: { id: any; name: any; }) => (
                      <t-option
                        value={option.id}
                        key={option.id}
                        label={String(option.name ?? option.id ?? '')}
                      />
                    ))}
                  </t-select>
                  <TButton
                    disabled={!(this.logOriginal && this.separator) || this.logOriginalLoading}
                    loading={this.logOriginalLoading}
                    theme='primary'
                    onClick={() => this.logOriginDebug()}
                  >
                    {this.$t('调试')}
                  </TButton>
                </div>
                <div class='input-style'>
                  <t-textarea
                    style={{ ...inputLogStyle }}
                    v-model={this.logOriginal}
                    placeholder={this.$t('请输入日志样例')}
                    autosize={{ minRows: 3, maxRows: 3 }}
                  />
                </div>
              </div>
            )}
            {this.filterData.map((item, index) => (
              <div
                key={`${index}-${item}`}
                class='filter-group-table-container'
              >
                <div class='group-table-head'>
                  <span>{this.$t('第{n}组', { n: index + 1 })}</span>
                  <i
                    class='bk-icon icon-delete'
                    onClick={() => this.handleClickDeleteGroup(index)}
                  />
                </div>
                <TTable
                  ref={`filterTableRef-${index}`}
                  data={item}
                  class={'bklog-legacy-table'}
                  rowKey={'id'}
                  hover={true}
                  bordered={true}
                  columns={[
                    ...(!this.isMatchType ? [{ colKey: 'fieldindex', title: this.$t('过滤参数'), cell: tableCell(fieldIndexInputSlot(index)) }] : []),
                    { colKey: 'op', title: this.$t('操作符'), cell: tableCell(selectSlot) },
                    { colKey: 'word', title: 'Value', cell: tableCell(valueInputSlot(index)) },
                    { colKey: 'column-4', title: this.$t('操作'), width: '95', cell: tableCell(operatorSlot) },
                  ]}
                />
              </div>
            ))}
            <div
              class='add-new-group-btn'
              onClick={() => this.handleClickNewGroupBtn()}
            >
              <i class='bk-icon icon-plus-line' />
              <span>{this.$t('新增过滤组')}</span>
            </div>
          </div>
        )}
      </div>
    );
  }
}
