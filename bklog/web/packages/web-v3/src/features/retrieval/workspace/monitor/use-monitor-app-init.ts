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
import type { IndexSetOption } from '@/app/state/retrieval-state.type';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';

import { computed, nextTick, onUnmounted, ref, watch } from 'vue';

import * as authorityMap from '@/shared/lib/authority-map';
import useRetrieveEvent from '@/shared/composables/use-retrieve-event';

import { RetrieveUrlResolver } from '@/app/state/url-resolver';
import { useRoute, useRouter } from "vue-router";
import { getLocationQueryParams } from '@/shared/utils/index';

import useResizeObserve from '../../../../shared/composables/use-resize-observe';
import { getDefaultRetrieveParams, updateURLArgs } from '../../../../app/state/default-values';
import { BK_LOG_STORAGE, SEARCH_MODE_DIC } from '../../../../app/state/store.type.ts';
import RetrieveHelper, { RetrieveEvent } from '../../retrieve-helper';

export default (indexSetApi: () => Promise<any>) => {
  const store = useApplicationStore();
  const router = useRouter();
  const route = useRoute();
  const searchBarHeight = ref(0);
  const leftFieldSettingWidth = ref(0);
  const leftFieldSettingShown = ref(true);
  const isPreApiLoaded = ref(false);
  const initializationFailed = ref(false);
  let initSearchVersion = 0;

  const trendGraphHeight = ref(0);

  RetrieveHelper.setScrollSelector('.v3-bklog-content');

  const { addEvent } = useRetrieveEvent();
  addEvent(RetrieveEvent.LEFT_FIELD_SETTING_SHOWN_CHANGE, (isShown: boolean) => {
    leftFieldSettingShown.value = isShown;
  });
  addEvent(RetrieveEvent.SEARCHBAR_HEIGHT_CHANGE, (height: number) => {
    searchBarHeight.value = height;
  });
  addEvent(RetrieveEvent.LEFT_FIELD_SETTING_WIDTH_CHANGE, (width: number) => {
    leftFieldSettingWidth.value = width;
  });
  addEvent(RetrieveEvent.TREND_GRAPH_HEIGHT_CHANGE, (height: number) => {
    trendGraphHeight.value = height;
  });

  const indexSetIdList = computed(() => store.indexItem.ids.filter(id => id?.length ?? false));
  const fromMonitor = computed(() => route.query.from === 'monitor');

  const stickyStyle = computed(() => {
    return {
      '--top-searchbar-height': `${searchBarHeight.value}px`,
      '--left-field-setting-width': `${leftFieldSettingShown.value ? leftFieldSettingWidth.value : 0}px`,
      '--left-collection-width': '0px',
      '--trend-graph-height': `${trendGraphHeight.value}px`,
      '--header-height': fromMonitor.value ? '0px' : '52px',
    };
  });

  /**
   * 解析地址栏参数
   * 在其他模块跳转过来时，这里需要解析路由参数
   * 更新相关参数到store
   */
  const reoverRouteParams = () => {
    updateURLArgs(route);
    const routeParams = getDefaultRetrieveParams({
      spaceUid: store.storage[BK_LOG_STORAGE.BK_SPACE_UID],
      bkBizId: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
      search_mode: SEARCH_MODE_DIC[store.storage[BK_LOG_STORAGE.SEARCH_TYPE]] ?? 'ui',
    });
    let activeTab = 'single';
    Object.assign(routeParams, { ids: [] });

    if (/^-?\d+$/.test(routeParams.index_id)) {
      Object.assign(routeParams, { ids: [`${routeParams.index_id}`], isUnionIndex: false, selectIsUnionSearch: false });
      activeTab = 'single';
    }

    if (routeParams.unionList?.length) {
      Object.assign(routeParams, { ids: [...routeParams.unionList], isUnionIndex: true, selectIsUnionSearch: true });
      activeTab = 'union';
    }

    store.updateIndexItem(routeParams);
    store.updateStorage({ [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: activeTab });
  };

  const getApmIndexSetList = () => {
    useRetrieveStore().updateIndexSetLoading(true);
    useRetrieveStore().updateIndexSetList([]);
    return indexSetApi()
      .then((res: string|any[]) => {
        let indexSetList: Record<string, any>[] = [];
        if (res.length) {
          // 有索引集
          // 根据权限排序
          const s1: Record<string, any>[] = [];
          const s2: Record<string, any>[] = [];
          for (const item of res) {
            if (item.permission?.[authorityMap.SEARCH_LOG_AUTH]) {
              s1.push(item);
            } else {
              s2.push(item);
            }
          }
          indexSetList = s1.concat(s2);
          // 索引集数据加工
          for (const item of indexSetList) {
            item.index_set_id = `${item.index_set_id}`;
            item.indexName = item.index_set_name;
            item.lightenName = ` (${item.indices.map((newItem: { result_table_id: any; }) => newItem.result_table_id).join(';')})`;
            item.unique_id = `#_${item.index_set_id}`;
          }
          useRetrieveStore().updateIndexSetList(indexSetList as IndexSetOption[]);
          return indexSetList;
        }
      })
      .finally(() => {
        useRetrieveStore().updateIndexSetLoading(false);
      });
  };

  /**
   * 拉取索引集列表
   */
  const getIndexSetList = () => {
    if (!indexSetApi) {
      initializationFailed.value = true;
      return;
    }
    initializationFailed.value = false;
    return Promise.resolve().then(getApmIndexSetList).then(resp => {
      if (!resp?.length) {
        isPreApiLoaded.value = true;
        return;
      }

      // 如果当前地址参数没有indexSetId，先读取本地 MONITOR_LOG_RECENT_INDEX_SET_ID，有的话设置
      // 本地如果没有 MONITOR_LOG_RECENT_INDEX_SET_IDS，则默认取第一个有数据的索引集
      // 同时，更新索引信息到store中
      if (!indexSetIdList.value.length) {
        const query = getLocationQueryParams();
        const bizAppKey = `${query.bizId} ${query['filter-app_name']}`;
        const memoryStr = localStorage.getItem('MONITOR_LOG_RECENT_INDEX_SET_ID');
        let defaultId = '';
        if (memoryStr) {
          const parseValue = JSON.parse(memoryStr);
          // 兼容旧的代码，后期可以去除
          if (!Array.isArray(parseValue)) {
            const memoryObj = parseValue;
            const memoryIds = memoryObj[bizAppKey];
            if (memoryIds) {
              const memoryId = memoryIds[0];
              const defaultValidItem = resp.find(
(                item) => item.index_set_id === memoryId && item.tags.every((tag: { tag_id: number; }) => tag.tag_id !== 4),
              );
              if (defaultValidItem) {
                defaultId = memoryId;
              }
            }
          }
        }
        if (!defaultId) {
          const dataValidItem = resp.find((item) => item.tags.every((tag: { tag_id: number; }) => tag.tag_id !== 4));
          if (dataValidItem) {
            defaultId = `${dataValidItem.index_set_id}`;
          } else {
            // 也可能存在只有无数据的采集项，这种情况取第一个即可
            defaultId = `${resp[0].index_set_id}`;
          }
        }
        store.updateIndexItem({ ids: [defaultId], items: [resp[0]] });
        store.updateState({ indexId: defaultId });
        router.replace({
          query: { ...route.query, indexId: defaultId, unionList: undefined },
        });
      }
      // 如果解析出来的索引集信息不为空
      // 需要检查索引集列表中是否包含解析出来的索引集信息
      // 避免索引信息不存在导致的频繁错误请求和异常提示
      const emptyIndexSetList: string[] = [];
      const indexSetItems: Record<string, any>[] = [];
      const indexSetIds: string[] = [];

      if (indexSetIdList.value.length) {
        for (const id of indexSetIdList.value) {
          const item = resp.find((indexItem) => `${indexItem.index_set_id}` === `${id}`);
          if (!item) {
            emptyIndexSetList.push(id);
          }

          if (item) {
            indexSetItems.push(item);
            indexSetIds.push(id);
          }
        }

        if (emptyIndexSetList.length) {
          const dataValidItem = resp.find((item) => item.tags.every((tag: { tag_id: number; }) => tag.tag_id !== 4));
          if (dataValidItem) {
            const defaultId = `${dataValidItem.index_set_id}`;
            store.updateIndexItem({ ids: [defaultId], items: [resp[0]] });
            store.updateState({ indexId: defaultId });
            router.replace({
              query: { ...route.query, indexId: defaultId, unionList: undefined },
            });
          } else {
            store.updateIndexItem({ ids: [], items: [] });
            store.updateState({ indexId: '' });
            store.updateIndexSetQueryResult({
              is_error: true,
              exception_msg: `index-set-not-found:(${emptyIndexSetList.join(',')})`,
            });
          }
        }
        if (indexSetItems.length) {
          store.updateIndexItem({ ids: [...indexSetIds], items: [...indexSetItems] });
        }
      }

      const { addition, keyword, items } = store.indexItem;
      // 初始化时，判断当前单选索引集是否有默认条件
      if (items.length === 1 && !addition.length && !keyword) {
        let searchMode = 'ui';
        let defaultKeyword = '';
        let defaultAddition: any[] = [];
        if (items[0]?.query_string) {
          defaultKeyword = items[0].query_string;
          searchMode = 'sql';
        } else if (items[0]?.addition) {
          defaultAddition = [...items[0].addition];
          searchMode = 'ui';
        }
        store.updateStorage({ [BK_LOG_STORAGE.SEARCH_TYPE]: ['ui', 'sql'].indexOf(searchMode ?? 'ui') });
        store.updateIndexItem({
          addition: defaultAddition,
          keyword: defaultKeyword,
          search_mode: searchMode,
        });
        router.replace({
          query: {
            ...route.query,
            addition: JSON.stringify(defaultAddition),
            keyword: defaultKeyword,
            search_mode: searchMode,
          },
        });
      }

      const version = ++initSearchVersion;
      RetrieveHelper.setSearchingValue(true);
      const type = route.query.indexId ? 'single' : 'union';
      RetrieveHelper.setIndexsetId(store.indexItem.ids, type);
      store.requestIndexSetFieldInfo().then(resp => {
        if (version !== initSearchVersion) return;
        if (resp?.ignored) {
          RetrieveHelper.setSearchingValue(false);
          return;
        }
        store.requestIndexSetQuery().then(() => {
          if (version === initSearchVersion) RetrieveHelper.setSearchingValue(false);
        });
        RetrieveHelper.fire(RetrieveEvent.TREND_GRAPH_SEARCH);
      });
      isPreApiLoaded.value = true;
    }).catch(error => {
      initializationFailed.value = !isPreApiLoaded.value;
      console.warn(error);
    });
  };

  // 解析默认URL为前端参数
  // 这里逻辑不要动，不做解析会导致后续前端查询相关参数的混乱
  const setDefaultRouteUrl = () => {
    const routeParams = store.retrieveParams;
    const resolver = new RetrieveUrlResolver({
      ...routeParams,
      datePickerValue: store.indexItem.datePickerValue,
    });
    router.replace({ query: { ...route.query, ...resolver.resolveParamsToUrl() } });
  };

  reoverRouteParams();
  const beforeMounted = () => {
    getIndexSetList();
  };

  beforeMounted();

  // 顶部二级导航高度，这个高度是固定的
  const subBarHeight = ref(64);

  // 计算滚动时二级导航和检索栏高度差
  // 这个高度差用来判定是够需要字段设置栏进行吸顶
  const paddingTop = ref(0);

  // 滚动容器高度
  const scrollContainerHeight = ref(0);

  // 滚动时，检索结果距离顶部高度
  const searchResultTop = ref(0);

  addEvent(RetrieveEvent.GLOBAL_SCROLL, event => {
    const scrollTop = (event.target as HTMLElement).scrollTop;
    paddingTop.value = scrollTop > subBarHeight.value ? subBarHeight.value : scrollTop;

    const diff = subBarHeight.value + trendGraphHeight.value;
    searchResultTop.value = scrollTop > diff ? diff : scrollTop;
  });

  useResizeObserve(
    RetrieveHelper.getScrollSelector(),
    entry => {
      scrollContainerHeight.value = (entry.target as HTMLElement).offsetHeight;
    },
    0,
  );

  /**
   * 计算检索内容的滚动位置，监听是否滚动到顶部
   */
  const isSearchContextStickyTop = computed(() => {
    return paddingTop.value === subBarHeight.value;
  });

  /**
   * 计算检索结果列表的滚动位置，监听是否滚动到顶部
   */
  const isSearchResultStickyTop = computed(() => {
    return searchResultTop.value === subBarHeight.value + trendGraphHeight.value;
  });

  watch(
    () => isPreApiLoaded.value,
    val => {
      if (val) {
        nextTick(() => {
          RetrieveHelper.onMounted();
        });
      }
    },
    { immediate: true },
  );

  onUnmounted(() => {
    initSearchVersion++;
    RetrieveHelper.destroy();
  });

  return {
    isSearchContextStickyTop,
    isSearchResultStickyTop,
    stickyStyle,
    isPreApiLoaded,
    initializationFailed,
    getIndexSetList,
    setDefaultRouteUrl,
  };
};
