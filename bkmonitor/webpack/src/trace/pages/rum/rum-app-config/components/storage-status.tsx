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
import { type PropType, computed, defineComponent, shallowRef } from 'vue';

import { Dialog, Input, Message } from 'bkui-vue';
import { byteConvert } from 'monitor-common/utils';
import { useI18n } from 'vue-i18n';

import CommonTable from '../../../alarm-center/components/alarm-table/components/common-table/common-table';
import { renderRumTableSkeletonCell } from '../../components/rum-content-skeleton';
import RumLoadStatus from '../../components/rum-load-status';
import { useRumRequest } from '../../hooks/use-rum-request';
import {
  getFieldInfoData,
  getIndicesInfoData,
  getStorageInfoData,
  updateAppStorageConfig,
} from '../services/app-config';
import EditableField from './editable-field';
import EmptyStatus from '@/components/empty-status/empty-status';
import TextOverflowCopy from '@/components/text-overflow-copy/text-overflow-copy';

import type { BaseTableColumn } from '../../../trace-explore/components/trace-explore-table/typing';
import type {
  IIndicesInfo,
  IRumAppConfig,
  IRumClusterItem,
  IStorageField,
  IStorageInfo,
} from '../../typings/rum-app-config';

import './storage-status.scss';

type LimitField = 'es_number_of_replicas' | 'es_retention' | 'es_shards';
type StorageDraft = Omit<IStorageInfo, LimitField> & Partial<Record<LimitField, number | string>>;

/** 索引信息表格列名映射 */
export const indicesInfoTableColumnKey = {
  Index: 'index',
  Health: 'health',
  Pri: 'pri',
  Rep: 'rep',
  DocsCount: 'docs_count',
  StoreSize: 'store_size',
};

/** 字段信息表格列名映射 */
export const fieldInfoTableColumnKey = {
  FieldName: 'field_name',
  ChFieldName: 'ch_field_name',
  FieldType: 'field_type',
  AnalysisField: 'analysis_field',
  TimeField: 'time_field',
};

/**
 * 存储状态组件
 * 展示存储信息，支持编辑存储配置
 */
export default defineComponent({
  name: 'StorageStatus',
  props: {
    detail: {
      type: Object as PropType<IRumAppConfig>,
      default: () => ({}),
    },
    clusterLoading: Boolean,
    /** ES集群列表 */
    clusterList: {
      type: Array as PropType<IRumClusterItem[]>,
      default: () => [],
    },
  },
  setup(props) {
    const { t } = useI18n();

    const storageRequest = useRumRequest<IStorageInfo>(
      signal =>
        getStorageInfoData(
          {
            bk_biz_id: props.detail.bk_biz_id,
            app_name: props.detail.app_name,
          },
          signal
        ),
      null
    );
    const storageData = computed(() => storageRequest.data.value || ({} as IStorageInfo));
    const storageDataLoading = storageRequest.loading;

    // 集群下拉选项
    const clusterOptions = computed(() => {
      return props.clusterList.map(item => ({ label: item.storage_display_name, value: item.storage_cluster_id }));
    });

    /** 集群 ID 在接口与下拉中可能是 number 或 string */
    const isSameClusterId = (left?: number | string, right?: number | string) =>
      left !== undefined && right !== undefined && String(left) === String(right);

    const findCluster = (clusterId?: number | string) =>
      props.clusterList.find(item => isSameClusterId(item.storage_cluster_id, clusterId));

    const saving = shallowRef(false);
    const adjustment = shallowRef<StorageDraft | null>(null);
    const fields = [
      { key: 'es_retention', name: t('过期天数'), min: 1 },
      { key: 'es_shards', name: t('分片数'), min: 1 },
      { key: 'es_number_of_replicas', name: t('副本数'), min: 0 },
    ] as const;

    /** 仅使用完整且有效的集群上限。副本数上限可以是 0。 */
    const getLimits = (cluster?: IRumClusterItem) => {
      const config = cluster?.setup_config;
      if (!config || props.clusterLoading) return;
      const limits = {
        es_retention: config.retention_days_max,
        es_shards: config.es_shards_max,
        es_number_of_replicas: config.number_of_replicas_max,
      };
      if (fields.every(({ key, min }) => Number.isSafeInteger(limits[key]) && limits[key] >= min)) return limits;
    };
    const currentLimits = computed(() => getLimits(findCluster(storageData.value.es_storage_cluster)));
    const retentionDaysMax = computed(() => currentLimits.value?.es_retention);
    const storageLimitEditable = computed(() => !!currentLimits.value && !saving.value);
    const unavailableMessage = computed(() => t('无法获取该集群的存储上限，请刷新或选择其他集群'));

    const validInteger = (value: number | string, min: number) =>
      /^\d+$/.test(String(value).trim()) && Number.isSafeInteger(Number(value)) && Number(value) >= min;

    const fieldError = (field: LimitField, value: number | string, max: number, switching = false) => {
      const { name, min } = fields.find(item => item.key === field);
      if (!validInteger(value, min)) {
        if (switching) return t('请先补全或修正{name}', { name });
        return min === 0 ? t('填写非负整数') : t('输入正整数');
      }
      if (Number(value) <= max) return '';
      if (switching) return t('当前设置的{name}超过最大值{max}, 请调整后再切换集群', { name, max });
      if (field === 'es_retention') return t('最大自定义天数为{n}天', { n: max });
      return field === 'es_shards' ? `${t('最大分片数不能超过')}${max}` : `${t('最大副本数不能超过')}${max}`;
    };

    /** setup 整组替换存储配置，成功后按请求快照回显，避免不同字段的保存结果相互覆盖。 */
    const saveStorage = async (draft: StorageDraft) => {
      const invalid = fields.find(({ key, min }) => !validInteger(draft[key], min));
      if (invalid) return { isPass: false, msg: t('请先补全或修正{name}', { name: invalid.name }) };
      const snapshot: IStorageInfo = {
        ...draft,
        es_retention: Number(draft.es_retention),
        es_number_of_replicas: Number(draft.es_number_of_replicas),
        es_shards: Number(draft.es_shards),
      };
      saving.value = true;
      try {
        await updateAppStorageConfig({
          bk_biz_id: props.detail.bk_biz_id,
          app_name: props.detail.app_name,
          span_datasource_config: snapshot,
        });
        storageRequest.data.value = snapshot;
        Message({ message: t('修改成功'), theme: 'success' });
        return { isPass: true, msg: '' };
      } catch {
        return { isPass: false, msg: '' };
      } finally {
        saving.value = false;
      }
    };

    /** 无法逐项修正时，保留目标集群的草稿，取消和保存失败都不改变当前配置。 */
    const targetCluster = computed(() => findCluster(adjustment.value?.es_storage_cluster));
    const adjustmentFields = computed(() => {
      const limits = getLimits(targetCluster.value);
      if (!adjustment.value || !limits) return [];
      return fields.map(({ key, name }) => ({
        key,
        name,
        max: limits[key],
        error: fieldError(key, adjustment.value[key], limits[key]),
      }));
    });
    const updateAdjustment = (field: LimitField, value: number | string) => {
      if (adjustment.value && !saving.value) adjustment.value = { ...adjustment.value, [field]: value };
    };
    const cancelAdjustment = () => {
      if (!saving.value) adjustment.value = null;
    };
    const confirmAdjustment = async () => {
      if (!adjustment.value || saving.value || !adjustmentFields.value.length) return;
      if (adjustmentFields.value.some(item => item.error)) return;
      const result = await saveStorage(adjustment.value);
      if (result.isPass) adjustment.value = null;
    };

    const handleFieldChange = async (value: number | string, field: keyof IStorageInfo) => {
      if (saving.value || adjustment.value) {
        if (saving.value) Message({ message: t('保存中...'), theme: 'warning' });
        return { isPass: false, msg: '' };
      }
      const draft = { ...storageData.value, [field]: value };
      if (field === 'es_storage_cluster') {
        const limits = getLimits(findCluster(value));
        if (!limits) return { isPass: false, msg: unavailableMessage.value };
        for (const { key } of fields) {
          const error = fieldError(key, draft[key], limits[key], true);
          if (!error) continue;
          // 历史配置缺少多项时，单项保存仍会缺字段，必须一次补齐。
          if (!currentLimits.value || fields.filter(item => !validInteger(draft[item.key], item.min)).length > 1) {
            adjustment.value = draft;
            // 关闭集群下拉编辑态，由弹窗接管确认，暂不发起保存。
            return { isPass: true, msg: '' };
          }
          Message({ message: error, theme: 'error' });
          return { isPass: false, msg: '' };
        }
      } else if (field === 'es_slice_size') {
        if (Number(value) < 1) return { isPass: false, msg: t('索引切分大小不能小于1') };
      } else {
        if (!currentLimits.value) return { isPass: false, msg: unavailableMessage.value };
        const msg = fieldError(field, value, currentLimits.value[field]);
        if (msg) return { isPass: false, msg };
      }
      return saveStorage(draft);
    };

    /** 判断行数据是否满足筛选条件 */
    const rowMatchesCriteria = (row, c): boolean => {
      const keys = Object.keys(c);
      for (const key of keys) {
        const vals = c[key];
        if (!vals?.length) continue;
        const rv = row[key];
        if (!vals.includes(rv)) return false;
      }
      return true;
    };

    /** 运行状态枚举 */
    const healthMaps = {
      green: t('健康'),
      yellow: t('部分异常'),
      red: t('异常'),
    };
    /** 索引列 */
    const indicesInfoColumns = shallowRef<BaseTableColumn[]>([
      {
        colKey: indicesInfoTableColumnKey.Index,
        title: t('索引'),
        width: 280,
        cellEllipsis: true,
        cellRenderer: (row => {
          return <TextOverflowCopy val={row.index} />;
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
      {
        colKey: indicesInfoTableColumnKey.Health,
        title: t('运行状态'),
        filter: {
          type: 'multiple',
          list: Object.entries(healthMaps).map(([key, value]) => ({ label: value, value: key })),
          resetValue: [],
          showConfirmAndReset: true,
        },
        cellRenderer: (row => {
          return (
            <span class='status-wrap'>
              <span class={['status-icon', `status-${row.health}`]} />
              <span class='status-name'>{healthMaps[row.health]}</span>
            </span>
          );
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
      {
        colKey: indicesInfoTableColumnKey.Pri,
        title: t('主分片'),
        sorter: true,
      },
      {
        colKey: indicesInfoTableColumnKey.Rep,
        title: t('副本分片'),
        sorter: true,
      },
      {
        colKey: indicesInfoTableColumnKey.DocsCount,
        title: t('文档数量'),
        sorter: true,
      },
      {
        colKey: indicesInfoTableColumnKey.StoreSize,
        title: t('存储大小'),
        sorter: true,
        cellRenderer: (row => {
          return <span>{byteConvert(row.store_size)}</span>;
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
    ]);
    /** 索引列表 */
    /** 索引列表数据 */
    const indicesRequest = useRumRequest<IIndicesInfo[]>(
      signal => getIndicesInfoData({ app_name: props.detail.app_name }, signal),
      []
    );
    const indicesInfoData = indicesRequest.data;
    /** 索引表格筛选条件 */
    const indicesTableFilters = shallowRef({});
    /** 索引表格排序条件 */
    const indicesTableSorts = shallowRef('');
    const indicesInfoDataLoading = indicesRequest.loading;
    /** 带筛选和排序的索引表格数据 */
    const indicesTableData = computed(() => {
      const filters = indicesTableFilters.value;
      let tableData = [...indicesInfoData.value];
      if (Object.keys(filters).length) {
        tableData = indicesInfoData.value.filter(r => rowMatchesCriteria(r, filters));
      }
      if (indicesTableSorts.value) {
        const arr = indicesTableSorts.value.split('-');
        tableData = tableData.sort((a, b) => {
          return arr.length === 2 ? b[arr[1]] - a[arr[1]] : a[arr[0]] - b[arr[0]];
        });
      }
      return tableData;
    });
    /** 索引表格筛选变更 */
    const handleIndicesInfoFilterChange = filters => {
      indicesTableFilters.value = filters;
    };
    /** 索引表格排序变更 */
    const handleIndicesSortChange = sorts => {
      indicesTableSorts.value = sorts;
    };

    /** 字段信息 */
    const fieldInfoColumns = computed<BaseTableColumn[]>(() => [
      {
        colKey: fieldInfoTableColumnKey.FieldName,
        title: t('字段名'),
      },
      {
        colKey: fieldInfoTableColumnKey.ChFieldName,
        title: t('别名'),
        cellRenderer: (row => {
          return <span>{row.ch_field_name || '--'}</span>;
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
      {
        colKey: fieldInfoTableColumnKey.FieldType,
        title: t('数据类型'),
        filter: {
          type: 'multiple',
          list: fieldFilterList.value,
          resetValue: [],
          showConfirmAndReset: true,
        },
      },
      {
        colKey: fieldInfoTableColumnKey.AnalysisField,
        title: t('分词'),
        filter: {
          type: 'multiple',
          list: [
            { label: t('是'), value: 'yes' },
            { label: t('否'), value: 'no' },
          ],
          resetValue: [],
          showConfirmAndReset: true,
        },
        cellRenderer: (row => {
          return <span>{row.analysis_field ? t('是') : t('否')}</span>;
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
      {
        colKey: fieldInfoTableColumnKey.TimeField,
        title: t('时间'),
        filter: {
          type: 'multiple',
          list: [
            { label: t('是'), value: 'yes' },
            { label: t('否'), value: 'no' },
          ],
          resetValue: [],
          showConfirmAndReset: true,
        },
        cellRenderer: (row => {
          return <span>{row.time_field ? t('是') : t('否')}</span>;
        }) as unknown as BaseTableColumn['cellRenderer'],
      },
    ]);
    /** 字段信息数据 */
    const fieldsRequest = useRumRequest<IStorageField[]>(
      signal =>
        getFieldInfoData(
          {
            bk_biz_id: props.detail.bk_biz_id,
            app_name: props.detail.app_name,
          },
          signal
        ),
      []
    );
    const fieldInfoData = fieldsRequest.data;
    const fieldInfoDataLoading = fieldsRequest.loading;
    /** 字段表格筛选条件 */
    const filedTableFilters = shallowRef({});
    /** 字段类型筛选列表 */
    const fieldFilterList = computed(() => getFieldFilterList(fieldInfoData.value));
    /** 带筛选的字段表格数据 */
    const fieldTableData = computed(() => {
      const filters = filedTableFilters.value;
      if (!Object.keys(filters).length) return fieldInfoData.value;
      return fieldInfoData.value.filter(r => rowMatchesCriteria(r, filters));
    });
    /**
     * @desc: 获取字段过滤列表
     * @param { Array } list 被处理的列表
     * @returns { Array } 返回值
     */
    const getFieldFilterList = list => {
      const setList = new Set();
      const filterList = [];
      for (const item of list) {
        if (!setList.has(item.field_type) && item.field_type) {
          setList.add(item.field_type);
          filterList.push({
            label: item.field_type,
            value: item.field_type,
          });
        }
      }
      return filterList;
    };

    /** 字段表格筛选变更，将 yes/no 字符串转为布尔值以匹配数据 */
    const handleFieldTableFilterChange = value => {
      const filters = JSON.parse(JSON.stringify(value));
      const booleanField = [fieldInfoTableColumnKey.AnalysisField, fieldInfoTableColumnKey.TimeField];
      for (const key of booleanField) {
        if (value[key]) {
          filters[key] = value[key].map(item => item === 'yes');
        }
      }
      filedTableFilters.value = filters;
    };

    storageRequest.run();
    indicesRequest.run();
    fieldsRequest.run();

    return {
      t,
      storageRequest,
      indicesRequest,
      fieldsRequest,
      storageData,
      storageDataLoading,
      clusterOptions,
      retentionDaysMax,
      storageLimitEditable,
      saving,
      adjustment,
      targetCluster,
      adjustmentFields,
      updateAdjustment,
      cancelAdjustment,
      confirmAdjustment,
      unavailableMessage,
      handleFieldChange,
      indicesInfoColumns,
      indicesInfoDataLoading,
      indicesTableData,
      indicesTableSorts,
      handleIndicesInfoFilterChange,
      handleIndicesSortChange,
      fieldInfoColumns,
      fieldTableData,
      fieldInfoDataLoading,
      handleFieldTableFilterChange,
    };
  },
  render() {
    return (
      <div class='storage-status'>
        <div class='storage-info'>
          <div class='storage-status-title'>{this.t('存储信息')}</div>
          <RumLoadStatus
            error={this.storageRequest.error.value}
            onRetry={this.storageRequest.run}
          />
          {!this.storageRequest.error.value && (
            <div class='storage-status-content'>
              {!this.storageDataLoading && !this.clusterLoading && !this.saving && !this.storageLimitEditable && (
                <div class='storage-limit-tip'>{this.unavailableMessage}</div>
              )}
              <div class='storage-info-row'>
                <div class='storage-info-item'>
                  <EditableField
                    editable={false}
                    label={this.t('存储索引名')}
                    skeletonLoading={this.storageDataLoading}
                    value={this.detail?.es_storage_index_name || '--'}
                  />
                </div>
                <div class='storage-info-item'>
                  <EditableField
                    confirm={v => this.handleFieldChange(v, 'es_storage_cluster')}
                    editable={!this.clusterLoading && !this.saving}
                    label={this.t('存储集群')}
                    options={this.clusterOptions}
                    skeletonLoading={this.storageDataLoading}
                    type='select'
                    value={this.storageData.es_storage_cluster}
                  />
                </div>
              </div>
              <div class='storage-info-row'>
                <div class='storage-info-item'>
                  <EditableField
                    confirm={v => this.handleFieldChange(v, 'es_retention')}
                    editable={this.storageLimitEditable}
                    label={this.t('过期时间')}
                    maxExpired={this.retentionDaysMax ?? 0}
                    skeletonLoading={this.storageDataLoading}
                    suffix={this.t('天')}
                    type='expired'
                    value={this.storageData.es_retention}
                  />
                </div>
                <div class='storage-info-item'>
                  <EditableField
                    confirm={v => this.handleFieldChange(v, 'es_number_of_replicas')}
                    editable={this.storageLimitEditable}
                    label={this.t('副本数')}
                    skeletonLoading={this.storageDataLoading}
                    value={this.storageData.es_number_of_replicas}
                  />
                </div>
              </div>
              <div class='storage-info-row'>
                <div class='storage-info-item'>
                  <EditableField
                    confirm={v => this.handleFieldChange(v, 'es_shards')}
                    editable={this.storageLimitEditable}
                    label={this.t('分片数')}
                    skeletonLoading={this.storageDataLoading}
                    value={this.storageData.es_shards}
                  />
                </div>
                <div class='storage-info-item'>
                  <EditableField
                    confirm={v => this.handleFieldChange(v, 'es_slice_size')}
                    editable={!this.saving}
                    label={this.t('索引切分大小')}
                    skeletonLoading={this.storageDataLoading}
                    suffix='G'
                    value={this.storageData.es_slice_size}
                  />
                </div>
              </div>
            </div>
          )}
        </div>

        <Dialog
          beforeClose={() => !this.saving}
          confirmText={this.t('确认切换')}
          isLoading={this.saving}
          isShow={!!this.adjustment}
          quickClose={false}
          title={this.t('确认切换存储集群')}
          onClosed={this.cancelAdjustment}
          onConfirm={this.confirmAdjustment}
        >
          {this.adjustment && (
            <div class='rum-storage-adjustment'>
              {this.adjustmentFields.length
                ? this.t('请按集群 {name} 的上限调整参数，确认后将一起保存并切换集群。', {
                    name: this.targetCluster.storage_display_name || this.targetCluster.storage_cluster_id,
                  })
                : this.unavailableMessage}
              {this.adjustmentFields.map(({ key, name, max, error }) => (
                <label
                  key={key}
                  class='adjustment-field'
                >
                  <span>{name}</span>
                  <Input
                    disabled={this.saving}
                    modelValue={this.adjustment[key] ?? ''}
                    onUpdate:modelValue={value => this.updateAdjustment(key, value)}
                  />
                  <span class='adjustment-limit'>
                    {key === 'es_retention' ? this.t('最大{max}天', { max }) : this.t('最大{max}个', { max })}
                  </span>
                  {error && <span class='adjustment-error'>{error}</span>}
                </label>
              ))}
            </div>
          )}
        </Dialog>

        <div class='physical-index'>
          <div class='storage-status-title'>{this.t('物理索引')}</div>
          <div class='storage-status-content'>
            <RumLoadStatus
              error={this.indicesRequest.error.value}
              onRetry={this.indicesRequest.run}
            />
            {!this.indicesRequest.error.value && (
              <CommonTable
                columns={this.indicesInfoColumns}
                data={this.indicesTableData as unknown as Record<string, unknown>[]}
                loading={this.indicesInfoDataLoading}
                loadingCell={(column, index) => renderRumTableSkeletonCell(column.colKey, index)}
                rowKey={indicesInfoTableColumnKey.Index}
                sort={this.indicesTableSorts}
                autoFillSpace
                onFilterChange={this.handleIndicesInfoFilterChange}
                onSortChange={this.handleIndicesSortChange}
              >
                {{
                  empty: () => <EmptyStatus type='empty' />,
                }}
              </CommonTable>
            )}
          </div>
        </div>

        <div class='field-info'>
          <div class='storage-status-title'>{this.t('字段信息')}</div>
          <div class='storage-status-content'>
            <RumLoadStatus
              error={this.fieldsRequest.error.value}
              onRetry={this.fieldsRequest.run}
            />
            {!this.fieldsRequest.error.value && (
              <CommonTable
                columns={this.fieldInfoColumns}
                data={this.fieldTableData as unknown as Record<string, unknown>[]}
                loading={this.fieldInfoDataLoading}
                loadingCell={(column, index) => renderRumTableSkeletonCell(column.colKey, index)}
                rowKey={fieldInfoTableColumnKey.FieldName}
                autoFillSpace
                onFilterChange={this.handleFieldTableFilterChange}
              >
                {{
                  empty: () => <EmptyStatus type='empty' />,
                }}
              </CommonTable>
            )}
          </div>
        </div>
      </div>
    );
  },
});
