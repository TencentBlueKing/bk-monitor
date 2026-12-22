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
  <t-dialog
    v-if="isShowDialog"
    width="1060"
    attach="body"
    :close-on-overlay-click="false"
    :header="$t('选择标签')"
    :visible="isShowDialog"
    @close="handelCancelDialog"
  >
    <div
      class="log-target-container"
    >
      <div
        :style="`width : ${leftPreWidth}px`"
        :class="['label-tree', activeStretchBtn === 'left' && 'right-border-light']"
      >
        <t-input
          v-model="filterStr"
          class="tree-search"
          clearable
          @change="search"
          placeholder=""
        >
          <template #suffix>
            <i class="bk-icon icon-search"></i>
          </template>
        </t-input>
        <div v-loading="{ loading: treeLoading, zIndex: 10, indicator: renderFieldListSkeleton }">
          <bk-big-tree
            ref="labelTreeRef"
            :style="{ height: treeLoading || !treeIsEmpty ? '506px' : '0' }"
            class="big-tree"
            :data="treeList"
            :default-expanded-nodes="defaultExpandList"
            :filter-method="filterMethod"
            size="small"
            has-border
            selectable
            show-link-line
            @select-change="handleSelectTreeItem"
          >
            <template #default="{ data }">
              <div>
                <div class="item-slot">
                  <span
                    v-log-overflow-tips
                    class="item-name"
                    >{{ data.name }}</span
                  >
                  <span
                    v-if="data.children"
                    class="item-number"
                    >{{ data.children.length }}</span
                  >
                </div>
              </div>
            </template>
          </bk-big-tree>
          <div class="empty-box">
            <empty-status
              v-if="!treeLoading && treeIsEmpty"
              empty-type="search-empty"
              @operation="handleOperation"
            />
          </div>
        </div>
        <div
          class="left-drag bk-log-drag-simple"
          @mousedown="e => handleMouseDown(e, 'left')"
        ></div>
      </div>
      <div
        v-loading="{ loading: labelLoading, zIndex: 10, indicator: renderFieldListSkeleton }"
        class="label-operate"
      >
        <div
          v-if="!isEmpty"
          class="label-config"
        >
          <div
            v-if="matchCheckedItemList.length"
            class="select-container"
          >
            <div class="select-title">{{ $t('已选择') }}</div>
            <!-- 标签生成已选择里挑选的 -->
            <div class="select-list">
              <t-checkbox-group v-model="matchCheckedList">
                <t-checkbox
                  v-for="labItem in matchCheckedItemList"
                  :key="labItem.id"
                  class="select-item"
                  :value="labItem.id"
                >
                  <match-label-item
                    :class="{ 'is-checked': isSelectItem('matchCheckedList', labItem.id) }"
                    :match-item="labItem"
                    is-dialog-item
                  />
                </t-checkbox>
              </t-checkbox-group>
            </div>
          </div>
          <div
            :style="`max-height: ${getNoChoiceMaxHeight}px;`"
            class="no-choice-container select-list"
          >
            <!-- 标签生成备选的 -->
            <t-checkbox-group v-model="matchSelectList">
              <t-checkbox
                v-for="labItem in matchSelectItemList"
                :key="labItem.id"
                class="select-item"
                :value="labItem.id"
              >
                <match-label-item
                  :class="{ 'is-checked': isSelectItem('matchSelectList', labItem.id) }"
                  :match-item="labItem"
                  is-dialog-item
                />
              </t-checkbox>
            </t-checkbox-group>
          </div>
        </div>
        <div
          v-else
          class="match-empty"
        >
          <empty-status
            :show-text="false"
            empty-type="empty"
          >
            <p>{{ $t('暂无标签') }}</p>
            <span>{{ $t('请先在左侧列表进行选择') }}</span>
          </empty-status>
        </div>
      </div>
    </div>
    <template #footer>
      <div>
        <t-button
          style="margin-right: 10px"
          :disabled="!isHaveSelectItem"
          theme="primary"
          type="submit"
          @click="handelConfirmLabel"
        >
          {{ $t('确定') }}
        </t-button>
        <t-button theme="default" @click="handelCancelDialog">
          {{ $t('取消') }}
        </t-button>
      </div>
    </template>
  </t-dialog>
</template>
<script>
  import { ServicesInstance } from '@/platform/services';

  import { random } from '@/shared/lib/util';
  import EmptyStatus from '@/shared/ui/empty-status/index';

  import matchLabelItem from './match-label-item';

  import { renderFieldListSkeleton } from '@/shared/ui/loading/list-skeleton';

  export default {
  emits: ["config-label-change","configLabelChange","update:is-show-dialog","update:isShowDialog"],

    components: {
      matchLabelItem,
      EmptyStatus,
    },
    props: {
      isShowDialog: {
        type: Boolean,
        default: false,
      },
      labelParams: {
        type: Object,
        default: () => ({}),
      },
      clusterList: {
        type: Array,
        require: true,
      },
    },
    data() {
      return {
        treeList: [],
        filterStr: '', // 搜索过滤字符串
        defaultExpandList: [], // 默认展开数组
        leftRange: [300, 600],
        matchCheckedList: [], // 已选择的
        matchCheckedItemList: [], // 已选择的选择列表
        matchSelectList: [], // 备选的
        matchSelectItemList: [], // 备选的选择列表
        leftPreWidth: 300,
        treeLoading: false, // 树loading
        labelLoading: false, // 标签loading
        treeRequestId: 0,
        labelRequestId: 0,
        activeStretchBtn: '',
        treeIsEmpty: false, // 树结构是否搜索为空
        cacheRequestParams: {
          // 缓存树结构传参
          bk_biz_id: null,
          bcs_cluster_id: null,
          type: null,
          namespace: null,
        },
      };
    },
    computed: {
      // 根据已选择的列表来计算备选和主页已选择的公用最大高度
      getNoChoiceMaxHeight() {
        const selectLength = this.matchCheckedItemList.length ?? 0;
        if (!selectLength) return 544;
        return 544 - (78 + Math.min(this.matchCheckedItemList.length, 6) * 42);
      },
      isEmpty() {
        const allList = [...this.matchCheckedItemList, ...this.matchSelectItemList];
        return !allList.length;
      },
      labelKeyStrList() {
        return this.labelParams.labelSelector.map(item => item.key);
      },
      isHaveSelectItem() {
        return !!(this.matchSelectList.length + this.matchCheckedList.length);
      },
    },
    watch: {
      isShowDialog(val) {
        if (val) {
          const { bk_biz_id, bcs_cluster_id, type, namespaceStr, namespacesExclude } = this.labelParams;
          const namespaceKey = namespacesExclude === '!=' ? 'namespaces_exclude' : 'namespace';
          const requestParams = {
            bk_biz_id,
            bcs_cluster_id,
            type,
            ...(type === 'node' ? {} : { [namespaceKey]: namespaceStr === '*' ? undefined : namespaceStr }),
          };
          this.treeList = [];
          this.defaultExpandList = [];
          this.cacheRequestParams = requestParams;
          this.getTreeList();
          if (this.labelParams.labelSelector.length) {
            this.matchCheckedItemList = this.labelParams.labelSelector.map(item => ({
              ...item,
              id: random(10),
            }));
            this.matchCheckedList = this.matchCheckedItemList.map(item => item.id);
          }
        } else {
          this.resetSelect();
          this.filterStr = '';
        }
      },
    },
    beforeDestroy() {
      this.treeRequestId += 1;
      this.labelRequestId += 1;
    },
    methods: {
      renderFieldListSkeleton,
      handleSelectTreeItem(treeItem) {
        this.labelRequestId += 1;
        const requestId = this.labelRequestId;
        this.catchCheckedItemList();
        this.matchSelectList = [];
        this.matchSelectItemList = [];
        this.labelLoading = false;
        if (!['pod', 'node'].includes(treeItem.data.type)) {
          return;
        }

        const [nameSpaceStr, nameStr] = this.getNameStrAndNameSpace(treeItem); // 获取当前树节点标签请求name字符串
        const { bk_biz_id, bcs_cluster_id, type } = this.labelParams;
        const query = { namespace: nameSpaceStr, bcs_cluster_id, type, bk_biz_id, name: nameStr };
        if (type === 'node') delete query.namespace;
        this.labelLoading = true;
        ServicesInstance.container.getNodeLabelList({ query })
          .then(res => {
            if (requestId === this.labelRequestId && res.code === 0) {
              this.matchSelectItemList = res.data
                .filter(item => {
                  // 先生成已选列表和主页已选列表 若为没有 则全返回
                  const allCheckedItemList = [...this.matchCheckedItemList, ...this.labelParams.labelSelector];
                  if (!allCheckedItemList.length) return true;
                  // 判断当前备选是否在已选和主页已选有重复 若有重复则不返回
                  return !allCheckedItemList.some(
                    mItem => item.key === mItem.key && item.value === mItem.value && mItem.operator === '=',
                  );
                })
                .map(item => ({ ...item, operator: '=', id: random(10) }));
            }
          })
          .catch(err => {
            console.warn(err);
          })
          .finally(() => {
            if (requestId === this.labelRequestId) {
              this.labelLoading = false;
            }
          });
      },
      // 切换树选项时缓存备选列表里的值
      catchCheckedItemList() {
        if (!this.matchSelectList.length) return; // 备选没有选择
        const checkedItemList = this.matchSelectItemList.filter(item => {
          if (this.matchSelectList.includes(item.id)) {
            // 包含了id 过滤已选择里有过的值
            return !this.matchCheckedItemList.some(
              mItem => item.key === mItem.key && item.value === mItem.value && item.operator === mItem.operator,
            );
          }
          return false;
        });
        this.matchCheckedItemList = [...this.matchCheckedItemList, ...checkedItemList];
        this.matchCheckedList = [...this.matchSelectList, ...this.matchCheckedList];
        this.matchSelectList = [];
      },
      // 关闭弹窗 重置备选 已选数组
      resetSelect() {
        this.treeRequestId += 1;
        this.labelRequestId += 1;
        this.treeLoading = false;
        this.labelLoading = false;
        this.matchSelectList = [];
        this.matchSelectItemList = [];
        this.matchCheckedList = [];
        this.matchCheckedItemList = [];
      },
      handelConfirmLabel() {
        const allCheckedKey = [...this.matchSelectList, ...this.matchCheckedList];
        const allCheckedValue = [...this.matchSelectItemList, ...this.matchCheckedItemList].map(item => ({
          ...item,
          type: item.operator === '=' ? 'match_labels' : 'match_expressions',
        }));
        const matchLabels = allCheckedValue.filter(item => allCheckedKey.includes(item.id));
        const labelObj = { labelSelector: [...matchLabels] };
        this.resetSelect();
        this.$emit('config-label-change', labelObj);
        this.$emit('update:is-show-dialog', false);
      },
      /**
       * @desc: 根据请求类型获取树列表
       */
      getTreeList() {
        const { bk_biz_id, bcs_cluster_id, type, namespaceStr, namespacesExclude } = this.labelParams;
        const namespaceKey = namespacesExclude === '!=' ? 'namespaces_exclude' : 'namespace';
        const query = {
          bcs_cluster_id,
          type,
          bk_biz_id,
          ...(type === 'node' ? {} : { [namespaceKey]: namespaceStr === '*' ? undefined : namespaceStr }),
        };
        this.treeLoading = true;
        this.treeRequestId += 1;
        const requestId = this.treeRequestId;
        ServicesInstance.container.getPodTree({ query })
          .then(res => {
            if (requestId === this.treeRequestId && res.code === 0) {
              // 树列表
              this.treeList = this.initTreeList(typeof res.data === 'object' ? [res.data] : res.data);
              const expandList = this.getResultStrList(this.treeList);
              // 默认展开列表
              this.defaultExpandList = expandList;
            }
          })
          .catch(err => {
            console.warn(err);
          })
          .finally(() => {
            if (requestId === this.treeRequestId) {
              this.treeLoading = false;
            }
          });
      },
      /**
       * @desc: 根据树节点的值获取结果回填数组
       * @param { Array } treeList 树数组
       * @returns { Array } strList 结果回填数组
       */
      getResultStrList(treeList) {
        const absoluteNameList = []; // 最后一级之前拼接的name值
        const expandList = []; // 默认展示ID数组
        // 树结构是数组 进行for循环遍历
        treeList.forEach((item, index) => {
          (function recurse(currentItem, fatherItem) {
            if (currentItem.children) {
              // 还有子数组则先判断name列表里当前对象是否有缓存name
              if (absoluteNameList.find(aItem => aItem.index === index)) {
                absoluteNameList[index].name = `${fatherItem.name}/${currentItem.name}`;
              } else {
                absoluteNameList.push({
                  index,
                  name: currentItem.name,
                });
              }
              for (const child of currentItem.children) {
                recurse(child, item);
              }
              expandList.push(currentItem.id);
            }
          })(item); // 自执行函数保存递归函数
        });
        return expandList;
      },
      // 给集群赋值名字
      initTreeList(treeList) {
        return treeList.map(item => {
          if (item.type === 'cluster') {
            const cluster = this.clusterList.find(cItem => cItem.id === item.id);
            if (cluster) item.name = `${cluster.name} (${item.id})`;
          }
          return item;
        });
      },
      /**
       * @desc: 根据选中的树节点获取请求用的name字符串
       * @param { Array } treeList
       * @returns { String } 'name1,name2,name3'
       */
      getNameStrAndNameSpace(treeList) {
        const namespaceSetList = new Set();
        const strList = []; // 结果字符串数组
        (function recurse(currentItem) {
          if (currentItem.data?.children) {
            for (const child of currentItem.children) {
              recurse(child);
            }
          } else {
            if (currentItem.parent.data.type === 'namespace') {
              namespaceSetList.add(currentItem.parent.data.id);
            }
            strList.push(currentItem.data.id);
            return;
          }
        })(treeList); // 自执行函数保存递归函数
        const nameStr = strList.join(',');
        const nameSpaceStr = [...namespaceSetList].join(',');
        return [nameSpaceStr, nameStr];
      },
      handleMouseDown(e, direction = 'left') {
        const node = e.target;
        const { parentNode } = node;

        if (!parentNode) return;

        const nodeRect = node.getBoundingClientRect();
        const rect = parentNode.getBoundingClientRect();
        this.activeStretchBtn = direction;
        const handleMouseMove = event => {
          const [min, max] = this.leftRange;
          const newWidth = event.clientX - rect.left - nodeRect.width;
          this.leftPreWidth = newWidth < min ? min : Math.min(newWidth, max);
        };
        const handleMouseUp = () => {
          this.activeStretchBtn = '';
          window.removeEventListener('mousemove', handleMouseMove);
          window.removeEventListener('mouseup', handleMouseUp);
        };
        window.addEventListener('mousemove', handleMouseMove);
        window.addEventListener('mouseup', handleMouseUp);
      },
      handelCancelDialog() {
        this.resetSelect();
        this.$emit('update:is-show-dialog', false);
      },
      isSelectItem(listName, key) {
        return this[listName].includes(key);
      },
      search() {
        this.$refs.labelTreeRef.filter(this.filterStr);
        this.treeIsEmpty = this.$refs.labelTreeRef.isSearchEmpty;
      },
      filterMethod(keyword, node) {
        return node.data.name.includes(keyword);
      },
      handleOperation() {
        this.filterStr = '';
        this.search();
      },
    },
  };
</script>
<style lang="scss">
@use '@/shared/styles/mixins/flex.scss' as *;
  /* stylelint-disable no-descending-specificity */
  .log-target-container {
    display: flex;
    width: 100%;
    height: 585px;
    overflow: hidden;
    background: var(--bklog-surface);
    border: 1px solid var(--bk-border-strong);
    border-radius: 2px;

    .label-tree {
      position: relative;
      z-index: var(--bklog-z-nav);
      min-width: 290px;
      padding: 14px 24px;
      background: var(--bklog-surface);
      border-right: 1px solid var(--bk-border-strong);

      .tree-search {
        width: 100%;
      }

      .big-tree {
        margin-top: 12px;
        overflow-y: auto;
      }

      .empty-box {
        height: 84%;

        @include flex-center();
      }

      .item-slot {
        align-items: center;
        color: var(--bk-text-body);

        @include flex-justify(space-between);

        .item-name {
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        .item-number {
          display: inline-block;
          min-width: 20px;
          height: 16px;
          padding: 2px 0;
          margin: 0 6px;
          font-size: 12px;
          line-height: 12px;
          color: var(--bk-text-caption);
          text-align: center;
          background: #f0f1f5;
          border-radius: 2px;
        }
      }

      :deep(.bk-big-tree-node) {
        &:hover {
          background: #f0f1f5;
        }

        &.is-selected {
          .item-number {
            color: var(--bk-text-reverse);
            background: #a3c5fd;
          }
        }
      }
    }

    .label-operate {
      width: calc(100% - 300px);

      .label-config {
        width: 100%;
        min-width: 600px;
        height: 100%;
        padding: 14px 24px;
      }

      .select-title {
        margin-bottom: 12px;
        font-size: 14px;
        color: var(--bk-text-strong);
      }

      .select-container {
        padding-bottom: 22px;
        border-bottom: 1px solid var(--bk-border-strong);

        & + .no-choice-container {
          margin-top: 22px;
        }
      }

      .select-list {
        max-height: 252px;
        overflow-y: auto;

        .is-checked {
          .specify-box {
            background: #e1ecff;
          }
        }
      }

      .no-choice-container {
        overflow-y: auto;
      }

      .disabled {
        cursor: no-drop;
        opacity: 0.6;

        .operator {
          color: var(--bk-text-caption);
        }
      }

      .select-item {
        align-items: center;
        padding: 4px 0;

        @include flex-justify(space-between);

        .t-checkbox__label {
          flex: 1;
          margin-left: 14px;
        }
      }
    }

    .left-drag {
      right: -5px;
    }

    .bk-log-drag-simple {
      position: absolute;
      top: 50%;
      z-index: var(--bklog-z-nav-top);
      display: flex;
      align-items: center;
      justify-items: center;
      width: 10px;
      height: 100%;
      border-radius: 3px;
      transform: translateY(-50%);

      &:hover {
        cursor: col-resize;
        user-select: none;
      }
    }

    .right-border-light {
      border-right-color: var(--bklog-brand-primary);
    }

    .match-empty {
      flex-direction: column;
      height: 585px;

      @include flex-center();

      p {
        margin-bottom: 12px;
        font-size: 14px;
      }

      span {
        font-size: 12px;
        color: var(--bk-text-caption);
      }

      .icon-empty {
        font-size: 50px;
        color: #c3cdd7;
      }
    }
  }
</style>
