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


import { createAnchorPopover } from '@/shared/global/overlay/anchor-popover';
import { allocateOverlayZIndex } from '@/shared/global/overlay';
import { assertValidForm } from '@/shared/ui/form/validate';
import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';
import { requestPermission } from '@/shared/lib/permission-actions';


import { Tag as TTag } from 'tdesign-vue-next';
import { TabPanel, Tabs } from 'tdesign-vue-next';

import { Checkbox as TCheckbox } from 'tdesign-vue-next';

import {
  Button as TButton,
  Option as TOption,
  OptionGroup as TOptionGroup,
  Popup as TPopup,
  Select as TSelect,
} from 'tdesign-vue-next';
import { ServicesInstance } from '@/platform/services';
import type { IndexSetOption, IndexSetTag } from '@/app/state/retrieval-state.type';
import type { Instance, Props } from 'tippy.js';

import { Component, Emit, Prop, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { xssFilter } from '@/shared/lib/util';


import * as authorityMap from '../../../../shared/lib/authority-map';
import { renderDropdownListSkeleton } from '@/shared/ui/loading/list-skeleton';
import { DropdownLoadingSkeleton } from '@/shared/ui/loading/skeleton';
import EmptyStatus from '../../../../shared/ui/empty-status/index.vue';
import SelectIndexSetInput from './select-index-set-input';

import './select-index-set.scss';

type IndexSetType = 'single' | 'union';
type ActiveType = 'favorite' | 'history';

const MAX_UNION_INDEXSET_LIMIT = 20;

@Component({ emits: ['change', 'selected', 'update:basic-loading', 'collection'] })
export default class SelectIndexSet extends tsc<{ popoverOptions?: object }> {
  @Prop({ default: {} }) popoverOptions: unknown;
  selectPopupZIndex?: number = undefined;

  /** 表示集合数据是否正在加载 */
  isCollectionLoading = false;

  /** 表示当前检索类型，可选值为 'single' 或 'union' */
  indexSearchType: IndexSetType = 'single';

  /** 表示单选收藏夹列表 */
  aloneFavorite: IndexSetOption[] = [];

  /** 表示多选收藏夹列表 */
  multipleFavorite: IndexSetOption[] = [];

  /** 表示单选历史记录列表 */
  aloneHistory: IndexSetOption[] = [];

  /** 表示多选历史记录列表 */
  multipleHistory: IndexSetOption[] = [];

  historyLoading = false;

  /** 当前过滤时候的ID */
  filterTagID: (number | null) | null = null;

  /** 单选时候的值 */
  selectAloneVal: string[] | null = null;

  /** 多选收藏选中的ID */
  multipleFavoriteSelectID: number | null = null;

  /** 多选历史记录选中的ID */
  multipleHistorySelectID: number | null = null;

  /** 多选时已选中的索引集列表 */
  selectTagCatchIDList: ((string))[] = [];

  /** 切换多选或单选时缓存的索引集ID列表 */
  changeTypeCatchIDlist: ((string))[] = [];

  /** 常用的标签 */
  oftenTags: number[] = [];

  /** 当前是否展示下拉列表 */
  isShowSelectPopover = false;

  resizeObserver: (ResizeObserver) | null = null;

  /** 当前选中标签是否超过1行 */
  isTagHave2Rows = false;

  typeBtnSelectList = [
    {
      id: 'single',
      label: window.mainComponent.$t('单选'),
    },
    {
      id: 'union',
      label: window.mainComponent.$t('多选'),
    },
  ];

  tabPanels = [
    {
      name: 'history',
      icon: 'bklog-icon bklog-lishijilu',
      label: window.mainComponent.$t('历史查询'),
    },
    {
      name: 'favorite',
      icon: 'bklog-icon bklog-lc-star-shape',
      label: window.mainComponent.$t('收藏'),
    },
  ];

  /** 当前活跃的采样日志下标 */
  activeTab: ActiveType = 'history';

  namePopoverInstance: (Instance<Props>) | null = null;

  verifyData = {
    favoriteName: '',
  };

  rules = {
    favoriteName: [
      {
        validator: this.checkFavoriteName,
        message: window.mainComponent.$t('已有同名收藏'),
        trigger: 'blur',
      },
      {
        required: true,
        message: window.mainComponent.$t('必填项'),
        trigger: 'blur',
      },
    ],
  };

  favoritePopoverVisible = false;

  @Ref('tagBox') private readonly tagBoxRef!: HTMLElement;
  @Ref('checkInputForm') private readonly checkInputFormRef!: any;

  get indexSetList() {
    return useRetrieveStore().$state.flatIndexSetList;
  }

  get basicLoading() {
    return useRetrieveStore().$state.isIndexSetLoading;
  }

  get indexId() {
    if (window.__IS_MONITOR_COMPONENT__) {
      return String(useApplicationStore().indexId || this.$route.query.indexId);
    }
    return String(this.$route.params.indexId);
  }

  get routeParamIndexId() {
    if (window.__IS_MONITOR_COMPONENT__) {
      return String(useApplicationStore().indexId || this.$route?.query?.indexId);
    }
    return String(this.$route.params.indexId);
  }

  /** 索引集权限 */
  get authorityMap() {
    return authorityMap;
  }

  /** 单选时候的索引集 */
  get selectedItem(): Partial<IndexSetOption> {
    return this.indexSetList.find((item) => item.index_set_id === this.indexId) || {};
  }

  /** 多选的选中的索引集值 */
  get selectedItemList() {
    return this.indexSetList.filter((item) => this.selectTagCatchIDList.includes(item.index_set_id));
  }

  /** 多选的选中的索引集ID */
  get selectedItemIDlist() {
    return this.selectedItemList.map((item) => item.index_set_id);
  }

  get spaceUid() {
    return useApplicationStore().spaceUid;
  }

  get bkBizId() {
    return useApplicationStore().bkBizId;
  }

  /** 展示的收藏 */
  get showFavoriteList() {
    return this.isAloneType ? this.aloneFavorite : this.multipleFavorite;
  }

  /** 历史记录数量 */
  get historyListNum() {
    return this.isAloneType ? this.aloneHistory.length : this.multipleHistory.length;
  }

  /** 列表渲染 */
  get renderOptionList() {
    const list = [
      { name: '', children: [] as IndexSetOption[] },
      { name: this.$t('无数据'), children: [] as IndexSetOption[] },
    ];
    const haveDataFavoriteList: IndexSetOption[] = [];
    const haveDataList: IndexSetOption[] = [];
    const notDataList: IndexSetOption[] = [];
    for (const item of this.indexSetList) {
      const tagIDList = item.tags?.map((tag: { tag_id: any; }) => tag.tag_id) || [];
      item.tagSearchName = item.tags?.map((tag: { name: any; }) => tag.name).join(',') || '';
      if (this.filterTagID) {
        const isFilterTagItem = tagIDList.includes(this.filterTagID);
        if (!isFilterTagItem) {
          continue;
        }
      }

      if (tagIDList.includes(4)) {
        item.isNotVal = true;
        // 无数据索引集
        notDataList.push(item);
      } else if (item.is_favorite) {
        // 有数据的收藏索引集
        haveDataFavoriteList.push(item);
      } else {
        // 有数据的其他索引集
        haveDataList.push(item);
      }
    }
    list[0].children = [...haveDataFavoriteList, ...haveDataList];
    list[1].children = notDataList;
    // 添加全选选项
    if (this.filterTagID && list[0].children.length && !this.isAloneType) {
      list[0].children.unshift({
        index_set_id: '-1',
        tagSearchName: '',
        indexName: this.$t('全选'),
        lightenName: '',
        tagAllID: this.filterTagID,
        tags: [],
      });
    }
    if (!notDataList.length) {
      list[1].name = '';
    }
    return list;
  }

  get placeholderText() {
    const childList = this.renderOptionList.flatMap(item => item.children);
    if (this.selectedItemList.length || this.selectedItem?.index_set_name) {
      return '';
    }

    return childList.length ? this.$t('请选择索引集') : this.$t('索引集为空');
  }

  /** 获取可选的标签过滤列表 */
  get labelSelectList() {
    const labelMap = new Map<number, IndexSetTag>();
    const favoriteList: IndexSetOption[] = [];
    for (const item of this.indexSetList) {
      for (const tag of item.tags ?? []) {
        // 无数据 不加入标签
        if (tag.tag_id === 4) {
          item.isNotVal = true;
          continue;
        }
        if (!labelMap.has(tag.tag_id)) {
          labelMap.set(tag.tag_id, tag);
        }
      }
      if (item.is_favorite) {
        // 所有的收藏索引集
        item.name = item.index_set_name;
        favoriteList.push(item);
      }
    }
    // 单选收藏列表
    this.aloneFavorite = favoriteList;
    return [...labelMap.values()];
  }

  /** 获取分组的高度样式 */
  get groupListStyle() {
    const isUnion = this.selectedItemList.length && !this.isAloneType;
    const isNotHaveLabel = !this.labelSelectList.length;
    if (isNotHaveLabel) {
      const notLabelHightHeight = this.isTagHave2Rows ? '266px' : '292px';
      return {
        height: isUnion ? notLabelHightHeight : '360px',
      };
    }
    const unionHeight = this.isTagHave2Rows ? '222px' : '248px';
    return {
      height: isUnion ? unionHeight : '390px',
    };
  }

  /** 当前是否是单选 */
  get isAloneType() {
    return this.indexSearchType === 'single';
  }

  /** 全选是否展示 */
  get getIsAllCheck() {
    return this.havValRenderIDSetList.every(item => this.selectTagCatchIDList.includes(item));
  }

  /** 当前标签过滤后的有数据的索引集ID列表 */
  get havValRenderIDSetList() {
    return this.renderOptionList[0].children.filter(item => !item.tagAllID).map(item => item.index_set_id);
  }

  get unionIndexList() {
    return useApplicationStore().unionIndexList;
  }

  get isUnionSearch() {
    return useApplicationStore().isUnionSearch;
  }

  get indexItem() {
    return useApplicationStore().indexItem;
  }

  get isOverSelect() {
    return this.selectTagCatchIDList.length >= MAX_UNION_INDEXSET_LIMIT;
  }

  @Watch('spaceUid', { immediate: true })
  handleSpaceUidChanged() {
    this.selectTagCatchIDList = [];
  }

  @Watch('unionIndexList', { immediate: true, deep: true })
  initUnionList(val: string[]) {
    this.indexSearchType = val.length ? 'union' : 'single';
    this.selectTagCatchIDList = val.length ? val : this.routeParamIndexId ? [this.routeParamIndexId] : [];
  }
  @Watch('indexSearchType')
  onIndexSearchTypeChange(newVal: IndexSetType) {
    this.emitChange(newVal);
  }
  @Emit('change')
  emitChange(type: string) {
    return type;
  }
  @Emit('selected')
  emitSelected() {
    const ids = this.isAloneType ? (this.selectAloneVal ?? []) : this.selectedItemIDlist;
    const { start_time, end_time, timezone, keyword, search_mode, addition } = this.indexItem;
    const payload = {
      start_time,
      end_time,
      timezone,
      ids,
      addition: addition || [],
      keyword: keyword || '',
      search_mode,
      selectIsUnionSearch: !this.isAloneType,
      items: ids.map(val => this.indexSetList.find((item) => item.index_set_id === val)),
      isUnionIndex: !this.isAloneType,
      sort_list: [],
    };
    if (payload.items.length === 1 && !payload.addition.length && !payload.keyword) {
      if (payload.items[0]?.query_string) {
        payload.keyword = payload.items[0].query_string;
        payload.search_mode = 'sql';
        payload.addition = [];
      } else if (payload.items[0]?.addition) {
        payload.addition = payload.items[0].addition;
        payload.search_mode = 'ui';
        payload.keyword = '';
      }
    }
    return payload;
  }

  mounted() {
    window.addEventListener('keydown', this.handleKeyDown);
  }

  beforeDestroy() {
    window.removeEventListener('keydown', this.handleKeyDown);
  }

  handleKeyDown(event: { ctrlKey: any; key: string; metaKey: any; preventDefault: () => void; }) {
    // 检查是否按下了 ⌘/⌘/Ctrl + O 或 Cmd + O
    const isCtrlO = event.ctrlKey && event.key === 'o';
    const isCmdO = event.metaKey && event.key === 'o';

    if (isCtrlO || isCmdO) {
      event.preventDefault();
      if (this.isShowSelectPopover) this.handleCloseSelectPopover();
      else this.toggleSelect(true);
    }
  }

  /** 判断当前索引集是否有权限 */
  isHaveAuthority(item: IndexSetOption) {
    if (item.tagAllID) {
      return true;
    }
    return item.permission?.[this.authorityMap.SEARCH_LOG_AUTH];
  }

  /** 选中索引集 */
  handleSelectIndex(val: string[]) {
    if (this.isAloneType) {
      if (val[0]) {
        this.selectAloneVal = [val[val.length - 1]];
      }
      this.handleCloseSelectPopover();
    } else {
      this.selectTagCatchIDList = val.filter((item: string) => item !== '-1');
      this.multipleFavoriteSelectID = null;
      this.multipleHistorySelectID = null;
    }
  }

  /** 选中全选时的数据过滤 */
  handelClickIndexSet(item: IndexSetOption) {
    if (item.index_set_id === '-1') {
      const allIn = this.havValRenderIDSetList.every(hItem => this.selectedItemIDlist.includes(hItem));
      if (allIn) {
        // 全选选中 清空 已有的过滤后的标签索引集id
        this.selectTagCatchIDList = this.selectedItemIDlist
          .filter(sItem => !this.havValRenderIDSetList.includes(sItem))
          .slice(0, MAX_UNION_INDEXSET_LIMIT); // 最多选20条数据
      } else {
        // 当前未全选中  则把过滤后的标签索引集id全放到缓存的id列表
        this.selectTagCatchIDList = [...new Set([...this.selectedItemIDlist, ...this.havValRenderIDSetList])].slice(
          0,
          MAX_UNION_INDEXSET_LIMIT,
        ); // 最多选10条数据
      }
    }
  }

  toggleSelect(val: boolean) {
    if (this.isShowSelectPopover === val) return;
    // 当前是否展示下拉列表
    this.isShowSelectPopover = val;
    if (!val) this.favoritePopoverVisible = false;
    if (val) {
      this.selectPopupZIndex = allocateOverlayZIndex('DROPDOWN');
      // 打开索引集下拉框 初始化单选的数据
      this.selectAloneVal = this.indexId ? [this.indexId] : [];
      if (this.isUnionSearch) {
        this.indexSearchType = 'union';
        this.selectTagCatchIDList = this.unionIndexList;
      } else {
        this.indexSearchType = 'single';
        this.selectTagCatchIDList = this.indexId ? [this.indexId] : [];
      }
      // #if MONITOR_APP !== 'apm' && MONITOR_APP !== 'trace'
      // 获取多选收藏
      this.getMultipleFavoriteList();
      // 获取单选或多选历史记录列表
      this.getIndexSetHistoryList(this.indexSearchType);
      // #endif
      // 获取到缓存的常用标签
      const tagCatchStr = localStorage.getItem('INDEX_SET_TAG_CATCH');
      const tagCatch = tagCatchStr ? JSON.parse(tagCatchStr) : {};
      this.oftenTags = tagCatch[this.spaceUid]?.oftenTags ?? [];
      // 监听选中的标签是否超过2行
      this.initResizeGroupStyle();
    } else {
      if (!this.selectTagCatchIDList.length) {
        if (this.indexSearchType === 'single' && this.changeTypeCatchIDlist.length) {
          this.selectTagCatchIDList = [...this.changeTypeCatchIDlist];
          this.indexSearchType = 'union';
        } else {
          this.indexSearchType = 'single';
        }
      }

      if (this.isAloneType) {
        const catchIndexSetStr = localStorage.getItem('CATCH_INDEX_SET_ID_LIST');
        const catchIndexSet = catchIndexSetStr ?? '{}';
        const catchIndexSetList = JSON.parse(catchIndexSet);
        catchIndexSetList[this.spaceUid] = this.selectAloneVal?.[0];
        localStorage.setItem('CATCH_INDEX_SET_ID_LIST', JSON.stringify(catchIndexSetList));
      }

      this.aloneHistory.length = 0;
      this.multipleHistory.length = 0;
      this.changeTypeCatchIDlist = [];
      this.filterTagID = null;
      setTimeout(() => {
        this.setTagLocal();
        this.oftenTags = [];
      }, 500);
      this.unobserveResizeGroupStyle();
      this.emitSelected();
    }
  }

  /**
   * @desc: 监听选的标签是否超过2行
   */
  initResizeGroupStyle() {
    this.resizeObserver = new ResizeObserver(entries => {
      for (const entry of entries) {
        this.isTagHave2Rows = entry.contentRect.height > 26;
      }
    });
    const element = document.querySelector('#union-tag-box');
    if (element) {
      this.resizeObserver.observe(element);
    }
  }

  unobserveResizeGroupStyle() {
    const element = document.querySelector('#union-tag-box');
    if (element) {
      this.resizeObserver?.unobserve(element);
    }
    this.resizeObserver = null;
    this.isTagHave2Rows = false;
  }

  handleCloseSelectPopover() {
    this.destroyPopoverInstance();
    this.toggleSelect(false);
  }

  /** 获取checkbox的布尔值 */
  getCheckedVal(indexSetID: string) {
    if (indexSetID === '-1') {
      return this.getIsAllCheck;
    }
    return this.selectedItemIDlist.includes(indexSetID);
  }

  // 申请索引集的搜索权限
  async applySearchAccess(item: IndexSetOption) {
    (this.$el as any).click(); // 手动关闭下拉
    try {
      this.$emit('update:basic-loading', true);
      await requestPermission(useApplicationStore(), {
        action_ids: [authorityMap.SEARCH_LOG_AUTH],
        resources: [
          {
            type: 'indices',
            id: item.index_set_id,
          },
        ],
      }, 'link');
    } catch (err) {
      console.warn(err);
    } finally {
      this.$emit('update:basic-loading', false);
    }
  }

  /** 单选情况下的收藏 */
  async handleCollection(item: { is_favorite: any; index_set_id: any; }, e?: MouseEvent|undefined) {
    e?.stopPropagation();
    if (this.isCollectionLoading) {
      return;
    }

    try {
      this.isCollectionLoading = true;
      const url = ServicesInstance.indexSet[item.is_favorite ? 'cancelMark' : 'mark'];

      await url({
          params: {
            index_set_id: item.index_set_id,
          },
        })
        .then(() => {
          if (window.__IS_MONITOR_COMPONENT__) {
            this.$emit('collection');
          } else {
            useRetrieveStore().getIndexSetList({ spaceUid: this.spaceUid, isLoading: false });
          }
        });
    } finally {
      this.isCollectionLoading = false;
    }
  }

  /** 已选tag中的删除事件 */
  handleCloseSelectTag(item: { index_set_id: any; }) {
    this.selectTagCatchIDList = this.selectTagCatchIDList.filter(catchVal => catchVal !== item.index_set_id);
    this.multipleFavoriteSelectID = null;
  }

  /** 切换多选或者单选 */
  handleClickSetType(type: IndexSetType) {
    this.indexSearchType = type;
    this.multipleHistorySelectID = null;
    this.getIndexSetHistoryList(type);

    if (type === 'single') {
      this.changeTypeCatchIDlist = this.selectTagCatchIDList;
      this.selectTagCatchIDList = this.indexId ? [this.indexId] : [];
    } else {
      this.selectTagCatchIDList = this.changeTypeCatchIDlist;
    }
  }

  /** 切换收藏或历史 */
  handleTabChange(val: ActiveType) {
    this.activeTab = val;
    this.multipleFavoriteSelectID = null;
    this.multipleHistorySelectID = null;
  }

  /** 点击收藏 */
  handleClickFavorite(item: IndexSetOption) {
    if (this.isAloneType) {
      this.selectAloneVal = [String(item.index_set_id)];
      this.handleCloseSelectPopover();
      this.multipleFavoriteSelectID = null;
    } else {
      this.multipleFavoriteSelectID = item.id ?? null;
      this.selectTagCatchIDList = item.index_set_ids!.map((sItem: unknown) => String(sItem));
    }
  }

  /** 取消收藏 */
  handleCancelFavorite(item: IndexSetOption, e?: MouseEvent) {
    e?.stopPropagation();
    if (this.isAloneType) {
      this.handleCollection(item);
    } else {
      this.handleMultipleCollection(item);
    }
  }

  /** 删除历史记录 */
  async handleDeleteHistory(item: IndexSetOption | null, e?: MouseEvent, isDeleteAll = false) {
    e?.stopPropagation();
    try {
      await ServicesInstance.unionSearch.unionDeleteHistory({
          data: {
            space_uid: this.spaceUid,
            index_set_type: this.indexSearchType,
            history_id: item?.id,
            is_delete_all: isDeleteAll,
          },
        })
        .then(() => {
          this.getIndexSetHistoryList(this.indexSearchType, true);
        });
    } catch {
      // 删除失败时保留当前历史记录，错误由请求层统一处理
    }
  }

  /** 点击历史记录 */
  handleClickHistory(item: IndexSetOption) {
    this.multipleHistorySelectID = item.id ?? null;
    this.selectTagCatchIDList = item.index_set_ids!.map((sItem: unknown) => String(sItem));
  }

  /** 多选情况下的取消收藏 */
  async handleMultipleCollection(item: { id: any; }) {
    if (this.isCollectionLoading) {
      return;
    }

    try {
      this.isCollectionLoading = true;

      await ServicesInstance.unionSearch.unionDeleteFavorite({
          params: {
            favorite_union_id: item.id,
          },
        })
        .then(() => {
          this.multipleFavoriteSelectID = null;
          this.getMultipleFavoriteList();
        });
    } finally {
      this.isCollectionLoading = false;
    }
  }

  /** 收藏该组合 */
  handleClickFavoritePopoverBtn(type: string) {
    if (type === 'add') {
      assertValidForm(this.checkInputFormRef).then(
        async () => {
          await ServicesInstance.unionSearch.unionCreateFavorite({
              data: {
                space_uid: this.spaceUid,
                name: this.verifyData.favoriteName,
                index_set_ids: this.selectTagCatchIDList,
              },
            })
            .then(res => {
              this.verifyData.favoriteName = '';
              this.favoritePopoverVisible = false;
              this.getMultipleFavoriteList();
              this.multipleFavoriteSelectID = res.data.id;
            });
        },
        () => {},
      );
    } else {
      this.favoritePopoverVisible = false;
    }
  }

  /** 获取多选时候的列表 */
  async getMultipleFavoriteList() {
    await ServicesInstance.unionSearch.unionFavoriteList({
        params: {
          space_uid: this.spaceUid,
        },
      })
      .then(res => {
        this.multipleFavorite = res.data;
      });
  }

  /**
   * @desc: 移动
   * @param {String} moveType 移动类型 左还是右
   */
  scrollMove(moveType: string) {
    const leftPx = moveType === 'left' ? this.tagBoxRef.scrollLeft - 550 : this.tagBoxRef.scrollLeft + 550;
    this.tagBoxRef.scrollTo({
      left: leftPx,
      behavior: 'smooth',
    });
  }

  /** 点击标签过滤 */
  handleClickTag(tagID: number) {
    this.oftenTags = this.oftenTags.filter(item => item !== tagID);
    this.oftenTags.unshift(tagID);
    this.filterTagID = this.filterTagID === tagID ? null : tagID;
  }

  /**
   * @desc: 存储并设置常用标签
   * @param {Number} expires 过期时间 单位：秒
   */
  setTagLocal(expires = 259_200) {
    const tagCatchStr = localStorage.getItem('INDEX_SET_TAG_CATCH');
    const tagCatch = tagCatchStr ? JSON.parse(tagCatchStr) : {};
    Object.assign(tagCatch, {
      [this.spaceUid]: {
        spaceUid: this.spaceUid,
        oftenTags: this.oftenTags, // 缓存的标签
        expires: Date.now() + expires * 1000, // 过期时间
      },
    });
    localStorage.setItem('INDEX_SET_TAG_CATCH', JSON.stringify(tagCatch));
  }

  /** 获取常用标签 */
  showLabelSelectList() {
    const labelMapIDs = this.labelSelectList.map(item => item.tag_id);
    const tagCatchStr = localStorage.getItem('INDEX_SET_TAG_CATCH');
    const tagCatch = tagCatchStr ? JSON.parse(tagCatchStr) : {};
    // 更新标签时 删除已过期的业务标签
    const newTagCatch = Object.entries(tagCatch).reduce((pre, [curKey, curVal]) => {
      if ((curVal as any).expires > Date.now()) {
        pre[curKey] = curVal as { expires: number; oftenTags: number[] };
      }
      return pre;
    }, {} as Record<string, { expires: number; oftenTags: number[] }>);
    localStorage.setItem('INDEX_SET_TAG_CATCH', JSON.stringify(newTagCatch));
    const commonIDList = newTagCatch[this.spaceUid]?.oftenTags ?? [];
    // 常用标签
    const currentTagList = commonIDList
      .filter((cTag: number) => labelMapIDs.includes(cTag))
      .map((tagID: number) => {
        return this.labelSelectList.find(lTag => lTag.tag_id === tagID);
      });
    // 非常用标签
    const unCommonList = this.labelSelectList.filter(item => !commonIDList.includes(item.tag_id));
    return [...currentTagList, ...unCommonList];
  }

  /** 多选时索引集禁用判断 */
  getDisabled(indexID: string) {
    return this.isOverSelect && !this.selectTagCatchIDList.includes(indexID);
  }

  /** 获取当前活跃的收藏 */
  favoriteActive(item: IndexSetOption) {
    return this.isAloneType
      ? String(item.index_set_id) === this.selectedItem.index_set_id
      : item.id === this.multipleFavoriteSelectID;
  }

  /**
   * @desc: 获取历史记录
   * @param {IndexSetType} queryType 历史记录类型
   * @param {Boolean} isForceRequest 是否强制请求
   */
  getIndexSetHistoryList(queryType: IndexSetType = 'single', isForceRequest = false) {
    if (window?.__IS_MONITOR_TRACE__) {
      return;
    }
    // 判断当前历史记录数组是否需要请求
    const isShouldQuery = queryType === 'single' ? !!this.aloneHistory.length : !!this.multipleHistory.length;
    // 判断是否需要更新历史记录
    if ((!isForceRequest && isShouldQuery) || this.historyLoading) {
      return;
    }

    this.historyLoading = true;
    const target = queryType === 'single' ? this.aloneHistory : this.multipleHistory;
    ServicesInstance.unionSearch.unionHistoryList({
        data: {
          space_uid: this.spaceUid,
          index_set_type: queryType,
        },
      })
      .then(res => {
        const result = (res.data ?? []).slice(0, 10);
        target.splice(0, target.length, ...result);
      })
      .finally(() => {
        this.historyLoading = false;
      });
  }

  /** 检查收藏名 */
  checkFavoriteName() {
    return !this.multipleFavorite.some(item => item.name === this.verifyData.favoriteName.trim());
  }

  getOptionName(item: IndexSetOption) {
    return `${item.indexName}${item.lightenName}${item.tagSearchName ?? ''}`;
  }

  handleHoverIndexName(e: MouseEvent, item: IndexSetOption) {
    const isOverflowing = (e.target as HTMLElement).scrollWidth > (e.target as HTMLElement).clientWidth;
    const str = isOverflowing ? `${item.indexName} <br/> ${item.lightenName}` : item.lightenName;
    this.destroyPopoverInstance();
    if (!this.namePopoverInstance) {
      this.namePopoverInstance = createAnchorPopover(e.target, {
        content: `<span style='font-size: 12px;'>${xssFilter(str)}</span>`,
        arrow: true,
        boundary: 'viewport',
        placement: 'top-start',
        onHidden: () => {
          this.destroyPopoverInstance();
        },
      });
      this.namePopoverInstance.show();
    }
  }

  destroyPopoverInstance() {
    this.namePopoverInstance?.hide();
    this.namePopoverInstance?.destroy();
    this.namePopoverInstance = null;
  }

  render() {
    const labelFilter = () => {
      return (
        <div
          class={['label-filter', 'custom-btn', { 'not-label': !this.labelSelectList.length }]}
          v-en-class='en-label-btn'
        >
          {!window?.__IS_MONITOR_TRACE__ && (
            <div class='select-type-btn'>
              {this.typeBtnSelectList.map(item => (
                <div
                  key={item.id}
                  class={{ active: this.indexSearchType === item.id }}
                  onClick={() => this.handleClickSetType(item.id as IndexSetType)}
                >
                  {item.label}
                </div>
              ))}
            </div>
          )}
          {!!this.labelSelectList.length && (
            <div class='label-tag-container'>
              <div
                ref='tagBox'
                style={{ color: 'var(--bk-text-body)' }}
                class='tag-box'
              >
                {this.showLabelSelectList().map(item => (
                  <div key={item.tag_id}>
                    <span
                      class={[
                        'tag-item',
                        {
                          'tag-select': this.filterTagID === item.tag_id,
                        },
                      ]}
                      onClick={() => this.handleClickTag(item.tag_id)}
                    >
                      {item.name}
                    </span>
                  </div>
                ))}
              </div>
              <div
                class='move-icon left-icon'
                onClick={() => this.scrollMove('left')}
              >
                <i class='bk-icon icon-angle-left-line' />
              </div>
              <div
                class='move-icon right-icon'
                onClick={() => this.scrollMove('right')}
              >
                <i class='bk-icon icon-angle-right-line' />
              </div>
            </div>
          )}
        </div>
      );
    };
    const favoriteListDom = () => {
      return (
        <ul class='favorite-list'>
          {this.showFavoriteList.length ? (
            this.showFavoriteList.map(item => (
              <li
                key={item.id ?? item.index_set_id}
                class={[
                  'favorite-item',
                  {
                    active: this.favoriteActive(item),
                  },
                ]}
                onClick={() => this.handleClickFavorite(item)}
              >
                <span class='name title-overflow'>
                  {item.isNotVal && <i class='not-val' />}
                  <span>{item.name}</span>
                </span>
                <span
                  class='cancel'
                  onClick={e => this.handleCancelFavorite(item, e)}
                >
                  {this.$t('取消收藏')}
                </span>
              </li>
            ))
          ) : (
            <EmptyStatus showText={false}>{this.$t('暂无收藏')}</EmptyStatus>
          )}
        </ul>
      );
    };
    const historyListDom = () => {
      return (
        <div class='history'>
          {!!this.historyListNum && (
            <div class='top-clear'>
              <span>{`${this.historyListNum}/10`}</span>
              <span
                style={{ color: 'var(--bk-text-body)' }}
                class='clear-btn'
                onClick={e => this.handleDeleteHistory(null, e, true)}
              >
                <i
                  style={{ fontSize: '14px', marginTop: '1px' }}
                  class='bklog-icon bklog-saoba'
                />
                <span>{this.$t('清空')}</span>
              </span>
            </div>
          )}
          {this.isAloneType ? (
            <ul
              style={{ color: 'var(--bk-text-body)' }}
              class='history-alone-list'
            >
              {this.historyLoading ? (
                <li>{renderDropdownListSkeleton()}</li>
              ) : this.aloneHistory.length ? (
                this.aloneHistory.map(item => (
                  <li
                    key={item.id ?? item.index_set_id}
                    class={[
                      'history-alone-item',
                      {
                        active: this.favoriteActive(item),
                      },
                    ]}
                    onClick={() => this.handleClickFavorite(item)}
                  >
                    <span class='name title-overflow'>{item.index_set_name}</span>
                    <i
                      class='bk-icon icon-close-circle-shape'
                      onClick={e => this.handleDeleteHistory(item, e)}
                    />
                  </li>
                ))
              ) : (
                <EmptyStatus />
              )}
            </ul>
          ) : (
            <ul
              class='history-multiple-list'
            >
              {this.historyLoading ? (
                <li>{renderDropdownListSkeleton()}</li>
              ) : this.multipleHistory.length ? (
                this.multipleHistory.map(item => (
                  <li
                    key={item.id}
                    class={[
                      'history-multiple-item',
                      {
                        active: this.multipleHistorySelectID === item.id,
                      },
                    ]}
                    onClick={() => this.handleClickHistory(item)}
                  >
                    <div class='tag-box'>
                      {item.index_set_names?.map((setName: string) => (
                        <TTag
                          key={setName}
                          class={['title-overflow', 'tag-item']}

                          v-log-overflow-tips variant='light' data-v2-display='tag'
                        >
                          {setName}
                        </TTag>
                      ))}
                    </div>
                    <i
                      class='bk-icon icon-close-circle-shape'
                      onClick={e => this.handleDeleteHistory(item, e)}
                    />
                  </li>
                ))
              ) : (
                <EmptyStatus />
              )}
            </ul>
          )}
        </div>
      );
    };
    const favoriteAndHistory = () => {
      if (window?.__IS_MONITOR_COMPONENT__ || window?.__IS_MONITOR_TRACE__) {
        return null;
      }
      return (
        <div class='favorite-and-history'>
          <Tabs
            value={this.activeTab}
            theme='card'
            onChange={value => {
              if (value === 'favorite' || value === 'history') this.handleTabChange(value);
            }}
          >
            {this.tabPanels.map(panel => (
              <TabPanel
                key={panel.name}
                value={panel.name}
                v-slots={{
                  label: () => (
                    <div class='top-label'>
                      <i class={panel.icon} />
                      <span class='panel-name'>{panel.label}</span>
                    </div>
                  ),
                }}
              />
            ))}
          </Tabs>
          {this.activeTab === 'favorite' ? favoriteListDom() : historyListDom()}
        </div>
      );
    };
    const selectIndexContainer = () => {
      if (window?.__IS_MONITOR_TRACE__) {
        return null;
      }
      return (
        <div
          class='select-index-container'
          v-show={!!this.selectedItemList.length && !this.isAloneType}
        >
          <div class='title'>
            <div class='index-select'>
              <i18n
                style='color: var(--bk-text-caption);'
                path='已选择{0}个索引集'
              >
                {this.selectedItemList.length}
              </i18n>
              {this.isOverSelect && <span class='over-select'>{this.$t('每次最多可选择20项')}</span>}
            </div>
            <TPopup
              attach='body'
              placement='bottom-left'
              trigger='click'
              showArrow
              overlayClassName='new-favorite-popover'
              popperOptions={{ strategy: 'fixed', modifiers: [{ name: 'offset', options: { offset: [0, 8] } }] }}
              visible={this.favoritePopoverVisible && !!this.selectedItemList.length && !this.isAloneType}
              onVisibleChange={visible => (this.favoritePopoverVisible = visible)}
              v-slots={{
                content: () => (
                  <div>
                    <t-form required-mark-position='right'
                      ref='checkInputForm'
                      style={{ width: '100%' }}
                      labelWidth={0}
                      {...{
                        ...{
                          data: this.verifyData,
                          rules: this.rules,
                        },
                      }}
                    >
                      <t-form-item required-mark={false} name='favoriteName'>
                        <span style='color: var(--bk-text-body);'>{this.$t('收藏名称')}</span>
                        <t-input
                          v-model={this.verifyData.favoriteName}
                          clearable
                          onEnter={() => this.handleClickFavoritePopoverBtn('add')}
                          placeholder=''
                        />
                      </t-form-item>
                    </t-form>
                    <div class='operate-button'>
                      <TButton

                        onClick={() => this.handleClickFavoritePopoverBtn('add')} variant={(true) ? 'text' : ('base')}
                      >
                        {this.$t('确认收藏')}
                      </TButton>
                      <TButton theme="default"

                        onClick={() => this.handleClickFavoritePopoverBtn('cancel')} variant={(true) ? 'text' : ('base')}
                      >
                        {this.$t('取消')}
                      </TButton>
                    </div>
                  </div>
                ),
              }}
              disabled={!!this.multipleFavoriteSelectID}
            >
              <span class='favorite-btn'>
                <i
                  class={[
                    this.multipleFavoriteSelectID ? 'bklog-icon bklog-lc-star-shape' : 'log-icon bk-icon icon-star',
                  ]}
                />
                <span>{this.$t('收藏该组合')}</span>
              </span>
            </TPopup>
          </div>
          <div
            id='union-tag-box'
            class='index-tag-box'
          >
            {this.selectedItemList.map((item: IndexSetOption) => (
              <TTag
                key={item.id ?? item.index_set_id}
                style='background: var(--bklog-surface-disabled);'
                variant={"outline"}
                closable
                onClose={() => this.handleCloseSelectTag(item)} data-v2-display='tag'
              >
                <span class='tag-name'>
                  {item.isNotVal && <i class='not-val' />}
                  <span
                    class='title-overflow'
                    v-log-overflow-tips
                  >
                    {item.indexName}
                  </span>
                </span>
              </TTag>
            ))}
          </div>
        </div>
      );
    };
    const indexHandDom = (item: IndexSetOption) => {
      if (this.isAloneType) {
        return window.__IS_MONITOR_COMPONENT__ ? undefined : (
          <span
            class={[item.is_favorite ? 'bklog-icon bklog-lc-star-shape' : 'log-icon bk-icon icon-star no-show-star']}
            onClick={e => this.handleCollection(item, e)}
          />
        );
      }
      return (
        <TCheckbox
          checked={this.getCheckedVal(item.index_set_id)}
          disabled={this.getDisabled(item.index_set_id)}
        />
      );
    };
    const selectGroupDom = () => {
      return (
        <>
          {this.renderOptionList.filter(group => group.children.length).map(group => (
            <TOptionGroup
              key={group.name}
              label={[group.name, group.children[0]?.no_data_check_time].filter(Boolean).join(' · ')}
            >
              {group.children.map(item => (
                <TOption
                  key={item.index_set_id}
                  value={String(item.index_set_id)}
                  class={['custom-no-padding-option', { 'union-select-item': !this.isAloneType }]}
                  disabled={this.getDisabled(item.index_set_id) || !this.isHaveAuthority(item)}
                  label={this.getOptionName(item)}
                >
                  {this.isHaveAuthority(item) ? (
                    <div
                      class='authority'
                      onClick={event => {
                        if (item.index_set_id !== '-1') return;
                        event.stopPropagation();
                        this.handelClickIndexSet(item);
                      }}
                    >
                      <span class='index-info'>
                        {(this.isAloneType || item.index_set_id === '-1') && indexHandDom(item)}
                        {item.isNotVal && <i class='not-val' />}
                        <span
                          style={{ color: 'var(--bk-text-body)' }}
                          class='index-name'
                          onMouseenter={e => this.handleHoverIndexName(e, item)}
                        >
                          {item.indexName}
                        </span>
                      </span>
                      <div class='index-tags'>{getLabelDom(item.tags)}</div>
                    </div>
                  ) : (
                    <div
                      class='option-slot-container no-authority'
                      onClick={e => e.stopPropagation()}
                    >
                      <span class='text'>{item.indexName + item.lightenName}</span>
                      <span
                        class='apply-text'
                        onClick={() => this.applySearchAccess(item)}
                      >
                        {this.$t('申请权限')}
                      </span>
                    </div>
                  )}
                </TOption>
              ))}
            </TOptionGroup>
          ))}
        </>
      );
    };
    const getLabelDom = (tags: IndexSetTag[] = []) => {
      const showTags = tags
        .filter((tag) => tag.tag_id !== 4)
        .sort((_a: IndexSetTag, b: IndexSetTag) => (b.tag_id === this.filterTagID ? 1 : -1))
        .slice(0, 2);
      return showTags.map((tag: IndexSetTag) => (
        <span
          key={tag.tag_id}
          class={['tag-card title-overflow', `tag-card-${tag.color}`]}
          v-log-overflow-tips
        >
          {tag.name}
        </span>
      ));
    };
    const triggerSlot = () => (
      <SelectIndexSetInput
        isAloneType={this.isAloneType}
        isShowSelectPopover={this.isShowSelectPopover}
        selectedItem={this.selectedItem}
        selectedItemList={this.selectedItemList}
      />
    );

    return (
      <TSelect
        style='max-width: 600px;'
        class={[
          'retrieve-index-select',
          { 'is-default-trigger': !(this.selectedItemList.length || this.selectedItem?.index_set_name) },
        ]}
        value={this.isAloneType ? (this.selectAloneVal ?? this.selectTagCatchIDList)[0] : this.selectTagCatchIDList}
        popupVisible={this.isShowSelectPopover}
        v-loading={{
          loading: this.basicLoading && !(this.selectedItemList.length || this.selectedItem?.index_set_name),
          indicator: () => <DropdownLoadingSkeleton rows={1} />,
          size: 'small',
          zIndex: 10,
        }}
        clearable={false}
        data-test-id='dataQuery_div_indexSetSelect'
        filterable
        multiple={!this.isAloneType}
        placeholder={this.placeholderText}
        popupProps={{
          overlayClassName: 'retrieve2-index-select-popover',
          overlayInnerStyle: { minWidth: '600px', maxHeight: '440px', overflowY: 'auto' },
          ...(this.popoverOptions ?? {}),
          zIndex: this.selectPopupZIndex,
        }}
        valueDisplay={() => triggerSlot()}
        onChange={value => {
          if (Array.isArray(value)) {
            const ids = value.map(String);
            if (ids.includes('-1')) {
              const allOption = this.renderOptionList.flatMap(group => group.children).find(item => item.index_set_id === '-1');
              if (allOption) this.handelClickIndexSet(allOption);
            } else {
              this.handleSelectIndex(ids);
            }
          } else if (typeof value === 'string') {
            this.handleSelectIndex([value]);
          }
        }}
        onPopupVisibleChange={this.toggleSelect}
        v-slots={{
          panelTopContent: () => (
            <>
              {labelFilter()}
              {favoriteAndHistory()}
              {selectIndexContainer()}
              {this.basicLoading && !this.indexSetList.length && renderDropdownListSkeleton()}
            </>
          ),
        }}
      >
        {selectGroupDom}
      </TSelect>
    );
  }
}
