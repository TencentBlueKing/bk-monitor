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


import { tableCell, tablePagination, updateTablePage } from '@/shared/ui/table/table-state';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useGlobalsStore } from '@/app/state/domains/globals-store';
import { useCollectionStore } from '@/app/state/domains/collection-store';


import { Table as TTable, Button as TButton, Checkbox as TCheckbox, CheckboxGroup as TCheckboxGroup } from 'tdesign-vue-next';

import { MessagePlugin as TDesignMessage } from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';

import { Component, Prop, Watch, Emit } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { Dialog, Table } from 'tdesign-vue-next';

import EmptyStatus from '@/shared/ui/empty-status/index.vue';

import './index.scss';

interface IProps {
  modelValue?: boolean;

  // Public props/events already installed by the source decorators.
  "onSyncExport"?: () => void;
}

const { $i18n } = window.mainComponent;

@Component({
  components: { Dialog, Table },
  emits: ['update:modelValue', 'sync-export'],
})
export default class IndexImportModal extends tsc<IProps> {
  @Prop(Boolean) modelValue!: boolean;

  get localIsShowValue() {
    return this.modelValue;
  }

  set localIsShowValue(value: boolean) {
    this.updateVisibility(value);
  }

  @Emit('update:modelValue')
  updateVisibility(_value: boolean) {}

  syncTypeList = [
    { name: $i18n.t('同步源日志信息'), id: 'source_log_info' },
    { name: $i18n.t('同步字段清洗配置'), id: 'field_clear_config' },
    { name: $i18n.t('同步存储配置'), id: 'storage_config' },
    { name: $i18n.t('同步采集目标'), id: 'acquisition_target' },
  ];
  syncType = ['source_log_info'];
  isTableLoading = false;
  submitLoading = false;
  collectList = [];
  tableFailed = false;
  keyword = '';
  searchKeyword = '';
  currentCheckImportID = null;
  pagination = {
    current: 1,
    count: 0,
    limit: 10,
    limitList: [10, 20, 50],
  };

  get etlConfigList() {
    return (useGlobalsStore().globalsData?.etl_config as { id: string; name: string }[] | undefined) || [];
  }

  get collectShowList() {
    let collect = this.collectList;
    if (this.keyword) {
      collect = collect.filter(item =>
        item.collector_config_name.toString().toLowerCase().includes(this.keyword.toLowerCase()),
      );
    }
    this.changePagination({ count: collect.length });
    const { current, limit } = this.pagination;

    const startIndex = (current - 1) * limit;
    const endIndex = current * limit;
    return collect.slice(startIndex, endIndex);
  }

  @Watch('localIsShowValue')
  handleIsShowChange(val: unknown) {
    if (val) {
      this.requestData();
    }
  }

  @Emit('sync-export')
  handleExport() {
    this.closeDialog();
    return;
  }

  handleCollectPageChange(current: unknown) {
    this.changePagination({ current });
  }
  handleCollectLimitChange(limit: unknown) {
    this.changePagination({ limit, current: 1 });
  }
  changePagination(pagination = {}) {
    Object.assign(this.pagination, pagination);
  }
  handleSearchChange(val: string) {
    if (val === '') {
      this.changePagination({ current: 1 });
      this.keyword = '';
      this.searchKeyword = '';
    }
  }
  search() {
    this.changePagination({ current: 1 });
    this.keyword = this.searchKeyword;
  }
  closeDialog() {
    this.localIsShowValue = false;
    this.dialogValueChange(false);
  }
  dialogValueChange(v: unknown) {
    if (!v) {
      this.syncType = ['source_log_info'];
      this.currentCheckImportID = null;
      this.keyword = '';
      this.searchKeyword = '';
    }
  }
  requestData() {
    if (this.isTableLoading) return;
    this.isTableLoading = true;
    this.tableFailed = false;
    const ids = this.$route.query.ids as string; // 根据id来检索
    const collectorIdList = ids ? decodeURIComponent(ids) : [];
    this.collectList.length = 0;
    this.collectList = [];
    ServicesInstance.collect.getAllCollectors({
        query: {
          bk_biz_id: useApplicationStore().bkBizId,
          collector_id_list: collectorIdList,
          have_data_id: 1,
          not_custom: 1,
        },
      })
      .then((res: { data: any; }) => {
        const { data } = res;
        if (data?.length) {
          this.collectList = data.map((item: { collector_config_id: any; collector_config_name: any; storage_display_name: any; etl_config: any; retention: any; params: any; bk_data_id: any; }) => {
            const {
              collector_config_id,
              collector_config_name: collectorConfigName,
              storage_display_name: storageDisplayName,
              etl_config: etlConfig,
              retention,
              params,
              bk_data_id,
            } = item;
            let paths: string[] = [];
            try {
              const value = JSON.parse(this.pythonDictString(params));
              paths = value?.paths ?? [];
            } catch (e) {
              console.error(e);
            }
            return {
              bk_data_id,
              collector_config_id,
              collector_config_name: collectorConfigName || '--',
              storage_display_name: storageDisplayName || '--',
              retention: retention ? `${retention}${$i18n.t('天')}` : '--',
              paths: paths?.join('; ') ?? '',
              etl_config: this.etlConfigList.find((newItem: { id: any; }) => newItem.id === etlConfig)?.name ?? '--',
            };
          });
        }
      })
      .catch(() => {
        this.tableFailed = true;
      })
      .finally(() => {
        this.isTableLoading = false;
      });
  }
  pythonDictString(pythonString: string) {
    return pythonString
      .replace(/'/g, '"') // 将单引号替换为双引号
      .replace(/None/g, 'null') // 将 None 替换为 null
      .replace(/True/g, 'true') // 将 True 替换为 true
      .replace(/False/g, 'false'); // 将 False 替换为 false
  }
  getCheckedStatus(row: { collector_config_id: null; }) {
    return row.collector_config_id === this.currentCheckImportID;
  }
  handleRowCheckChange(row: { collector_config_id: null; }) {
    if (this.currentCheckImportID === row.collector_config_id) {
      this.currentCheckImportID = null;
      return;
    }
    this.currentCheckImportID = row.collector_config_id;
  }
  handleConfirmDialog() {
    if (this.submitLoading || this.isTableLoading) return;

    const collectID = this.currentCheckImportID;
    const syncType = [...this.syncType];
    if (!(collectID && syncType.length)) {
      if (!collectID) {
        TDesignMessage("error", { content: $i18n.t('请选择目标索引集') });
      }
      if (!syncType.length) {
        setTimeout(() => {
          TDesignMessage("error", { content: $i18n.t('请选择需要同步的配置') });
        }, 100);
      }
      return;
    }
    this.submitLoading = true;
    ServicesInstance.collect.details({
        params: {
          collector_config_id: collectID,
        },
      })
      .then((res: { data: any; }) => {
        if (res.data) {
          const collect = res.data;
          const isPhysics = collect.environment !== 'container';
          if (collect.collector_scenario_id !== 'wineventlog' && isPhysics && collect?.params.paths) {
            collect.params.paths = collect.params.paths.map((item: unknown) => ({ value: item }));
          }
          useCollectionStore().updateExportCollectObj({
            collectID,
            syncType,
            collect,
          });
          this.handleExport();
        }
      })
      .catch((err: unknown) => {
        console.warn(err);
      })
      .finally(() => {
        this.submitLoading = false;
      });
  }

  render() {
    const spanSlot = {
      default: ({ row, column }) => (
        <div
          class='title-overflow'
          v-log-overflow-tips
        >
          <span>{row[column.property] || '--'}</span>
        </div>
      ),
    };
    const checkBoxSlot = {
      default: ({ row }) => (
        <div class='import-check-box'>
          <TCheckbox
            class='group-check-box'
            checked={this.getCheckedStatus(row)}
          />
        </div>
      ),
    };
    return (
      <t-dialog
        closeBtn={!this.submitLoading}
        v-slots={{
          footer: () => (
            <>
              <TButton theme='primary' loading={this.submitLoading}
                disabled={this.submitLoading || this.isTableLoading} onClick={this.handleConfirmDialog}>
                {this.$t('确定')}
              </TButton>
              <TButton theme='default' variant='outline' disabled={this.submitLoading} onClick={this.closeDialog}>
                {this.$t('取消')}
              </TButton>
            </>
          ),
        }}
        closeOnOverlayClick={false}
        closeOnEscKeydown={!this.submitLoading}
        dialogClassName={'index-import-modal'}
        width={1200}
        top={100}
        attach={'body'}
        visible={this.localIsShowValue}
        header={this.$t('索引配置导入')}
        onClose={() => { this.localIsShowValue = false; (this.dialogValueChange)(false); }}
      >
        <div
          class='content'
          aria-busy={this.submitLoading}
          inert={this.submitLoading}
        >
          <t-form required-mark-position='right'
            label-align='top'
            label-width={200}
          >
            <t-form-item required-mark={true}>
              <div class='top-sync-select'>
                <TCheckboxGroup v-model={this.syncType}>
                  {this.syncTypeList.map(item => (
                    <TCheckbox
                      key={item.id}
                      style='margin-right: 24px;'
                      value={item.id}
                    >
                      {item.name}
                    </TCheckbox>
                  ))}
                </TCheckboxGroup>
                <t-input
                  v-model={this.searchKeyword}
                  placeholder={$i18n.t('搜索名称')}
                  v-slots={{ suffix: () => <i class='bk-icon icon-search' /> }}
                  onChange={this.handleSearchChange}
                  onEnter={this.search}
                />
              </div>
            </t-form-item>
            <t-form-item required-mark={false} label={this.$t('请选择目标索引集')}>
              <ManagementListLoading loading={this.isTableLoading}>
                <TTable
                v-slots={{
                  empty: () => !this.isTableLoading && (
                    <div class='bklog-table-empty-region'>
                      <EmptyStatus
                        emptyType={this.tableFailed ? '500' : this.keyword ? 'search-empty' : 'empty'}
                        onOperation={operation => {
                          if (operation === 'refresh') this.requestData();
                          if (operation === 'clear-filter') this.handleSearchChange('');
                        }}
                      />
                    </div>
                  ),
                }}
                data={this.collectShowList}
                class={'bklog-legacy-table'}
                rowKey={'collector_config_id'}
                hover={true}
                pagination={tablePagination(this.pagination, this.pagination.limitList)}
                disableDataPage={true}
                columns={[
                  { colKey: '', title: '', width: '60', cell: tableCell(checkBoxSlot) },
                  { colKey: 'collector_config_name', title: '索引集', cell: tableCell(spanSlot) },
                  { colKey: 'paths', title: '采集路径', cell: tableCell(spanSlot) },
                  { colKey: 'etl_config', title: '采集模式' },
                  { colKey: 'storage_display_name', title: '存储集群', cell: tableCell(spanSlot) },
                  { colKey: 'retention', title: '存储时长' },
                ]}
                onPageChange={next => updateTablePage(this.pagination, next, this.handleCollectPageChange, this.handleCollectLimitChange)}
                onRowClick={({ row }) => (this.handleRowCheckChange)(row)}
              />
              </ManagementListLoading>
            </t-form-item>
          </t-form>
        </div>
      </t-dialog>
    );
  }
}
