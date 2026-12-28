<!--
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
-->

<template>
  <div class="preview-file-content">
    <div class="flex-box">
      <t-select
        v-model:value="previewIp"
        style="width: 190px; margin-right: 20px; background-color: var(--bklog-surface, #fff)"
        :clearable="false"
        :popup-props="{ overlayClassName: 'bklog-native-select-popup' }"
        data-test-id="addNewExtraction_div_selectPreviewAddress"
        multiple
      >
        <t-option v-if="ipSelectNewNameList.length" :checkAll="true" :label="$t('全选')" />
        <t-option
          v-for="option in ipSelectNewNameList"
          :key="option.selectID"
          :value="option.selectID"
          :label="String(option.name ?? option.selectID ?? '')"
        />
      </t-select>
      <span style="font-size: 12px">{{ $t('文件日期') }}：</span>
      <file-date-picker
        v-model:time-range="timeRange"
        v-model:time-value="timeValue"
      />
      <t-checkbox
        v-model="isSearchChild"
        style="margin-right: 20px"
        data-test-id="addNewExtraction_div_isSearchSubdirectory"
        >{{ $t('是否搜索子目录') }}</t-checkbox
      >
      <t-button
        :disabled="!ipList.length || !fileOrPath"
        :loading="isLoading"
        data-test-id="addNewExtraction_button_searchFilterCondition"
        size="small"
        theme="primary"
        @click="getExplorerList({})"
        >{{ $t('搜索') }}
      </t-button>
    </div>
    <div class="preview-table-head">
      <span class="table-head-text">{{ $t('从下载目标中选择预览目标') }}</span>
      <t-input
        v-model="filterInputValue"
        class="preview-file-filter-input"
        clearable
        :placeholder="$t('搜索文件名/最后修改时间')"
        @change="handleFilterChange">
        <template #suffix>
          <i class="bk-icon icon-search"></i>
        </template>
      </t-input>
    </div>
    <PermissionNotice
      v-if="denial && filteredExplorerList.length"
      :failure="denial.failure"
      @retry="denial.retry"
    />
    <div class="flex-box">
      <management-list-loading :loading="isLoading">
        <t-table
          style="background-color: var(--bklog-surface, #fff)"
          :data="filteredExplorerList"
          :height="360"
          :selected-row-keys="selectedFilePathList"
          row-key="path"
          :class="['bklog-legacy-table', 'preview-scroll-table']"
          :hover="true"
          :columns="[
            { colKey: 'row-select', type: 'multiple', width: 60, disabled: ({ row }) => !isSelectableFile(row) },
            { colKey: 'path', title: tableTitle($renderHeader, $t('文件名')), minWidth: '400' },
            { colKey: 'mtime', title: tableTitle($renderHeader, $t('最后修改时间')), minWidth: '40' },
            { colKey: 'size', title: tableTitle($renderHeader, $t('文件大小')), minWidth: '30' },
          ]"
          @select-change="handleSelect"
        >
          <template #path="{ row }">
              <div class="table-ceil-container">
                <span
                  v-if="row.size === '0'"
                  v-log-overflow-tips
                  class="download-url-text"
                  @click="getExplorerList(row)"
                >
                  {{ row.path }}
                </span>
                <span
                  v-else
                  v-log-overflow-tips
                  >{{ row.path }}</span
                >
              </div>
            </template>
          <template #empty>
            <div class="bklog-table-empty-region">
              <empty-status
                v-if="!isLoading"
                :empty-type="emptyType"
                :permission-failure="denial?.failure"
                @operation="handleOperation"
              >
                <template v-if="!denial && emptyType === 'search-empty' && !filterKeyword" #default>
                  <div>{{ $t('可以尝试{0}或{1}', { 0: $t('调整预览地址'), 1: $t('调整文件日期') }) }}</div>
                </template>
              </empty-status>
            </div>
          </template>
        </t-table>
      </management-list-loading>
    </div>
  </div>
</template>

<script>
import { tableTitle } from '@/shared/ui/table/table-state';

  import ManagementListLoading from '@/shared/ui/loading/management-list-loading';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { parsePermissionFailure } from '@/platform/http/permission';
import { ServicesInstance } from '@/platform/services';
import PermissionNotice from '@/shared/ui/common/permission-notice.vue';

  import { debounce } from 'lodash-es';
  import { formatDate } from '@/shared/lib/util';
  import EmptyStatus from '@/shared/ui/empty-status/index';
  import FileDatePicker from '@/features/extraction/download/home/file-date-picker';

  export default {
    emits: ['update:fileOrPath', 'update:downloadFiles'],

    components: {
      ManagementListLoading,
      FileDatePicker,
      EmptyStatus,
      PermissionNotice,
    },
    props: {
      downloadFiles: {
        type: Array,
        default: () => [],
      },
      ipList: {
        type: Array,
        required: true,
      },
      fileOrPath: {
        type: String,
        required: true,
      },
      ipSelectNewNameList: {
        type: Array,
        required: true,
      },
    },
    data() {
      // 默认范围一周
      const currentTime = Date.now();
      const startTime = new Date(currentTime - 1000 * 60 * 60 * 24 * 7);
      const endTime = new Date(currentTime);

      return {
        isLoading: false,
        previewIp: [],
        timeRange: '1w', // 时间跨度 ["1d", "1w", "1m", "all", "custom"]
        timeValue: [formatDate(startTime), formatDate(endTime)],
        isSearchChild: false,
        explorerList: [],
        filterInputValue: '',
        filterKeyword: '',
        selectedFilePathList: [], // 跨过滤条件保留的已选文件路径
        isSyncingTableSelection: false,
        isSwitchingFilterData: false,
        historyStack: [], // 预览地址历史
        emptyType: 'empty',
        explorerRequestVersion: 0,
        /** @type {{ failure: import('@/platform/http/permission').PermissionFailure, retry: () => void } | undefined} */
        denial: undefined,
      };
    },
    computed: {
      timeStringValue() {
        return [this.timeValue[0], this.timeValue[1]];
      },
      filteredExplorerList() {
        const keyword = this.filterKeyword;
        if (!keyword) {
          return this.explorerList;
        }

        return this.explorerList.filter(item => {
          const fileName = String(item?.path ?? '').toLowerCase();
          const modifiedTime = String(item?.mtime ?? '').toLowerCase();
          return fileName.includes(keyword) || modifiedTime.includes(keyword);
        });
      },
    },
    watch: {
      ipList(val) {
        this.explorerRequestVersion += 1;
        this.denial = undefined;
        this.emptyType = 'empty';
        this.isLoading = false;
        this.previewIp.splice(0);
        if (val.length) {
          this.previewIp.push(this.getIpListID(val[0]));
        }
        this.setSelectedFilePaths([]);
        this.emitSelectedFiles();
        this.explorerList.splice(0); // 选择服务器后清空表格
        this.historyStack.splice(0); // 选择服务器后清空历史堆栈
      },
      downloadFiles: {
        handler(val) {
          this.setSelectedFilePaths(val || []);
          this.syncTableSelection();
        },
        immediate: true,
      },
      filteredExplorerList() {
        this.syncTableSelection();
      },
    },
    created() {
      this.updateFilterKeyword = debounce((val = '') => {
        this.isSwitchingFilterData = true;
        this.filterKeyword = String(val).trim().toLowerCase();
      }, 200);
    },
    beforeUnmount() {
      this.explorerRequestVersion += 1;
      this.updateFilterKeyword?.cancel();
    },
    methods: {
    tableTitle,
      updateFilterKeyword() {},
      handleFilterChange(val) {
        this.filterInputValue = val;
        this.updateFilterKeyword(val);
      },
      async readExplorer(data, onSuccess, onFailure) {
        const version = ++this.explorerRequestVersion;
        this.denial = undefined;
        this.explorerList = [];
        this.isLoading = true;
        this.emptyType = 'search-empty';
        this.$emit('update:fileOrPath', data.path);
        try {
          const res = await ServicesInstance.extract.getExplorerList({ data }, { permissionMode: 'local' });
          if (version === this.explorerRequestVersion) onSuccess(res.data);
        } catch (err) {
          if (version !== this.explorerRequestVersion) return;
          const failure = parsePermissionFailure(err, { source: 'extract/getExplorerList' });
          if (failure) {
            this.denial = {
              failure,
              retry: () => {
                if (version === this.explorerRequestVersion) return this.readExplorer(data, onSuccess, onFailure);
              },
            };
          } else {
            this.emptyType = '500';
          }
          onFailure?.(failure);
        } finally {
          if (version === this.explorerRequestVersion) this.isLoading = false;
        }
      },
      getExplorerList(row = {}) {
        const path = row.path || this.fileOrPath;
        const clearSelection = () => {
          this.setSelectedFilePaths([]);
          this.emitSelectedFiles();
        };
        if (path === '../') {
          if (this.historyStack.length < 2) return;
          this.explorerRequestVersion += 1;
          this.denial = undefined;
          this.isLoading = false;
          this.emptyType = 'search-empty';
          clearSelection();
          this.explorerList = this.historyStack.pop().exploreList;
          this.$emit('update:fileOrPath', this.historyStack.at(-1).fileOrPath);
          return;
        }
        const enteringDirectory = row.size === '0';
        const cache = { exploreList: enteringDirectory ? this.explorerList : [], fileOrPath: path };
        if (!enteringDirectory) {
          this.historyStack = [];
          clearSelection();
        }
        return this.readExplorer(
          {
            bk_biz_id: useApplicationStore().bkBizId,
            ip_list: this.getFindIpList(),
            path,
            time_range: this.timeRange,
            start_time: this.timeStringValue[0],
            end_time: this.timeStringValue[1],
            is_search_child: this.isSearchChild,
          },
          rows => {
            if (enteringDirectory) clearSelection();
            this.historyStack.push(cache);
            this.explorerList = enteringDirectory ? [{ ...row, path: '../' }, ...rows] : rows;
          },
          failure => {
            if (enteringDirectory && !failure) clearSelection();
            if (failure && enteringDirectory) {
              this.explorerList = cache.exploreList;
              this.$emit('update:fileOrPath', this.historyStack.at(-1)?.fileOrPath ?? path);
            }
          },
        );
      },
      getFindIpList() {
        const ipList = [];
        for (let i = 0; i < this.previewIp.length; i++) {
          const target = this.ipList.find(item => this.getIpListID(item) === this.previewIp[i]);
          ipList.push(target);
        }
        return ipList;
      },
      // 拼接预览地址唯一key
      getIpListID(option) {
        return `${option.bk_host_id ?? ''}_${option.ip ?? ''}_${option.bk_cloud_id ?? ''}`;
      },
      // 父组件克隆时调用
      handleClone({
        ip_list: ipList,
        preview_ip_list: previewIpList,
        preview_directory: path,
        preview_time_range: timeRange,
        preview_start_time: startTime,
        preview_end_time: endTime,
        preview_is_search_child: isSearchChild,
        file_path: downloadFiles,
      }) {
        this.timeRange = timeRange;
        this.timeValue = [formatDate(new Date(startTime)), formatDate(new Date(endTime))];
        this.isSearchChild = isSearchChild;
        const findIpList = this.findPreviewIpListValue(previewIpList, ipList);
        this.previewIp = findIpList.map(item => this.getIpListID(item));

        this.historyStack = [];
        return this.readExplorer(
          {
            bk_biz_id: useApplicationStore().bkBizId,
            ip_list: findIpList,
            path,
            time_range: timeRange,
            start_time: startTime,
            end_time: endTime,
            is_search_child: isSearchChild,
          },
          rows => {
            this.historyStack = [{ exploreList: [], fileOrPath: path }];
            this.explorerList = rows;
            this.setSelectedFilePaths(downloadFiles);
            this.emitSelectedFiles();
            this.syncTableSelection();
          },
        );
      },
      findPreviewIpListValue(previewIpList, ipList) {
        // 获取previewIpList对应的ipList参数
        if (previewIpList?.length) {
          return previewIpList.map(item => {
            return ipList.find(dItem => {
              const hostMatch = item.bk_host_id === dItem.bk_host_id;
              const ipMatch = `${item.ip}_${item.bk_cloud_id}` === `${dItem.ip}_${dItem.bk_cloud_id}`;
              if (item?.bk_host_id) return hostMatch || ipMatch;
              return ipMatch;
            });
          });
        }
        return [];
      },
      handleOperation(type) {
        if (type === 'refresh' && this.denial) return this.denial.retry();
        if (type === 'clear-filter') {
          this.updateFilterKeyword.cancel();
          this.filterInputValue = '';
          this.filterKeyword = '';
          return;
        }
        if (type === 'refresh') return this.getExplorerList({});
      },
      getFilePath(row) {
        return String(row?.path ?? '');
      },
      isSelectableFile(row) {
        return row?.size !== '0';
      },
      emitSelectedFiles() {
        this.$emit('update:downloadFiles', [...this.selectedFilePathList]);
      },
      setSelectedFilePaths(paths = []) {
        this.selectedFilePathList = [...new Set(paths.filter(Boolean).map(path => String(path)))];
      },
      waitTableSelectionStable() {
        return new Promise(resolve => {
          this.$nextTick(() => {
            requestAnimationFrame(() => {
              this.$nextTick(resolve);
            });
          });
        });
      },
      async syncTableSelection() {
        this.isSyncingTableSelection = true;
        await this.waitTableSelectionStable();
        this.isSyncingTableSelection = false;
        this.isSwitchingFilterData = false;
      },
      handleSelect(selection) {
        if (this.isSyncingTableSelection || this.isSwitchingFilterData) {
          return;
        }

        const nextSelectedPathSet = new Set(this.selectedFilePathList);
        const visibleSelectablePathSet = new Set(
          this.filteredExplorerList.filter(item => this.isSelectableFile(item)).map(item => this.getFilePath(item)),
        );

        for (const path of visibleSelectablePathSet) {
          nextSelectedPathSet.delete(path);
        }

        for (const key of selection) {
          const path = String(key);
          if (visibleSelectablePathSet.has(path)) nextSelectedPathSet.add(path);
        }

        this.selectedFilePathList = [...nextSelectedPathSet];
        this.emitSelectedFiles();
      },
    },
  };
</script>

<style lang="scss">
  .preview-file-content {
    display: flex;
    flex-flow: column;
    justify-content: center;
    width: calc(100% - 140px);
    max-width: 1000px;
    min-height: 40px;

    .flex-box {
      display: flex;
      align-items: center;

      .download-url-text {
        color: var(--bklog-brand-primary);
        cursor: pointer;

        &:hover {
          color: #699df4;
        }

        &:active {
          color: #2761dd;
        }

        &.is-disabled {
          color: var(--bk-text-disabled);
          cursor: not-allowed;
        }
      }
    }

    .preview-table-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin: 18px 0 8px;

      .table-head-text {
        font-size: 12px;
      }

      .preview-file-filter-input {
        width: 240px;
        background: var(--bklog-surface);
      }
    }
  }

  .preview-scroll-table {
    .bk-table-body-wrapper {
      overflow-y: auto;
    }

    .cell {
      /* stylelint-disable-next-line declaration-no-important */
      display: flex !important;
    }
  }
</style>
