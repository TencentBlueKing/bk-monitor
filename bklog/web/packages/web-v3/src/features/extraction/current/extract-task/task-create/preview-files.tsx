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


import { useApplicationStore } from '@/app/state/domains/application-store';
import { Alert as TAlert } from 'tdesign-vue-next';

import { Checkbox as TCheckbox, RadioGroup as TRadioGroup, Radio as TRadio } from 'tdesign-vue-next';

import { Button as TButton, Table, type PageInfo, type PrimaryTableCol, type TableSort } from 'tdesign-vue-next';
import { parsePermissionFailure, type PermissionFailure } from '@/platform/http/permission';
import { ServicesInstance } from '@/platform/services';

import { debounce } from 'lodash-es';
import { defineComponent, ref, shallowRef, computed, watch, onBeforeUnmount } from 'vue';

import { formatDate } from '@/shared/lib/util';
import PermissionNotice from '@/shared/ui/common/permission-notice.vue';
import EmptyStatus from '@/shared/ui/empty-status/index.vue';
import ManagementListLoading from '@/shared/ui/loading/management-list-loading';
import useLocale from '@/shared/composables/use-locale';


import FileDatePicker from './file-date-picker.tsx';
import FilesInput from './files-input.tsx';


import './preview-files.scss';

export default defineComponent({
  emits: ["update:downloadFiles","update:fileOrPath"],

  name: 'PreviewFiles',
  props: {
    availablePaths: { type: Array, default: () => [] },
    downloadFiles: { type: Array, default: () => [] },
    ipList: { type: Array, required: true },
    fileOrPath: { type: String, required: true },
    ipSelectNewNameList: { type: Array, required: true },
  },
  setup(props, { emit, expose }) {
    const store = useApplicationStore();
    const { t } = useLocale();
    const filesInputRef = ref<{ showValue: string } | null>(null);
    const isLoading = ref(false);
    const previewIp = ref<any[]>([]);
    const timeRange = ref('1w');
    const currentTime = Date.now();
    const timeValue = ref([
      formatDate(new Date(currentTime - 1000 * 60 * 60 * 24 * 7)),
      formatDate(new Date(currentTime)),
    ]);
    const isSearchChild = ref(false);
    const explorerList = ref<any[]>([]);
    const historyStack = ref<{ exploreList: any[]; fileOrPath: string }[]>([]);
    const emptyType = ref('empty');
    const denial = shallowRef<{ failure: PermissionFailure; retry: () => void }>();
    const filterInputValue = ref('');
    const filterKeyword = ref('');
    const extractionDirection = ref('forward');
    const selectedFilePathSet = ref(new Set<string>());
    const currentPage = ref(1);
    const pageLimit = ref(10);
    const sortState = ref<TableSort>();
    let explorerRequestVersion = 0;

    const timeStringValue = computed(() => [timeValue.value[0], timeValue.value[1]]);
    const getFilePath = (row: any) => String(row?.path ?? '');
    const isDirectory = (row: any) => row?.type === 'dir' || (!row?.type && row?.size === '0');
    const isSelectableFile = (row: any) => Boolean(getFilePath(row)) && !isDirectory(row);
    const hasParentDirectory = computed(() => historyStack.value.length > 1);

    const filteredExplorerList = computed(() => {
      const keyword = filterKeyword.value;
      if (!keyword) {
        return explorerList.value;
      }
      return explorerList.value.filter(item => {
        const fileName = String(item?.path ?? '').toLowerCase();
        const modifiedTime = String(item?.mtime ?? '').toLowerCase();
        return fileName.includes(keyword) || modifiedTime.includes(keyword);
      });
    });

    const getSortValue = (row: any, prop: string) => {
      if (prop === 'size') {
        const size = String(row.size ?? '0').match(/^([\d.]+)\s*(B|KB|MB|GB|TB)?$/i);
        const unit = size?.[2]?.toUpperCase() ?? 'B';
        return size ? Number(size[1]) * 1024 ** ['B', 'KB', 'MB', 'GB', 'TB'].indexOf(unit) : 0;
      }
      return String(row[prop] ?? '');
    };

    const sortedExplorerList = computed(() => {
      const sort = Array.isArray(sortState.value) ? sortState.value[0] : sortState.value;
      if (!sort?.sortBy) {
        return filteredExplorerList.value;
      }
      const prop = sort.sortBy;
      const keys = [prop, ...['path', 'mtime', 'size'].filter(key => key !== prop)];
      const direction = sort.descending ? -1 : 1;
      return [...filteredExplorerList.value].sort((left, right) => {
        for (const key of keys) {
          const leftValue = getSortValue(left, key);
          const rightValue = getSortValue(right, key);
          if (leftValue !== rightValue) {
            return (leftValue > rightValue ? 1 : -1) * direction;
          }
        }
        return 0;
      });
    });

    const pageRows = computed(() => {
      const start = (currentPage.value - 1) * pageLimit.value;
      return sortedExplorerList.value.slice(start, start + pageLimit.value);
    });
    const pagination = computed(() => filteredExplorerList.value.length
      ? {
          current: currentPage.value,
          total: filteredExplorerList.value.length,
          pageSize: pageLimit.value,
          pageSizeOptions: [10, 20, 50, 100],
        }
      : undefined);
    const selectablePagePaths = computed(() => new Set(pageRows.value.filter(isSelectableFile).map(getFilePath)));
    const selectedRowKeys = computed(() =>
      [...selectablePagePaths.value].filter(path => selectedFilePathSet.value.has(path)),
    );
    const selectedFiles = computed(() => {
      const filesByPath = new Map(explorerList.value.map(row => [getFilePath(row), row]));
      return Array.from(selectedFilePathSet.value, path => filesByPath.get(path) ?? { path, ip: '' });
    });

    const getDownloadFiles = () => {
      if (isLoading.value) {
        return [];
      }
      if (extractionDirection.value === 'forward') {
        return Array.from(selectedFilePathSet.value);
      }
      return Array.from(
        new Set(
          explorerList.value
            .filter(row => isSelectableFile(row) && !selectedFilePathSet.value.has(getFilePath(row)))
            .map(getFilePath),
        ),
      );
    };

    const emitSelectedFiles = () => emit('update:downloadFiles', Array.from(selectedFilePathSet.value));
    const setSelectedFilePaths = (paths: string[]) => {
      selectedFilePathSet.value = new Set((paths ?? []).filter((item): item is NonNullable<typeof item> => Boolean(item)));
    };

    const updateFilterKeyword = debounce((val: string) => {
      currentPage.value = 1;
      filterKeyword.value = String(val ?? '')
        .trim()
        .toLowerCase();
    }, 200);
    const handleFilterChange = (val: string) => {
      filterInputValue.value = val;
      updateFilterKeyword(val);
    };

    const handlePageChange = ({ current, pageSize }: PageInfo) => {
      if (pageLimit.value !== pageSize) {
        pageLimit.value = pageSize;
        currentPage.value = 1;
        return;
      }
      const maxPage = Math.max(1, Math.ceil(filteredExplorerList.value.length / pageSize));
      currentPage.value = Math.max(1, Math.min(current, maxPage));
    };
    const handleSortChange = (sort: TableSort) => {
      sortState.value = sort;
      currentPage.value = 1;
    };

    const clearSelectedFiles = () => {
      setSelectedFilePaths([]);
      emitSelectedFiles();
    };
    const removeSelectedFile = (path: string) => {
      const paths = new Set(selectedFilePathSet.value);
      paths.delete(path);
      selectedFilePathSet.value = paths;
      emitSelectedFiles();
    };

    const getIpListID = (option: any) => [option.bk_host_id ?? '', option.ip ?? '', option.bk_cloud_id ?? ''].join('_');
    const getFindIpList = () =>
      previewIp.value.map(id => props.ipList.find((item: any) => getIpListID(item) === id)).filter((item): item is NonNullable<typeof item> => Boolean(item));

    watch(
      () => props.ipList,
      val => {
        explorerRequestVersion += 1;
        denial.value = undefined;
        emptyType.value = 'empty';
        isLoading.value = false;
        previewIp.value = val.length ? [getIpListID(val[0])] : [];
        currentPage.value = 1;
        clearSelectedFiles();
        explorerList.value = [];
        historyStack.value = [];
      },
    );

    const readExplorer = async (
      data: { path: string; [key: string]: unknown },
      onSuccess: (rows: any[]) => void,
      onFailure?: (failure?: PermissionFailure) => void,
    ) => {
      const version = ++explorerRequestVersion;
      denial.value = undefined;
      explorerList.value = [];
      isLoading.value = true;
      emptyType.value = 'search-empty';
      emit('update:fileOrPath', data.path);
      try {
        const res = await ServicesInstance.extract.getExplorerList({ data }, { permissionMode: 'local' });
        if (version === explorerRequestVersion) onSuccess(res.data);
      } catch (err) {
        if (version !== explorerRequestVersion) return;
        const failure = parsePermissionFailure(err, { source: 'extract/getExplorerList' });
        if (failure) {
          // 回退后表单已指向父目录，手动重试仍读取原目标。
          denial.value = {
            failure,
            retry: () => {
              if (version === explorerRequestVersion) return readExplorer(data, onSuccess, onFailure);
            },
          };
        } else {
          emptyType.value = '500';
        }
        onFailure?.(failure);
      } finally {
        if (version === explorerRequestVersion) isLoading.value = false;
      }
    };

    // 首条历史是检索起点；返回时用弹出记录恢复列表，用剩余栈顶恢复路径。
    const getExplorerList = (row: any = {}) => {
      if (row.path === '../' && !hasParentDirectory.value) {
        return;
      }
      const path = row.path ?? props.fileOrPath;
      currentPage.value = 1;

      if (path === '../') {
        const parent = historyStack.value.at(-1);
        const previous = historyStack.value.at(-2);
        if (!parent || !previous) return;
        explorerRequestVersion += 1;
        denial.value = undefined;
        clearSelectedFiles();
        historyStack.value.pop();
        explorerList.value = parent.exploreList;
        emit('update:fileOrPath', previous.fileOrPath);
        emptyType.value = 'search-empty';
        isLoading.value = false;
        return;
      }

      const enteringDirectory = isDirectory(row);
      const cache = { exploreList: enteringDirectory ? explorerList.value : [], fileOrPath: path };
      if (!enteringDirectory) {
        historyStack.value = [];
        clearSelectedFiles();
      }
      return readExplorer(
        {
          bk_biz_id: store.bkBizId,
          ip_list: getFindIpList(),
          path,
          time_range: timeRange.value,
          start_time: timeStringValue.value[0],
          end_time: timeStringValue.value[1],
          is_search_child: isSearchChild.value,
        },
        rows => {
          if (enteringDirectory) clearSelectedFiles();
          historyStack.value.push(cache);
          explorerList.value = rows;
        },
        failure => {
          if (enteringDirectory && !failure) clearSelectedFiles();
          if (enteringDirectory) {
            explorerList.value = cache.exploreList;
            emit('update:fileOrPath', historyStack.value.at(-1)?.fileOrPath ?? path);
          }
        },
      );
    };

    const findPreviewIpListValue = (previewIpList: any[], ipList: any[]) =>
      (previewIpList ?? [])
        .map(item =>
          ipList.find(
            host =>
              (item.bk_host_id && item.bk_host_id === host.bk_host_id) ||
              [item.ip, item.bk_cloud_id].join('_') === [host.ip, host.bk_cloud_id].join('_'),
          ),
        )
        .filter((item): item is NonNullable<typeof item> => Boolean(item));

    const handleClone = ({
      ip_list: ipList,
      preview_ip_list: previewIpList,
      preview_directory: path,
      preview_time_range: timeRangeVal,
      preview_start_time: startTime,
      preview_end_time: endTime,
      preview_is_search_child: isSearchChildVal,
      file_path: downloadFiles,
    }: any) => {
      extractionDirection.value = 'forward';
      const initialSelection = selectedFilePathSet.value;
      timeRange.value = timeRangeVal;
      timeValue.value = [formatDate(new Date(startTime), false), formatDate(new Date(endTime), false)];
      isSearchChild.value = isSearchChildVal;
      const findIpList = findPreviewIpListValue(previewIpList, ipList);
      previewIp.value = findIpList.map(getIpListID);
      currentPage.value = 1;
      historyStack.value = [];
      return readExplorer(
        {
          bk_biz_id: store.bkBizId,
          ip_list: findIpList,
          path,
          time_range: timeRangeVal,
          start_time: startTime,
          end_time: endTime,
          is_search_child: isSearchChildVal,
        },
        rows => {
          historyStack.value = [{ exploreList: [], fileOrPath: path }];
          explorerList.value = rows;
          if (selectedFilePathSet.value === initialSelection) {
            setSelectedFilePaths(downloadFiles);
            emitSelectedFiles();
          }
        },
      );
    };

    const handleOperation = (type: string) => {
      if (type === 'refresh' && denial.value) return denial.value.retry();
      if (type === 'clear-filter') {
        updateFilterKeyword.cancel();
        filterInputValue.value = '';
        filterKeyword.value = '';
        currentPage.value = 1;
        return;
      }
      if (type === 'refresh') return getExplorerList({});
    };

    const handleSelect = (selection: (string | number)[]) => {
      const paths = new Set(selectedFilePathSet.value);
      const visiblePaths = selectablePagePaths.value;
      for (const path of visiblePaths) {
        paths.delete(path);
      }
      for (const path of selection) {
        if (typeof path === 'string' && visiblePaths.has(path)) {
          paths.add(path);
        }
      }
      selectedFilePathSet.value = paths;
      emitSelectedFiles();
    };

    watch(
      () => props.downloadFiles,
      val => setSelectedFilePaths(val as string[]),
      { immediate: true },
    );
    onBeforeUnmount(() => {
      updateFilterKeyword.cancel();
      explorerRequestVersion += 1;
    });
    expose({
      getExplorerList,
      handleClone,
      getFindIpList,
      getDownloadFiles,
      previewIp,
      // 未通过目录校验时，父级拿到的是空串，仍需保留实际输入的变更。
      directoryInput: computed(() => filesInputRef.value?.showValue),
      extractionDirection,
      timeRange,
      timeStringValue,
      isSearchChild,
    });

    const columns = computed<PrimaryTableCol[]>(() => [
      { colKey: 'row-select', type: 'multiple', width: 42, disabled: ({ row }) => !isSelectableFile(row) },
      {
        colKey: 'path',
        title: t('文件名'),
        minWidth: 220,
        cell: (_, { row }) => isDirectory(row) ? (
          <span class='file-name-text download-url-text' v-log-overflow-tips onClick={() => getExplorerList(row)}>
            {row.path}
          </span>
        ) : (
          <span class='file-name-text' v-log-overflow-tips>{row.path}</span>
        ),
      },
      { colKey: 'mtime', title: t('最后修改时间'), width: 180, sorter: true },
      { colKey: 'size', title: t('文件大小'), width: 120, sorter: true },
      { colKey: 'ip', title: t('命中目标'), minWidth: 150 },
    ]);
    const renderParentDirectory = () => (
      <div class='parent-directory-row'>
        <TButton disabled={isLoading.value} variant='text' onClick={() => getExplorerList({ path: '../' })}>
          ../
        </TButton>
      </div>
    );

    return () => (
      <div class='preview-file-content'>
        <div class='file-selection-panel'>
          <div class='preview-table-head'>
            <div class='preview-panel-heading'>
              <strong>{t('选择日志文件')}</strong>
              <span>{t('请在检索后，在文件列表选择日志文件')}</span>
            </div>
            <t-input
              class='preview-file-filter-input'
              clearable
              placeholder={t('搜索文件名/最后修改时间')}
              v-slots={{ suffix: () => <i class='bk-icon icon-search' /> }}
              value={filterInputValue.value}
              onChange={handleFilterChange}
            />
          </div>
          <div class='file-search-fields'>
            <div class='file-search-path'>
              <div class='file-search-label'>
                {t('目录 / 文件名')}
                <span class='required'>*</span>
                <span
                  class='bklog-icon bklog-info-fill'
                  v-log-tooltip={`${t('以')}/${t('结尾查询指定目录下内容，否则默认查询该目录及其子目录下所有文件')}`}
                />
              </div>
              <FilesInput
                ref={filesInputRef}
                availablePaths={props.availablePaths}
                value={props.fileOrPath}
                {...{
                  'onUpdate:value': (val: string) => emit('update:fileOrPath', val),
                  'onUpdate:select': (path: string) => getExplorerList({ path }),
                }}
              />
            </div>
            <div class='file-search-options'>
              <div class='file-search-option'>
                <div class='file-search-label'>{t('预览地址')}</div>
                <bk-select
                  clearable={false}
                  data-test-id='addNewExtraction_div_selectPreviewAddress'
                  collapseTags
                  popupProps={{ overlayClassName: 'bklog-native-select-popup' }}
                  value={previewIp.value}
                  multiple
                  onChange={(val: unknown[]) => (previewIp.value = val)}
                >
                  {props.ipSelectNewNameList.length > 0 && <t-option checkAll label={t('全选')} />}
                  {props.ipSelectNewNameList.map((option: any) => (
                    <t-option
                      key={option.selectID}
                      value={option.selectID}
                      label={String(option.name ?? option.selectID ?? '')}
                    />
                  ))}
                </bk-select>
              </div>
              <div class='file-search-option file-search-time'>
                <div class='file-search-label'>{t('时间范围')}</div>
                <FileDatePicker
                  timeRange={timeRange.value}
                  timeValue={timeValue.value}
                  {...{
                    'onUpdate:timeRange': (val: string) => (timeRange.value = val),
                    'onUpdate:timeValue': (val: string[]) => (timeValue.value = val),
                  }}
                />
              </div>
              <TCheckbox
                class='search-child-checkbox'
                data-test-id='addNewExtraction_div_isSearchSubdirectory'
                checked={isSearchChild.value}
                onChange={(val: boolean) => (isSearchChild.value = val)}
              >
                {t('搜索子目录')}
              </TCheckbox>
              <TButton
                data-test-id='addNewExtraction_button_searchFilterCondition'
                disabled={!(props.ipList.length && props.fileOrPath)}
                loading={isLoading.value}
                theme='primary'
                onClick={() => getExplorerList({})}
              >
                {t('检索')}
              </TButton>
            </div>
          </div>
          <div class='preview-table-container'>
            {denial.value && pageRows.value.length > 0 && (
              <PermissionNotice failure={denial.value.failure} onRetry={denial.value.retry} />
            )}
            <ManagementListLoading loading={isLoading.value}>
              <Table
                class='preview-scroll-table bklog-legacy-table'
                columns={columns.value}
                data={pageRows.value}
                disableDataPage
                firstFullRow={hasParentDirectory.value && pageRows.value.length ? renderParentDirectory : undefined}
                hover
                pagination={pagination.value}
                rowKey='path'
                selectedRowKeys={selectedRowKeys.value}
                size='small'
                sort={sortState.value}
                v-slots={{
                  empty: () => (
                    <>
                      {hasParentDirectory.value && renderParentDirectory()}
                      <div class='bklog-table-empty-region'>
                        {!isLoading.value && (
                          <EmptyStatus
                            emptyType={emptyType.value}
                            permissionFailure={denial.value?.failure}
                            onOperation={handleOperation}
                            v-slots={!denial.value && emptyType.value === 'search-empty' && !filterKeyword.value ? {
                              default: () => <div>{t('可以尝试{0}或{1}', { 0: t('调整预览地址'), 1: t('调整文件日期') })}</div>,
                            } : {}}
                          />
                        )}
                      </div>
                    </>
                  ),
                }}
                onPageChange={handlePageChange}
                onSelectChange={handleSelect}
                onSortChange={handleSortChange}
              />
            </ManagementListLoading>
          </div>
        </div>
        <aside class='selected-files-panel'>
          <div class='selected-files-heading'>
            <strong>{t('已选预览')}</strong>
            <TButton
              disabled={!selectedFiles.value.length}

              onClick={clearSelectedFiles} variant={(true) ? 'text' : ('base')}
            >
              {t('清空')}
            </TButton>
          </div>
          <div class='selected-files-content'>
            <div class='extraction-direction-controls'>
              <TRadioGroup
                class='extraction-direction-group'
                value={extractionDirection.value}
                onChange={(value) => { if (typeof value === 'string') ((val: string) => (extractionDirection.value = val))(value); }}
              >
                <TRadio value='forward'>{t('正向提取')}</TRadio>
                <TRadio value='reverse'>{t('反向提取')}</TRadio>
              </TRadioGroup>
              <TAlert
                v-slots={{
                  message: () => (
                    <>
                      <span class='bk-icon icon-info-circle extraction-tips-icon' />
                      <div class='extraction-tips-content'>
                        {extractionDirection.value === 'forward' ? (
                          <i18n path='将向{0}符合提取范围的主机提取：以下{1}个文件'>
                            <strong class='extraction-tips-emphasis'>{t('所有')}</strong>
                            <span class='selected-files-count'>{selectedFiles.value.length}</span>
                          </i18n>
                        ) : (
                          [
                            <div>
                              <i18n path='将向{0}符合提取范围的主机提取：'>
                                <strong class='extraction-tips-emphasis'>{t('所有')}</strong>
                              </i18n>
                            </div>,
                            <div>
                              <i18n path='{0}之外的{1}文件'>
                                <i18n
                                  class='excluded-files-text'
                                  path='除去以下{0}个文件'
                                >
                                  <span class='selected-files-count'>{selectedFiles.value.length}</span>
                                </i18n>
                                <strong class='extraction-tips-emphasis'>{t('所有')}</strong>
                              </i18n>
                            </div>,
                          ]
                        )}
                      </div>
                    </>
                  ),
                }}
                class='extraction-direction-tips'
                icon={(false) ? undefined : () => null}
                theme={'info'} data-v2-display='alert'
              ></TAlert>
            </div>
            <div class='selected-files-list'>
              {selectedFiles.value.map(file => (
                <div
                  key={file.path}
                  class='selected-file-item'
                >
                  <div class='selected-file-info'>
                    <div
                      class='selected-file-path'
                      v-log-overflow-tips
                    >
                      {file.path}
                    </div>
                    <div
                      class='selected-file-ip'
                      v-log-overflow-tips
                    >
                      {file.ip || '--'}
                    </div>
                  </div>
                  <span
                    class='bk-icon icon-close remove-selected-file'
                    aria-label={t('移除')}
                    title={t('移除')}
                    onClick={() => removeSelectedFile(file.path)}
                  />
                </div>
              ))}
              {!selectedFiles.value.length && <div class='selected-files-empty'>{t('暂无已选文件')}</div>}
            </div>
          </div>
        </aside>
      </div>
    );
  },
});
