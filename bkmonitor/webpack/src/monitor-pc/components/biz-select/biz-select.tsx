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
import { Component, Emit, Prop, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import {
  DIRECTORY_SPACE_TYPES,
  getSpaceSearchRank,
  searchLocalSpaceRows,
  SpaceDirectoryMenu,
  supportsSpaceDirectoryPages,
} from 'monitor-common/utils/space-directory';
import { Debounce } from 'monitor-common/utils/utils';

import { SPACE_FIRST_CODE_COLOR_MAP, SPACE_TYPE_MAP } from '../../common/constant';
import authorityStore from '../../store/modules/authority';
import { Storage } from '../../utils';
import List, { type IListItem, ETagsType } from './list';

import type { ISpaceItem } from '../../types';

import './biz-select.scss';
/** 业务组件常用的业务缓存key */
const BIZ_SELECTOR_COMMON_IDS = 'BIZ_SELECTOR_COMMON_IDS';
/** 业务组件常用业务缓存最大个数 */
const BIZ_SELECTOR_COMMON_MAX = 5;
const BIZ_INITIAL_SKELETON_COUNT = 8;
const BIZ_APPEND_SKELETON_COUNT = 3;
const BIZ_SKELETON_NAME_WIDTHS = [120, 148, 96, 132, 160, 108, 140, 112];
const BIZ_COLOR_LIST = [
  '#7250A9',
  '#3563BE',
  '#3799BA',
  '#4FB17F',
  '#86AF4A',
  '#E9AE1D',
  '#EB9258',
  '#D36C68',
  '#BC4FB3',
];
export type ThemeType = 'dark' | 'light';
interface IEvents {
  onChange: number;
  onOpenSpaceManager: () => void;
}
interface IProps {
  bizList: ISpaceItem[];
  canSetDefaultSpace?: boolean;
  isShowCommon?: boolean;
  isShrink?: boolean;
  minWidth?: number;
  rememberDirectory?: boolean;
  remote?: boolean;
  stickyList?: string[];
  theme?: ThemeType;
  value: number;
  zIndex?: number;
}
/**
 * 业务选择器组件
 */
@Component
export default class BizSelect extends tsc<IProps, IEvents> {
  @Prop({ default: false, type: Boolean }) remote: boolean;
  @Prop({ default: false, type: Boolean }) rememberDirectory: boolean;
  @Prop({ default: () => [], type: Array }) bizList: ISpaceItem[];
  @Prop({ default: '', type: [Number, String] }) value: number;
  @Prop({ default: false, type: Boolean }) isShrink: boolean; // 是否收起显示首字母
  @Prop({ default: true, type: Boolean }) isShowCommon: boolean; // 是否展示常用
  @Prop({ default: null, type: Number }) zIndex: number;
  @Prop({ default: 200, type: Number }) minWidth: number;
  @Prop({ default: () => [], type: Array }) stickyList: string[]; // 置顶空间的uid
  @Prop({
    default: 'light',
    type: String,
    validator: (val: string) => ['dark', 'light'].includes(val),
  })
  theme: ThemeType;
  /** 可设置默认空间 */
  @Prop({ default: true, type: Boolean }) canSetDefaultSpace: boolean;
  @Ref() menuSearchInput: any;
  @Ref() popoverRef: any;
  @Ref('typeList') typeListRef: HTMLDivElement;
  @Ref('bizList') bizListRef: HTMLUListElement;

  /** 点击只发起选择，父组件更新 value 后才记入常用业务。 */
  requestedBizId: number = null;

  menu = new SpaceDirectoryMenu();
  waitingForSearch = false;
  requestedPageRow: ISpaceItem = null;
  selectedPageRow: ISpaceItem = null;
  demoPageRow: ISpaceItem = null;
  demoPageContext = '';
  searchVersion = 0;
  popoverVersion = 0;
  get paged() {
    return this.remote && supportsSpaceDirectoryPages();
  }
  get listLoading() {
    return this.waitingForSearch || (this.paged && this.pages.isLoading);
  }
  get pages() {
    return this.menu.pages;
  }
  get directoryContext() {
    return JSON.stringify([
      this.$route?.path,
      this.$store?.getters.bizId,
      this.$store?.getters.userName,
      this.$store?.getters.isSuperUser,
      this.value,
      this.stickyList,
      this.isShowCommon && this.commonListIds,
    ]);
  }
  get directoryOptions() {
    return { query: this.keyword, type: this.searchTypeId };
  }
  get directoryReferences() {
    return { bkBizIds: this.isShowCommon ? this.commonListIds : [], spaceUids: this.stickyList, includeDemo: true };
  }
  updateDirectoryRows(preferCurrent?: boolean) {
    this.bizListFilter = this.getBizListFilter();
    if (this.paged && !this.keyword && !this.searchTypeId) {
      this.demoPageRow = this.pages.items.find(row => row.is_demo);
      this.demoPageContext = this.menu.context;
    }
    if (preferCurrent !== undefined) this.resetHighlight(preferCurrent);
  }
  prepareDirectory(opening = false) {
    if (this.menu.activate(this.directoryContext, this.directoryOptions, this.rememberDirectory) || opening) {
      this.updateDirectoryRows(!this.keyword && (!this.searchTypeId || opening));
    }
  }
  @Watch('directoryContext')
  refreshDirectoryContext() {
    if (!this.paged) return;
    if (this.showBizList) {
      this.searchVersion++;
      void this.loadDirectory();
    } else if (this.rememberDirectory && this.menu.prefetch(this.directoryContext, this.directoryReferences)) {
      this.searchTypeId = '';
      this.bizListFilter = [];
      this.demoPageRow = null;
      this.highlightId = null;
    }
  }
  async loadDirectory(append = false, opening = false) {
    if (!this.showBizList || !this.paged) return false;
    this.prepareDirectory(opening);
    if (!append) this.waitingForSearch = false;
    const context = this.directoryContext;
    const changed = await this.menu.load(this.directoryOptions, this.directoryReferences, append);
    if (changed && this.showBizList && context === this.directoryContext) {
      this.updateDirectoryRows(append ? undefined : !this.keyword && !this.searchTypeId);
      this.continueDirectoryIfNeeded();
      return true;
    }
    return false;
  }
  continueDirectoryIfNeeded() {
    this.$nextTick?.(() => {
      const el = this.bizListRef;
      if (
        !this.showBizList ||
        !this.paged ||
        this.listLoading ||
        !this.pages.hasMore ||
        this.pages.failed ||
        this.pages.partial
      ) {
        return;
      }
      if (el && el.clientHeight > 0 && el.scrollHeight <= el.clientHeight + 1) {
        void this.loadDirectory(true);
      }
    });
  }
  beforeDestroy() {
    this.showBizList = false;
    this.searchVersion++;
    this.popoverVersion++;
    this.menu.destroy();
  }
  showBizList = false;
  keyword = '';

  listWidth = 200;

  /** 操作缓存实例 */
  storage: Storage = null;
  /** 常用业务id */
  commonListIds: number[] = [];
  searchTypeId = '';
  bizBgColor = '';

  bizListFilter: IListItem[] = [];

  /* 当前过滤后的普通列表（存原始引用，分页时再物化） */
  generalList: readonly ISpaceItem[] = [];
  pagination: {
    count: number;
    current: number;
    data: IListItem[];
    limit: number;
  } = {
    current: 1,
    count: 0,
    limit: 20,
    data: [],
  };

  /* type栏左右切换数据 */
  typeWrapInfo = {
    showBtn: false,
    nextDisable: false,
    preDisable: false,
  };

  firstCodeBgColor = '';
  /** 键盘高亮项 id，undefined 表示当前无高亮 */
  highlightId: null | number | string = null;

  created() {
    this.bizBgColor = this.$store.getters.bizBgColor || this.getRandomColor();

    this.getFirstCodeBgColor();
  }
  @Watch('bizList')
  refreshOpenList() {
    if (!this.popoverRef?.instance?.state?.isVisible) return;
    if (!this.paged && this.keyword.trim()) void this.refreshLocalSearch(++this.searchVersion);
    else this.bizListFilter = this.getBizListFilter();
  }
  get spaceTypeIdList() {
    const spaceTypeMap: Record<string, any> = {};
    for (const item of this.bizList) {
      spaceTypeMap[item.space_type_id] = 1;
      if (item.space_type_id === 'bkci' && item.space_code) {
        spaceTypeMap.bcs = 1;
      }
    }
    return (
      this.paged ? [...new Set([...DIRECTORY_SPACE_TYPES, ...Object.keys(spaceTypeMap)])] : Object.keys(spaceTypeMap)
    ).map(key => ({
      id: key,
      name: SPACE_TYPE_MAP[key]?.name || this.$t('未知'),
      styles: (this.theme === 'dark' ? SPACE_TYPE_MAP[key]?.dark : SPACE_TYPE_MAP[key]?.light) || {},
    }));
  }

  mounted() {
    this.storage = new Storage();
    this.commonListIds = this.storage.get(BIZ_SELECTOR_COMMON_IDS) || [];
  }

  /** 当前选中的业务 */
  get curentBizItem() {
    return (
      this.$store.getters.bizIdMap?.get?.(this.value) ||
      this.bizList.find(item => item.id === this.value) ||
      (this.selectedPageRow?.id === this.value ? this.selectedPageRow : undefined)
    );
  }
  /** 业务名 */
  get bizName() {
    return this.curentBizItem?.space_name || '';
  }
  /** 业务首字母 */
  get bizSortNameKey() {
    const name = this.curentBizItem?.space_name || this.curentBizItem?.py_text || '';
    return name
      ?.replace?.(/^\[\d+\]/, '')
      ?.trim()
      ?.slice(0, 1)
      ?.toLocaleUpperCase();
  }
  /* 当前业务的ID */
  get currentBizId() {
    return this.curentBizItem?.space_type_id === ETagsType.BKCC
      ? `#${this.curentBizItem?.id}`
      : this.curentBizItem?.space_id || this.curentBizItem?.space_code || '';
  }
  /** 下拉中可键盘选中的业务项（跳过分组标题） */
  get keyboardItems(): IListItem[] {
    const items: IListItem[] = [];
    for (const group of this.bizListFilter) {
      if (group.children?.length) {
        items.push(...group.children);
      }
    }
    return items;
  }

  /**  */
  get demo() {
    return (
      this.bizList.find(item => item.is_demo) ??
      (this.paged && this.menu.context === this.demoPageContext ? this.demoPageRow : undefined)
    );
  }

  @Watch('value')
  valueChange() {
    this.cacheSelectedBiz();
    this.bizBgColor = this.getRandomColor();
    this.getFirstCodeBgColor();
  }
  // @Watch('isShrink')
  // isShrinkChange(val: boolean) {
  //   val && this.showBizList && this.popoverRef?.instance?.hide();
  // }

  /** 搜索操作 */
  handleBizSearch(keyword = '') {
    if (!this.showBizList || this.keyword === keyword) return;
    this.keyword = keyword;
    const version = ++this.searchVersion;
    if (this.paged) {
      this.prepareDirectory();
      if (!keyword) {
        void this.loadDirectory();
        return;
      }
      this.waitingForSearch = true;
    } else {
      this.bizListFilter = [];
      this.highlightId = null;
      this.waitingForSearch = true;
    }
    this.applyBizSearch(version);
  }

  @Debounce(300)
  applyBizSearch(version: number) {
    if (version !== this.searchVersion) return;
    if (this.paged) {
      if (this.showBizList) void this.loadDirectory();
      return;
    }
    void this.refreshLocalSearch(version);
  }

  async refreshLocalSearch(version: number) {
    if (this.keyword.trim()) {
      this.bizListFilter = [];
      this.highlightId = null;
      this.waitingForSearch = true;
      const current = () => this.showBizList && version === this.searchVersion;
      const rows = await searchLocalSpaceRows(this.bizList, this.directoryOptions, { current });
      if (!current()) return;
      this.generalList = Object.freeze(rows);
      this.setPaginationData(true);
      this.bizListFilter = rows.length ? [{ id: 'general', name: '', children: this.pagination.data }] : [];
    } else {
      this.bizListFilter = this.getBizListFilter();
    }
    this.waitingForSearch = false;
    this.resetHighlight(false);
  }

  @Emit('change')
  handleBizChange(id: number) {
    if (this.paged) this.requestedPageRow = this.pages.items.find(row => row.id === id) ?? this.demoPageRow;
    this.popoverRef.instance.hide();
    this.requestedBizId = id;
    if (id === this.value) this.cacheSelectedBiz();
    return id;
  }
  /** 仅对需要展示的项做字段物化，避免 20 万级全量拷贝 */
  toListItem(item: ISpaceItem): IListItem {
    const tags: IListItem['tags'] = [
      { id: item.space_type_id, name: item.type_name, type: item.space_type_id as ETagsType },
    ];
    if (item.space_type_id === 'bkci' && item.space_code) {
      tags.push({ id: 'bcs', name: this.$tc('容器项目'), type: ETagsType.BCS });
    }
    const listItem: IListItem = {
      ...item,
      name: item.space_name.replace(/\[.*?\]/, ''),
      tags,
    };
    return listItem;
  }
  /** 业务列表过滤：热路径只收集原始引用，展示字段延迟到分页/置顶/常用物化 */
  getBizListFilter() {
    const stickyList: IListItem = {
      id: null,
      name: this.$tc('置顶'),
      children: [],
    };
    const commonList: IListItem = {
      id: null,
      name: this.$tc('常用的'),
      children: [],
    };
    const list: IListItem = {
      id: 'general',
      name: '' /** 普通列表 */,
      children: [],
    };
    const keyword = this.keyword.trim().toLocaleLowerCase();
    const stickySet = new Set(this.stickyList);
    const commonSet = this.isShowCommon ? new Set(this.commonListIds) : null;
    const commonRows = new Map<number, ISpaceItem>();
    const generalRows: ISpaceItem[] = [];

    // 外部授权页只为管理员在列表首位提供“全部”；该选项由页面定义，不在空间目录内。
    const allOption = this.paged && this.bizList[0]?.id === 0 ? this.bizList[0] : null;
    const rows = this.paged ? this.pages.items : this.bizList;
    for (const item of allOption ? [allOption, ...rows] : rows) {
      // 类型筛选：不命中直接跳过
      if (this.searchTypeId) {
        const typeMatched =
          this.searchTypeId === 'bcs'
            ? item.space_type_id === 'bkci' && !!item.space_code
            : item.space_type_id === this.searchTypeId;
        if (!typeMatched) continue;
      }
      // 无关键字时跳过字符串匹配（空串 indexOf 恒真，会误触发全量 toLocaleLowerCase）
      if (keyword) {
        // 远端已经按匹配度排序；置顶、常用仅在浏览目录时分组。
        if (item !== allOption || getSpaceSearchRank(item, keyword) !== null) generalRows.push(item);
      } else if (stickySet.has(item.space_uid)) {
        stickyList.children.push(this.toListItem(item));
      } else if (commonSet?.has(item.id)) {
        commonRows.set(item.id, item);
      } else {
        generalRows.push(item);
      }
    }
    // general 仅存原始引用，分页时再物化
    this.generalList = generalRows;
    for (const id of this.commonListIds) {
      const item = commonRows.get(id);
      if (item) commonList.children.push(this.toListItem(item));
    }
    this.setPaginationData(true);
    list.children = this.pagination.data;
    return [stickyList, commonList, list].filter(group => group.children.length);
  }
  setPaginationData(isInit = false) {
    if (this.paged) {
      this.pagination.data = this.generalList.map(item => this.toListItem(item));
      this.pagination.count = this.pagination.data.length;
      return;
    }
    const showData = this.generalList;
    this.pagination.count = showData.length;
    if (isInit) {
      this.pagination.current = 1;
      this.pagination.data = showData.slice(0, this.pagination.limit).map(item => this.toListItem(item));
    } else if (this.pagination.current * this.pagination.limit < this.pagination.count) {
      this.pagination.current += 1;
      const temp = showData
        .slice((this.pagination.current - 1) * this.pagination.limit, this.pagination.current * this.pagination.limit)
        .map(item => this.toListItem(item));
      this.pagination.data.push(...temp);
    }
  }
  getRandomColor() {
    const color = BIZ_COLOR_LIST[Math.floor(Math.random() * BIZ_COLOR_LIST.length)];
    this.$store.commit('app/SET_BIZ_BGCOLOR', color);
    return color;
  }
  /**
   * 更新常用业务id以及缓存的ids, 更新最常用的在数据前面
   */
  cacheSelectedBiz() {
    const id = this.value;
    if (!id || id !== this.requestedBizId) return;
    if (this.requestedPageRow?.id === id) this.selectedPageRow = this.requestedPageRow;
    this.requestedPageRow = null;
    this.requestedBizId = null;
    const leng = this.commonListIds.length;
    const isExist = this.commonListIds.includes(id);
    let newIds = [...this.commonListIds];
    if (isExist) {
      newIds = newIds.filter(item => item !== id);
      newIds.unshift(id);
    } else {
      newIds.unshift(id);
      if (leng >= BIZ_SELECTOR_COMMON_MAX) {
        newIds.length = BIZ_SELECTOR_COMMON_MAX;
      }
    }
    this.commonListIds = newIds;
    this.storage.set(BIZ_SELECTOR_COMMON_IDS, this.commonListIds);
  }

  /** 设置下拉列表的宽度 */
  handleSetListWidth() {
    const version = ++this.popoverVersion;
    this.showBizList = true;
    if (this.paged) void this.loadDirectory(false, true).then(() => this.continueDirectoryIfNeeded());
    else this.updateDirectoryRows(true);
    const react = this.$el.getBoundingClientRect();
    this.listWidth = react.width <= this.minWidth ? this.minWidth : react.width;
    setTimeout(() => {
      if (this.showBizList && this.popoverVersion === version) this.menuSearchInput?.focus();
    }, 100);
    /** 防止渲染在父级元素tippy宽度计算错误问题 */
    this.popoverRef.instance.popper.querySelector('.tippy-tooltip').style.width = `${this.listWidth}px`;
    this.zIndex &&
      this.popoverRef.instance.set({
        zIndex: this.zIndex,
      });
    this.typeListWrapNextPreShowChange();
  }
  /** 点击申请权限 */
  async handleGetBizAuth() {
    const data = await authorityStore.handleGetAuthDetail('view_business_v2');
    if (!data.apply_url) return;
    try {
      if (self === top) {
        window.open(data.apply_url, '_blank');
      } else {
        (top as any).BLUEKING.api.open_app_by_other('bk_iam', data.apply_url);
      }
    } catch {
      // 防止跨域问题
      window.open(data.apply_url, '_blank');
    }
  }
  @Emit('openSpaceManager')
  handleOpenSpaceManager() {
    this.handleSearchBlur();
  }

  /** 搜索框失焦事件 */
  handleSearchBlur() {
    const version = this.popoverVersion;
    setTimeout(() => {
      const popover = this.popoverRef;
      const isVisible = popover?.instance?.state?.isVisible;
      if (isVisible && this.popoverVersion === version) popover?.hideHandler();
    }, 200);
  }

  /**
   * @description: 跳转demo业务
   */
  handleToDemo() {
    this.handleBizChange(this.demo.id);
  }

  handleContentMouseDown(e: MouseEvent) {
    /**
     * 解决输入框文本无法双击选中的bug
     * 原因:因为点击内容区域时，会执行取消默认行为函数，导致输入框文本无法双击选中
     * 方案：当点击输入框区域时，不执行后面取消默认行为函数
     */
    if (this.menuSearchInput.$el.contains(e.target)) {
      return;
    }
    e.preventDefault();
    e.stopPropagation();
  }
  handleSearchType(typeId: string) {
    this.searchTypeId = typeId === this.searchTypeId ? '' : typeId;
    this.searchVersion++;
    this.waitingForSearch = false;
    if (this.paged) {
      void this.loadDirectory();
      return;
    }
    void this.refreshLocalSearch(this.searchVersion);
  }

  isSameBizId(a: null | number | string, b: null | number | string) {
    if (a == null || b == null) return false;
    return String(a) === String(b);
  }

  /** 打开时优先高亮当前业务；搜索/筛选后高亮第一项 */
  resetHighlight(preferCurrent: boolean) {
    const items = this.keyboardItems;
    if (!items.length) {
      this.highlightId = null;
      return;
    }
    if (preferCurrent) {
      const current = items.find(item => this.isSameBizId(item.id, this.value));
      if (current) {
        this.highlightId = current.id;
        return;
      }
    }
    this.highlightId = items[0].id;
  }

  handleSearchKeydown(value: KeyboardEvent | string, event?: KeyboardEvent) {
    const keyEvent = (event || value) as KeyboardEvent;
    if (!keyEvent?.key) return;
    if (keyEvent.key === 'Enter') {
      keyEvent.preventDefault();
      return;
    }
    if (keyEvent.key !== 'ArrowDown' && keyEvent.key !== 'ArrowUp') return;
    keyEvent.preventDefault();
    keyEvent.stopPropagation();
    this.moveHighlight(keyEvent.key === 'ArrowDown' ? 1 : -1);
  }

  handleSearchEnter(_value: string, event?: KeyboardEvent) {
    event?.preventDefault?.();
    const items = this.keyboardItems;
    const target = items.find(item => this.isSameBizId(item.id, this.highlightId));
    if (target) {
      this.handleBizChange(target.id as number);
    }
  }

  /** 方向键在可见项间移动；触底且还有分页时先加载再继续 */
  async moveHighlight(step: number) {
    const items = this.keyboardItems;
    if (!items.length) return;
    const index = items.findIndex(item => this.isSameBizId(item.id, this.highlightId));
    if (index < 0) {
      this.highlightId = items[step > 0 ? 0 : items.length - 1].id;
      return;
    }
    let next = index + step;
    if (next < 0) {
      next = 0;
    } else if (next >= items.length) {
      const generalData = this.bizListFilter.find(item => item.id === 'general');
      const beforeCount = items.length;
      if (this.paged && this.pages.hasMore) {
        if (await this.loadDirectory(true)) this.highlightId = this.keyboardItems[index + 1]?.id ?? this.highlightId;
        return;
      }
      if (generalData && this.pagination.current * this.pagination.limit < this.pagination.count) {
        this.setPaginationData(false);
        if (generalData.children) {
          generalData.children = this.pagination.data;
        }
        const loaded = this.keyboardItems;
        if (loaded.length > beforeCount) {
          next = Math.min(index + step, loaded.length - 1);
          this.highlightId = loaded[next].id;
          return;
        }
      }
      next = items.length - 1;
    }
    this.highlightId = items[next].id;
  }

  renderSkeletonRows(count: number) {
    return Array.from({ length: count }, (_, index) => (
      <div
        key={`biz-skeleton-${index}`}
        class={['list-item', 'biz-list-skeleton-item', this.theme]}
        aria-hidden='true'
      >
        <span class='list-item-left'>
          <span
            class='biz-skeleton-block name'
            style={{ width: `${BIZ_SKELETON_NAME_WIDTHS[index % BIZ_SKELETON_NAME_WIDTHS.length]}px` }}
          />
          <span class='biz-skeleton-block id' />
        </span>
        <span class='list-item-right'>
          <span class='biz-skeleton-block tag' />
        </span>
      </div>
    ));
  }

  handleScroll(event) {
    const el = event.target;
    const { scrollHeight, scrollTop, clientHeight } = el;
    if (Math.ceil(scrollTop) + clientHeight >= scrollHeight) {
      if (this.paged) {
        void this.loadDirectory(true);
        return;
      }
      this.setPaginationData(false);
      const generalData = this.bizListFilter.find(item => item.id === 'general');
      if (generalData?.children) {
        generalData.children = this.pagination.data;
      }
    }
  }

  /* 是否展示type栏左右切换按钮 */
  typeListWrapNextPreShowChange() {
    this.$nextTick(() => {
      const hasScroll = this.typeListRef.scrollWidth > this.typeListRef.clientWidth;
      this.typeWrapInfo.showBtn = hasScroll;
      this.typeWrapInfo.preDisable = true;
    });
  }

  /**
   * @description 左右切换type栏
   * @param type
   */
  handleTypeWrapScrollChange(type: 'next' | 'pre') {
    const smoothScrollTo = (element: HTMLDivElement, targetPosition: number, duration: number, callback) => {
      const startPosition = element.scrollLeft;
      const distance = targetPosition - startPosition;
      const startTime = new Date().getTime();
      const easeOutCubic = t => 1 - (1 - t) ** 3; // 1 - Math.pow(1 - t, 3)
      const scroll = () => {
        const elapsed = new Date().getTime() - startTime;
        const progress = easeOutCubic(Math.min(elapsed / duration, 1));
        element.scrollLeft = startPosition + distance * progress;
        if (progress < 1) requestAnimationFrame(scroll);
        callback();
      };
      scroll();
    };
    let target = 0;
    const speed = 100;
    const duration = 300;
    const { scrollWidth, scrollLeft, clientWidth } = this.typeListRef;
    const total = scrollWidth - clientWidth;
    if (type === 'next') {
      const temp = scrollLeft + speed;
      target = temp > total ? total : temp;
    } else {
      const temp = scrollLeft - speed;
      target = temp < 0 ? 0 : temp;
    }
    smoothScrollTo(this.typeListRef, target, duration, () => {
      this.typeWrapInfo.nextDisable = this.typeListRef.scrollLeft > total - 1;
      this.typeWrapInfo.preDisable = this.typeListRef.scrollLeft === 0;
    });
  }

  /* 当前业务的tag颜色 多个tag取第一个 */
  getFirstCodeBgColor() {
    const item = this.curentBizItem;
    const tags = item ? [item.space_type_id] : [];
    if (item?.space_type_id === 'bkci' && item.space_code) {
      tags.push('bcs');
    }
    this.firstCodeBgColor =
      SPACE_FIRST_CODE_COLOR_MAP[tags?.[0] || 'default']?.[this.theme]?.backgroundColor || '#63656E';
  }

  render() {
    const firstCode = (
      <span
        style={{ backgroundColor: this.firstCodeBgColor }}
        class='biz-name-first-code'
      >
        {this.bizSortNameKey}
      </span>
    );
    return (
      <div class={['biz-select-wrap', this.theme]}>
        <bk-popover
          ref='popoverRef'
          width={this.listWidth}
          ext-cls={`biz-select-list-${this.theme}`}
          tippy-options={{
            appendTo: 'parent',
            onShow: this.handleSetListWidth,
            onHide: () => {
              this.showBizList = false;
              this.searchVersion++;
              this.keyword = '';
              this.waitingForSearch = false;
              this.menu.close();
              this.bizListFilter = [];
              this.highlightId = null;
              return true;
            },
          }}
          animation='slide-toggle'
          arrow={false}
          distance={16}
          offset={-1}
          placement='bottom-start'
          theme={`${this.theme} common-popover list-${this.theme}`}
          trigger='click'
        >
          <div class={['biz-select-target', { 'is-shrink': this.isShrink }]}>
            {this.isShrink ? (
              firstCode
            ) : (
              <div class='biz-select-target-main'>
                {firstCode}
                <span
                  class='biz-name-text'
                  v-bk-overflow-tips
                >
                  {this.bizName}
                  {this.currentBizId ? (
                    <span class='biz-name-text-id'>({this.currentBizId})</span>
                  ) : (
                    <span class='biz-name-text-id'>{this.$t('无业务')}</span>
                  )}
                </span>
                <i
                  style={{ transform: `rotate(${!this.showBizList ? '0deg' : '-180deg'})` }}
                  class='icon-monitor icon-mc-triangle-down'
                />
              </div>
            )}
          </div>
          <div
            style={{ width: `${this.listWidth}px`, minWidth: `${this.minWidth}px` }}
            class={['biz-list-wrap', this.theme]}
            slot='content'
            onMousedown={this.handleContentMouseDown}
          >
            <div class='biz-list-mian'>
              <div class='biz-search-wrap'>
                <bk-input
                  ref='menuSearchInput'
                  class='biz-search'
                  behavior='simplicity'
                  clearable={false}
                  left-icon='bk-icon icon-search'
                  placeholder={this.$t('请输入 关键字')}
                  value={this.keyword}
                  on-blur={this.handleSearchBlur}
                  on-change={this.handleBizSearch}
                  on-clear={() => this.handleBizSearch('')}
                  on-enter={this.handleSearchEnter}
                  on-keydown={this.handleSearchKeydown}
                />
              </div>
              {this.spaceTypeIdList.length > 1 && (
                <div class={['space-type-list-wrap', { 'show-btn': this.typeWrapInfo.showBtn }, this.theme]}>
                  <ul
                    ref='typeList'
                    class={'space-type-list'}
                  >
                    {this.spaceTypeIdList.map(item => (
                      <li
                        key={item.id}
                        style={{
                          ...item.styles,
                          borderColor: item.id === this.searchTypeId ? item.styles.color : 'transparent',
                        }}
                        class='space-type-item'
                        onClick={() => this.handleSearchType(item.id)}
                      >
                        {item.name}
                      </li>
                    ))}
                  </ul>
                  <div
                    class={['pre-btn', { disable: this.typeWrapInfo.preDisable }]}
                    onClick={() => !this.typeWrapInfo.preDisable && this.handleTypeWrapScrollChange('pre')}
                  >
                    <span class='icon-monitor icon-arrow-left' />
                  </div>
                  <div
                    class={['next-btn', { disable: this.typeWrapInfo.nextDisable }]}
                    onClick={() => !this.typeWrapInfo.nextDisable && this.handleTypeWrapScrollChange('next')}
                  >
                    <span class='icon-monitor icon-arrow-right' />
                  </div>
                </div>
              )}
              <ul
                ref='bizList'
                class='biz-list'
                onScroll={this.handleScroll}
              >
                {this.listLoading && !this.bizListFilter.length ? (
                  <div
                    class='biz-list-skeleton'
                    aria-busy='true'
                    aria-label={this.$t('加载中...')}
                    role='status'
                  >
                    {this.renderSkeletonRows(BIZ_INITIAL_SKELETON_COUNT)}
                  </div>
                ) : (
                  <List
                    canSetDefaultSpace={this.canSetDefaultSpace}
                    checked={this.value}
                    highlightId={this.highlightId}
                    list={this.bizListFilter}
                    loading={this.listLoading}
                    theme={this.theme}
                    onHide={() => this.popoverRef.instance.hide()}
                    onSelected={this.handleBizChange}
                  />
                )}
                {this.paged && this.pages.isLoading && !!this.bizListFilter.length && (
                  <div
                    class='biz-list-skeleton is-append'
                    aria-busy='true'
                    aria-label={this.$t('加载中...')}
                    role='status'
                  >
                    {this.renderSkeletonRows(BIZ_APPEND_SKELETON_COUNT)}
                  </div>
                )}
                {this.paged && (this.pages.failed || this.pages.partial) && (
                  <li>
                    <button
                      type='button'
                      onClick={() => this.loadDirectory(this.pages.failed && this.menu.ready && this.pages.hasMore)}
                    >
                      {this.$t('部分空间未能确认，请重试')}
                    </button>
                  </li>
                )}
                {this.paged && (this.pages.failed || this.pages.partial) && this.pages.hasMore && !this.listLoading && (
                  <li>
                    <button
                      type='button'
                      onClick={() => this.loadDirectory(true)}
                    >
                      {this.$t('加载更多')}
                    </button>
                  </li>
                )}
              </ul>
            </div>
            {(process.env.APP !== 'external' || !!this.demo) && (
              <div class='biz-btn-groups'>
                {process.env.APP !== 'external' && (
                  <span
                    class='biz-btn'
                    onClick={this.handleOpenSpaceManager}
                  >
                    <i class='biz-btn-icon icon-monitor icon-mc-two-column' />
                    <span class='biz-btn-text'>{this.$t('空间管理')}</span>
                  </span>
                )}
                {/* <span class="biz-btn" onClick={this.handleGetBizAuth}>
                <i class="biz-btn-icon icon-monitor icon-jia"></i>
                <span class="biz-btn-text">{this.$t('申请业务权限')}</span>
              </span> */}
                {!!this.demo && (
                  <span
                    class='biz-btn'
                    onClick={this.handleToDemo}
                  >
                    <i class='biz-btn-icon icon-monitor icon-mc-demo' />
                    <span class='biz-btn-text'>{this.$t('DEMO')}</span>
                  </span>
                )}
              </div>
            )}
          </div>
        </bk-popover>
      </div>
    );
  }
}
