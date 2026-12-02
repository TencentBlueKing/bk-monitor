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
  searchLocalSpaceRows,
  SpaceDirectoryMenu,
  supportsSpaceDirectoryPages,
} from 'monitor-common/utils/space-directory';
import { Debounce } from 'monitor-common/utils/utils';

import { SPACE_TYPE_MAP } from '../../../../common/constant';
import List, { type IListItem, ETagsType } from '../../../../components/biz-select/list';
import { Storage } from '../../../../utils';

import type { ISpaceItem } from '../../../../types';

import './home-biz-list.scss';

/** 业务组件常用的业务缓存key */
const BIZ_SELECTOR_COMMON_IDS = 'BIZ_SELECTOR_COMMON_IDS';

export type ThemeType = 'dark' | 'light';
interface IEvents {
  onChange: number;
  onOpenSpaceManager: () => void;
}
interface IProps {
  bizList: ISpaceItem[];
  excludeIds?: number[];
  isShowCommon?: boolean;
  minWidth?: number;
  remote?: boolean;
  stickyList?: string[];
  theme?: ThemeType;
  zIndex?: number;
}

/**
 * 业务选择器组件
 */
@Component
export default class HomeBizSelect extends tsc<IProps, IEvents> {
  @Prop({ default: false, type: Boolean }) remote: boolean;
  @Prop({ default: () => [], type: Array }) excludeIds: number[];
  @Prop({ default: () => [], type: Array }) bizList: ISpaceItem[];
  @Prop({ default: true, type: Boolean }) isShowCommon: boolean;
  @Prop({ default: null, type: Number }) zIndex: number;
  @Prop({ default: 200, type: Number }) minWidth: number;
  @Prop({ default: () => [], type: Array }) stickyList: string[];
  @Prop({
    default: 'light',
    type: String,
    validator: (val: string) => ['dark', 'light'].includes(val),
  })
  theme: ThemeType;
  @Ref() menuSearchInput: any;
  @Ref() homePopoverRef: any;
  @Ref('typeList') typeListRef: HTMLDivElement;

  menu = new SpaceDirectoryMenu();
  get pages() {
    return this.menu.pages;
  }
  searchVersion = 0;
  popoverVersion = 0;
  waitingForSearch = false;
  get paged() {
    return this.remote && supportsSpaceDirectoryPages();
  }
  get directoryContext() {
    const getters = this.$store?.getters;
    return JSON.stringify([
      this.$route?.path,
      getters?.bizId,
      getters?.userName,
      getters?.isSuperUser,
      this.directoryReferences,
    ]);
  }
  get directoryOptions() {
    return { query: this.keyword.trim().toLowerCase(), type: this.searchTypeId };
  }
  get directoryReferences() {
    return { bkBizIds: this.isShowCommon ? this.commonListIds : [], spaceUids: this.stickyList };
  }
  activateDirectory() {
    if (this.menu.activate(this.directoryContext, this.directoryOptions, !this.directoryOptions.query)) {
      this.bizListFilter = this.getBizListFilter();
    }
  }
  @Watch('directoryContext')
  refreshDirectoryContext() {
    if (!this.paged) return;
    if (this.showBizList) {
      this.searchVersion++;
      void this.loadDirectory();
    } else if (this.menu.prefetch(this.directoryContext, this.directoryReferences)) {
      this.searchTypeId = '';
      this.bizListFilter = [];
    }
  }
  async loadDirectory(append = false) {
    if (!this.showBizList || !this.paged) return false;
    this.activateDirectory();
    if (!append) this.waitingForSearch = false;
    const context = this.directoryContext;
    const changed = await this.menu.load(this.directoryOptions, this.directoryReferences, append);
    if (changed && this.showBizList && context === this.directoryContext) this.bizListFilter = this.getBizListFilter();
    return changed;
  }
  beforeDestroy() {
    this.showBizList = false;
    this.searchVersion++;
    this.menu.destroy();
  }
  showBizList = false;
  keyword = '';

  listWidth = 200;

  storage: Storage = null;
  commonListIds: number[] = [];
  searchTypeId = '';

  bizListFilter = [];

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

  typeWrapInfo = {
    showBtn: false,
    nextDisable: false,
    preDisable: false,
  };

  firstCodeBgColor = '';

  @Watch('excludeIds')
  @Watch('bizList')
  refreshOpenList() {
    if (!this.showBizList) return;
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

  handleBizSearch(keyword = '') {
    if (!this.showBizList || this.keyword === keyword) return;
    this.keyword = keyword;
    const version = ++this.searchVersion;
    if (this.paged) {
      this.activateDirectory();
      if (!keyword.trim()) {
        void this.loadDirectory();
        return;
      }
    } else {
      this.bizListFilter = [];
    }
    this.waitingForSearch = true;
    this.applyBizSearch(version);
  }

  @Debounce(300)
  applyBizSearch(version: number) {
    if (version !== this.searchVersion) return;
    this.waitingForSearch = false;
    if (this.paged) {
      if (this.showBizList) void this.loadDirectory();
      return;
    }
    void this.refreshLocalSearch(version);
  }

  async refreshLocalSearch(version: number) {
    if (this.keyword.trim()) {
      this.waitingForSearch = true;
      this.bizListFilter = [];
      const current = () => this.showBizList && version === this.searchVersion;
      const rows = await searchLocalSpaceRows(
        this.bizList,
        { query: this.keyword, type: this.searchTypeId },
        {
          current,
          excludeIds: this.excludeIds,
        }
      );
      if (!current()) return;
      this.generalList = Object.freeze(rows);
      this.setPaginationData(true);
      this.bizListFilter = rows.length ? [{ id: 'general', name: '', children: this.pagination.data }] : [];
    } else {
      this.bizListFilter = this.getBizListFilter();
    }
    this.waitingForSearch = false;
  }

  @Emit('change')
  handleBizChange(id: number) {
    this.homePopoverRef.instance.hide();
    return id;
  }

  toListItem(item: ISpaceItem): IListItem {
    const tags = [{ id: item.space_type_id, name: item.type_name, type: item.space_type_id as ETagsType }];
    if (item.space_type_id === 'bkci' && item.space_code) {
      tags.push({ id: 'bcs', name: this.$tc('容器项目'), type: ETagsType.BCS });
    }
    return { ...item, name: item.space_name.replace(/\[.*?\]/, ''), tags };
  }

  getBizListFilter() {
    const keyword = this.keyword.trim().toLowerCase();
    const general: ISpaceItem[] = [];
    const sticky: IListItem[] = [];
    const common = new Map<number, IListItem>();
    for (const item of this.paged ? this.pages.items : this.bizList) {
      if (this.excludeIds.includes(item.bk_biz_id)) continue;
      if (this.searchTypeId === 'bcs' && !(item.space_type_id === 'bkci' && item.space_code)) continue;
      if (this.searchTypeId && this.searchTypeId !== 'bcs' && this.searchTypeId !== item.space_type_id) continue;
      if (keyword) {
        general.push(item);
      } else if (this.stickyList.includes(item.space_uid)) {
        sticky.push(this.toListItem(item));
      } else if (this.isShowCommon && this.commonListIds.includes(item.id)) {
        common.set(item.id, this.toListItem(item));
      } else {
        general.push(item);
      }
    }
    this.generalList = general;
    this.setPaginationData(true);
    const groups: IListItem[] = [];
    if (sticky.length) groups.push({ id: null, name: this.$tc('置顶'), children: sticky });
    if (common.size) {
      const children = this.commonListIds.map(id => common.get(id)).filter((row): row is IListItem => !!row);
      groups.push({ id: null, name: this.$tc('常用的'), children });
    }
    if (this.pagination.data.length) groups.push({ id: 'general', name: '', children: this.pagination.data });
    return groups;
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
    } else {
      if (this.pagination.current * this.pagination.limit < this.pagination.count) {
        this.pagination.current += 1;
        const temp = showData.slice(
          (this.pagination.current - 1) * this.pagination.limit,
          this.pagination.current * this.pagination.limit
        );
        this.pagination.data.push(...temp.map(item => this.toListItem(item)));
      }
    }
  }

  handleSetListWidth() {
    const version = ++this.popoverVersion;
    const react = this.$el.getBoundingClientRect();
    this.listWidth = react.width <= this.minWidth ? this.minWidth : react.width;
    this.showBizList = true;
    if (this.paged) void this.loadDirectory();
    this.bizListFilter = this.getBizListFilter();
    setTimeout(() => {
      if (this.showBizList && version === this.popoverVersion) this.menuSearchInput?.focus();
    }, 100);
    this.homePopoverRef.instance.popper.querySelector('.tippy-tooltip').style.width = `${this.listWidth}px`;
    this.zIndex &&
      this.homePopoverRef.instance.set({
        zIndex: this.zIndex,
      });
    this.typeListWrapNextPreShowChange();
  }

  handleSearchBlur() {
    const version = this.popoverVersion;
    setTimeout(() => {
      const popover = this.homePopoverRef;
      const isVisible = popover?.instance?.state?.isVisible;
      if (this.showBizList && version === this.popoverVersion && isVisible) popover.hideHandler();
    }, 200);
  }

  handleContentMouseDown(e: MouseEvent) {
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

  typeListWrapNextPreShowChange() {
    this.$nextTick(() => {
      const hasScroll = this.typeListRef?.scrollWidth > this.typeListRef?.clientWidth;
      this.typeWrapInfo.showBtn = hasScroll;
      this.typeWrapInfo.preDisable = true;
    });
  }

  handleTypeWrapScrollChange(type: 'next' | 'pre') {
    const smoothScrollTo = (element: HTMLDivElement, targetPosition: number, duration: number, callback) => {
      const startPosition = element.scrollLeft;
      const distance = targetPosition - startPosition;
      const startTime = new Date().getTime();
      const easeOutCubic = t => 1 - (1 - t) ** 3;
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

  render() {
    return (
      <div class={['new-biz-select-wrap', this.theme]}>
        <bk-popover
          ref='homePopoverRef'
          width={this.listWidth}
          ext-cls={`biz-select-list-${this.theme}`}
          tippy-options={{
            appendTo: 'parent',
            onShow: this.handleSetListWidth,
            onHide: () => {
              this.showBizList = false;
              this.waitingForSearch = false;
              this.menu.close();
              this.keyword = '';
              this.searchVersion++;
              return true;
            },
          }}
          animation='slide-toggle'
          arrow={false}
          offset={'158, -6'}
          theme={`${this.theme} common-popover list-${this.theme}`}
          trigger='click'
        >
          <span class='add-task'>
            <i class='bk-icon icon-plus-circle' />
            {this.$t('添加业务')}
          </span>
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
                  placeholder={this.$t('输入关键字')}
                  value={this.keyword}
                  on-blur={this.handleSearchBlur}
                  on-change={this.handleBizSearch}
                  on-clear={() => this.handleBizSearch('')}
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
                        class={[
                          'space-type-item',
                          item.id,
                          { 'hover-active': item.id !== this.searchTypeId },
                          { selected: item.id === this.searchTypeId },
                          item.id,
                        ]}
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
                class='biz-list'
                onScroll={this.handleScroll}
              >
                <List
                  canSetDefaultSpace={false}
                  list={this.bizListFilter}
                  loading={this.waitingForSearch || (this.paged && this.pages.isLoading)}
                  theme={this.theme}
                  onSelected={this.handleBizChange}
                />
                {this.paged && this.pages.hasMore && (
                  <li>
                    <button
                      disabled={this.pages.isLoading}
                      type='button'
                      onClick={() => this.loadDirectory(true)}
                    >
                      {this.$t('加载更多')}
                    </button>
                  </li>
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
              </ul>
            </div>
          </div>
        </bk-popover>
      </div>
    );
  }
}
