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
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';


import { ServicesInstance } from '@/platform/services';
import type { IndexSetOption } from '@/app/state/retrieval-state.type';
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';

import { VIEW_BUSINESS } from '@/shared/lib/authority-map';
import { isMonitorIframeContext } from '@/shared/lib/embed-layout-query';
import useResizeObserve from '@/shared/composables/use-resize-observe';
import useRetrieveEvent from '@/shared/composables/use-retrieve-event';
import { onRetrieveHistory } from '@/shared/composables/use-nav-menu';

import { getDefaultRetrieveParams, updateURLArgs as updateUrlArgs } from '@/app/state/default-values';
import { BK_LOG_STORAGE, type RouteParams, SEARCH_MODE_DIC } from '@/app/state/store.type.ts';
import RouteUrlResolver, { RetrieveUrlResolver } from '@/app/state/url-resolver';
import RetrieveHelper, { RetrieveEvent } from '@/features/retrieval/retrieve-helper';
import { retrieveRowCacheService, storageHealthService } from '@/platform/persistence/index';
import { LocationQueryValue, useRoute, useRouter } from "vue-router";

import {
  getSceneFieldKeys,
  getDefaultOp,
  getSceneConfig,
  getAllSceneFieldOpKeys,
} from './search-bar/scene-filter/scene-config';
import { cancelPendingRetrieveRequests, resetRetrieveData } from './search-bar/scene-filter/scene-retrieve-utils';
import { isFeatureToggleOn } from '@/shared/composables/use-feature-toggle';
import {
  DEFAULT_SCENE_ACTIVE,
  omitRouteIndexId,
  RETRIEVE_SPACE_SWITCH_KEEP_QUERY,
  shouldKeepSceneOnSpaceChange,
} from '@/shared/global/bk-space-choice/space-switch-route';
import { shouldStripIndexIdOnEmptyScene } from './scene-empty-view';


import { RetrieveType } from '../workbench/sub-bar/retrieve-type-switch';

export default () => {
  const store = useApplicationStore();
  const router = useRouter();
  const route = useRoute();
  const searchBarHeight = ref(48);
  const isPreApiLoaded = ref(false);
  const favoriteWidth = ref(RetrieveHelper.favoriteWidth);
  const isFavoriteShown = ref(RetrieveHelper.isFavoriteShown);
  const trendGraphHeight = ref(store.storage[BK_LOG_STORAGE.TREND_CHART_IS_FOLD] ? 40 : 170);
  // 场景筛选面板高度，用于判断吸顶状态
  const sceneFilterPanelHeight = ref(0);

  const leftFieldSettingWidth = computed(() => {
    const { width, show } = store.storage[BK_LOG_STORAGE.FIELD_SETTING];
    return show ? width : 0;
  });

  /**
   * 解析地址栏参数
   * 在其他模块跳转过来时，这里需要解析路由参数
   * 更新相关参数到store
   */
  const restoreRouteParams = () => {
    const routeParams = getDefaultRetrieveParams({
      spaceUid: store.storage[BK_LOG_STORAGE.BK_SPACE_UID],
      bkBizId: store.storage[BK_LOG_STORAGE.BK_BIZ_ID],
      search_mode: SEARCH_MODE_DIC[store.storage[BK_LOG_STORAGE.SEARCH_TYPE]] ?? 'ui',
    });
    // 场景筛选值由 requestSceneConfigs 独立从 URL 解析处理，此处不覆盖
    delete routeParams.scene_filter_values;

    let activeTab = 'single';
    Object.assign(routeParams, { ids: [] });

    if (/^-?\d+$/.test(routeParams.index_id)) {
      Object.assign(routeParams, {
        ids: [`${routeParams.index_id}`],
        isUnionIndex: false,
        selectIsUnionSearch: false,
      });
      activeTab = 'single';
    }

    if (routeParams.unionList?.length) {
      Object.assign(routeParams, {
        ids: [...routeParams.unionList],
        isUnionIndex: true,
        selectIsUnionSearch: true,
      });
      activeTab = 'union';
    }

    store.updateIndexItem(routeParams);
    store.updateSpace(routeParams.spaceUid);
    if (routeParams.index_id !== undefined) {
      store.updateState({ indexId: routeParams.index_id });
    }
    store.updateStorage({
      [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: activeTab,
    });
  };

  RetrieveHelper.setScrollSelector('.v3-bklog-content');

  const handleSearchBarHeightChange = (height: number) => {
    searchBarHeight.value = height;
  };

  const handleFavoriteWidthChange = (width: number) => {
    favoriteWidth.value = width;
  };

  const hanldeFavoriteShown = (isShown: boolean) => {
    isFavoriteShown.value = isShown;
  };

  const handleGraphHeightChange = (height: number) => {
    trendGraphHeight.value = height;
  };

  const handleSceneFilterPanelHeightChange = (height: number) => {
    sceneFilterPanelHeight.value = height;
  };

  const { addEvent } = useRetrieveEvent();
  addEvent(RetrieveEvent.SEARCHBAR_HEIGHT_CHANGE, handleSearchBarHeightChange);
  addEvent(RetrieveEvent.FAVORITE_WIDTH_CHANGE, handleFavoriteWidthChange);
  addEvent(RetrieveEvent.FAVORITE_SHOWN_CHANGE, hanldeFavoriteShown);
  addEvent(RetrieveEvent.TREND_GRAPH_HEIGHT_CHANGE, handleGraphHeightChange);
  addEvent(RetrieveEvent.SCENE_FILTER_PANEL_HEIGHT_CHANGE, handleSceneFilterPanelHeightChange);

  const spaceUid = computed(() => store.spaceUid);
  const bkBizId = computed(() => store.bkBizId);

  const indexSetIdList = computed(() => store.indexItem.ids.filter(id => id?.length ?? false));
  const isMonitorIframe = computed(() => isMonitorIframeContext(route.query));

  /**
   * 扁平化索引集列表
   */
  const flatIndexSetList = computed(() => useRetrieveStore().$state.flatIndexSetList);

  const stickyStyle = computed(() => {
    return {
      '--top-searchbar-height': `${searchBarHeight.value}px`,
      '--left-field-setting-width': `${leftFieldSettingWidth.value}px`,
      '--left-collection-width': `${isFavoriteShown.value ? favoriteWidth.value : 0}px`,
      '--trend-graph-height': `${trendGraphHeight.value}px`,
      '--header-height': isMonitorIframe.value ? '0px' : '52px',
      '--scene-toolbar-height': (() => {
        if (!isSceneMode.value || !isSearchContextStickyTop.value) {
          return '0px';
        }
        const tagHeight = hasSceneFilterTags.value ? 34 : 0;
        return `${tagHeight + 8}px`;
      })(),
    };
  });

  /**
   * 用于处理收藏夹宽度变化
   * 当收藏夹展开时，需要将内容宽度设置为减去收藏夹宽度
   */
  const contentStyle = computed(() => {
    if (isFavoriteShown.value) {
      return { width: `calc(100% - ${favoriteWidth.value}px)` };
    }

    return { width: '100%' };
  });

  let indexLoad = 0;
  const resolveAdditionKeyword = (load: number): Promise<void> => {
    const { search_mode: searchMode, addition, keyword } = route.query;

    if (!searchMode && addition?.length > 4 && keyword?.length > 0) {
      store.updateStorage({ [BK_LOG_STORAGE.SEARCH_TYPE]: 1 });

      const resolver = new RouteUrlResolver({
        route,
        resolveFieldList: ['addition'],
      });
      const target = resolver.convertQueryToStore<RouteParams>();

      if (target.addition?.length) {
        return ServicesInstance.retrieve.generateQueryString({
            data: { addition: target.addition },
          })
          .then(res => {
            if (load === indexLoad && res.result) {
              const newKeyword = `${keyword} AND ${res.data?.querystring}`;
              store.updateIndexItemParams({ keyword: newKeyword });
            }
          })
          .catch(err => {
            console.error(err);
          });
      }
    }

    return Promise.resolve();
  };

  const setSearchMode = () => {
    const { search_mode: searchMode, addition, keyword } = route.query;

    if (!searchMode) {
      if (addition?.length > 4 && keyword?.length > 0) {
        const mergedKeyword = store.indexItem.keyword;
        router.push({
          query: {
            ...route.query,
            search_mode: 'sql',
            keyword: mergedKeyword,
            addition: '[]',
          },
        });
        return;
      }

      if (keyword?.length > 0) {
        router.push({ query: { ...route.query, search_mode: 'sql' } });
        return;
      }

      router.push({
        query: {
          ...route.query,
          search_mode: store.storage[BK_LOG_STORAGE.SEARCH_TYPE] === 1 ? 'sql' : 'ui',
        },
      });
    }
  };

  /**
   * 拉取索引集列表
   * @param beforeResolveFn 在结果返回解析之后，尚未进行路由解析之前的处理函数
   */
  const getIndexSetList = (beforeResolveFn?: () => void, options: { isSpaceChanging?: boolean } = {}) => {
    const load = ++indexLoad;
    store.updateIndexSetQueryResult({
      row_keys: [],
      row_query_key: '',
      cached_count: 0,
      exception_msg: '',
      is_error: false,
    });

    const filterFn = (id: string, item: Record<string, unknown>) => {
      if (id.indexOf('_') > 0) {
        return `${item.unique_id ?? item.index_set_id}` === `${id}`;
      }

      return `${item.index_set_id}` === `${id}`;
    };

    const commitIdexId = (idexs: string[], others: any = {}) => {
      // 优先使用 store 中已有的 pid（从URL解析出来的）
      const existingPid = store.indexItem.pid ?? [];
      const items = (others as any)?.items ?? [];

      const [pid, ids] = idexs
        .filter(t => !!t)
        .reduce<[string[], string[]]>(
          (out, cur, index) => {
            // 如果ID格式是 pid_id，使用解析出来的 pid
            if (cur.indexOf('_') > 0) {
              const [pid, id] = cur.split('_');
              out[0].push(pid);
              out[1].push(id);
              return out;
            }

            // 如果ID格式只是 id，优先使用 URL 中解析的 pid
            // unique_id 是基于树形结构生成的，可能与 URL 中的 pid 不一致
            if (existingPid.length > index && existingPid[index] && existingPid[index] !== '#') {
              // 优先使用 URL 中解析的 pid
              out[0].push(existingPid[index]);
              out[1].push(cur);
              return out;
            }

            // 如果 URL 中没有 pid，尝试从索引集列表中查找对应的 unique_id，提取 pid
            // 优先从传入的 items 中查找，如果没有则从 flatIndexSetList 中查找
            let targetItem = items.find((item: { index_set_id: any; }) => `${item.index_set_id}` === `${cur}`);
            if (!targetItem) {
              targetItem = flatIndexSetList.value.find((item) => `${item.index_set_id}` === `${cur}`);
            }

            if (targetItem?.unique_id) {
              // 从 unique_id 中提取 pid（作为备选方案）
              const parts = targetItem.unique_id.split('_');
              const extractedPid = parts.length > 1 ? parts[0] : '#';
              out[0].push(extractedPid);
              out[1].push(cur);
              return out;
            }

            // 如果都找不到，使用 '#'
            out[0].push('#');
            out[1].push(cur);
            return out;
          },
          [[], []],
        );

      store.updateIndexItem({ ids, pid, ...(others ?? {}) });
    };

    return useRetrieveStore().getIndexSetList({
        spaceUid: spaceUid.value,
        bkBizId: bkBizId.value,
        is_group: true,
      })
      .then(() => {
        if (load !== indexLoad) return;
        // 如果扁平化索引集列表为空，则跳转到无权限页面
        // 避免出现索引集列表为空导致的频繁错误请求和异常提示
        if (flatIndexSetList.value.length === 0) {
          router.push({
            name: 'un-authorized',
            query: {
              page_from: route.name,
              type: 'indexset',
              from: route.query.from,
            },
          });
          return;
        }

        beforeResolveFn?.();
        isPreApiLoaded.value = true;

        // 在路由不带indexId的情况下 检查 unionList 和 tags 参数 是否存在联合查询索引集参数
        // tags 是 BCS索引集注入内置标签特殊检索
        if (!indexSetIdList.value.length && route.query.tags?.length) {
          const tagList = Array.isArray(route.query.tags) ? route.query.tags : route.query.tags.split(',');

          const indexSetMatch = flatIndexSetList.value
            .filter((item) => item.tags.some((tag: { name: LocationQueryValue; }) => tagList.includes(tag.name)))
            .map((val) => val.index_set_id);
          if (indexSetMatch.length) {
            store.updateIndexItem({
              ids: indexSetMatch,
              isUnionIndex: true,
              selectIsUnionSearch: true,
            });
            store.updateState({
              unionIndexItemList: tagList,
            });
            store.updateStorage({
              [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: 'union',
            });
          }
        }

        // 如果当前地址参数没有indexSetId，则默认取缓存中的索引信息
        // 同时，更新索引信息到store中
        if (!indexSetIdList.value.length) {
          const lastIndexSetIds = store.storage[BK_LOG_STORAGE.LAST_INDEX_SET_ID]?.[spaceUid.value];
          if (lastIndexSetIds?.length) {
            const firstFilterFn = (id: string) => flatIndexSetList.value.some((item: Record<string,unknown>) => filterFn(id, item));
            const validateIndexSetIds = lastIndexSetIds.filter(firstFilterFn);
            if (validateIndexSetIds.length) {
              commitIdexId(validateIndexSetIds);
              store.updateStorage({
                [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: validateIndexSetIds.length > 1 ? 'union' : 'single',
              });
            } else {
              store.updateStorage({
                [BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB]: 'single',
              });
            }
          }
        }

        // 如果解析出来的索引集信息不为空
        // 需要检查索引集列表中是否包含解析出来的索引集信息
        // 避免索引信息不存在导致的频繁错误请求和异常提示
        const emptyIndexSetList: ((string | undefined))[] = [];
        const indexSetItems: ((IndexSetOption))[] = [];
        const indexSetIds: (string|undefined)[] = [];

        if (indexSetIdList.value.length) {
          indexSetIdList.value.forEach(id => {
            const item = flatIndexSetList.value.find((item: Record<string,unknown>) => filterFn(id, item));
            if (!item) {
              emptyIndexSetList.push(id);
            }

            if (item) {
              indexSetItems.push(item);
              indexSetIds.push(id);
            }
          });

          if (emptyIndexSetList.length) {
            store.updateIndexItem({ ids: [], items: [] });
            store.updateState({ indexId: '' });
          }

          if (indexSetItems.length) {
            commitIdexId(indexSetIds, { items: indexSetItems });
          }
        }

        // 如果经过上述逻辑，缓存中没有索引信息，则默认取第一个有数据的索引
        if (!indexSetIdList.value.length) {
          const defIndexItem =
            flatIndexSetList.value.find(
(              item) => item.permission?.[VIEW_BUSINESS] && item.tags.every((tag: { tag_id: number; }) => tag.tag_id !== 4),
            ) ?? flatIndexSetList.value[0];
          const defaultId = [defIndexItem?.index_set_id];

          if (defaultId) {
            const strId = `${defIndexItem?.index_set_id}`;
            commitIdexId(defaultId, { items: [defIndexItem] });
            store.updateState({ indexId: strId });
          }
        }

        const indexId =
          store.storage[BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB] === 'single'
            ? store.indexItem.ids[0]
            : undefined;
        const unionList =
          store.storage[BK_LOG_STORAGE.INDEX_SET_ACTIVE_TAB] === 'union' ? store.indexItem.ids : undefined;

        // 修复：当 URL 中的 indexId 无效时，已经在上面选择了默认索引
        // 这里应该判断当前是否有有效的索引ID，而不是判断 emptyIndexSetList
        // emptyIndexSetList 只记录了无效的ID，不应该阻止默认索引的字段请求
        if (indexSetIdList.value.length > 0) {
          RetrieveHelper.setSearchingValue(true);

          const type = (indexId ?? route.params.indexId) ? 'single' : 'union';
          if (indexId && type === 'single') {
            store.updateState({ indexId });
            store.updateUnionIndexList({
              updateIndexItem: false,
              list: [],
            });
          }

          if (type === 'union') {
            store.updateUnionIndexList({
              updateIndexItem: false,
              list: [...(unionList ?? [])],
            });
          }

          store.updateIndexItem({ isUnionIndex: type === 'union' });

          RetrieveHelper.setIndexsetId(store.indexItem.ids, type, false);

          RetrieveHelper.fire(RetrieveEvent.TREND_GRAPH_PENDING);

          resolveAdditionKeyword(load).then(async () => {
            if (load !== indexLoad) return;
            const isExternal = store.isExternal;
            if (
              !isExternal &&
              isFeatureToggleOn('scene_search', [String(store.bkBizId), String(store.spaceUid)])
            ) {
              if (store.indexItem.retrieve_type === RetrieveType.Scene) {
                // 场景化检索：请求场景配置，从URL获取筛选参数
                const sceneCleared = await requestSceneConfigs();
                if (load !== indexLoad) return;
                if (!sceneCleared && store.isSceneFilterEmpty) {
                  RetrieveHelper.setSearchingValue(false);
                  resetRetrieveData(store);
                  // 首屏/刷新保留分享 URL；切业务才摘旧业务 indexId，避免子组件用旧 ID 拉数。
                  if (
                    shouldStripIndexIdOnEmptyScene({
                      hasRouteIndexId: !!route.params?.indexId,
                      isSpaceChanging: !!options.isSpaceChanging,
                    })
                  ) {
                    stripRouteIndexId();
                  }
                  return;
                }
              } else {
                requestSceneConfigs();
              }
            } else if (isExternal && store.indexItem.retrieve_type === RetrieveType.Scene) {
              // PO 环境下隐藏场景化检索，若 URL 携带 retrieve_type=scene 则回退到常规检索
              clearSceneRetrieveToNormal(useRetrieveStore().sceneConfigList);
            }

            const requestScope = () => JSON.stringify([store.spaceUid, store.indexItem.ids, store.indexItem.retrieve_type]);
            const requestedScope = requestScope();
            const isCurrentScope = () => load === indexLoad && requestScope() === requestedScope;
            store.requestIndexSetFieldInfo()
              .then(resp => {
                if (!isCurrentScope() || resp?.ignored) return;
                RetrieveHelper.fire(RetrieveEvent.TREND_GRAPH_SEARCH);

                if (
                  route.query.tab === 'origin' ||
                  route.query.tab === undefined ||
                  route.query.tab === null ||
                  route.query.tab === ''
                ) {
                  if (resp?.data?.fields?.length) {
                    store.requestIndexSetQuery()
                      .catch(err => {
                        console.error('requestIndexSetQuery failed:', err);
                      })
                      .finally(() => {
                        if (isCurrentScope()) RetrieveHelper.setSearchingValue(false);
                      });
                  }

                  if (!resp?.data?.fields?.length) {
                    store.updateIndexSetQueryResult({
                      is_error: true,
                      exception_msg: 'index-set-field-not-found',
                      is_loading: false,
                      is_pagination_loading: false,
                    });
                    RetrieveHelper.setSearchingValue(false);
                    if (isSceneMode.value) {
                      RetrieveHelper.fire(RetrieveEvent.SCENE_FIELD_EMPTY);
                    }
                  }
                } else {
                  RetrieveHelper.setSearchingValue(false);
                }

                RetrieveHelper.fire(RetrieveEvent.LEFT_FIELD_INFO_UPDATE);
                setSearchMode();
                setDefaultRouteUrl();
                const { ids, isUnionIndex, items } = store.indexItem;
                const currentQueryTab = RetrieveHelper.routeQueryTabValueFix(items?.[0], route.query.tab, isUnionIndex);
                syncIndexIdToRoute(isUnionIndex ? undefined : ids[0], isUnionIndex ? ids : undefined, currentQueryTab);
              })
              .catch(err => {
                if (!isCurrentScope()) return;
                console.error('requestIndexSetFieldInfo failed:', err);
                RetrieveHelper.setSearchingValue(false);
                setSearchMode();
                setDefaultRouteUrl();
              });
          });
        }

        if (!indexSetIdList.value.length) {
          const defaultId = flatIndexSetList.value[0]?.index_set_id;

          if (defaultId) {
            const strId = `${defaultId}`;
            store.updateIndexItem({
              ids: [strId],
              items: [flatIndexSetList.value[0]],
            });
            store.updateState({ indexId: strId });
          }
        }

        // const queryTab = RetrieveHelper.routeQueryTabValueFix(
        //   store.state.indexItem.items?.[0],
        //   route.query.tab,
        //   store.getters.isUnionSearch,
        // );
      })
      .catch(err => {
        if (load !== indexLoad) return;
        // 任何异常（请求失败 / then 内同步代码抛错）都要确保 loading 能退出
        // 否则 isPreApiLoaded 永远为 false，页面 v-loading 会一直转圈
        console.error('getIndexSetList failed:', err);
        isPreApiLoaded.value = true;
        RetrieveHelper.setSearchingValue(false);
        store.updateIndexSetQueryResult({
          is_error: true,
          exception_msg: err?.message || 'get-index-set-list-failed',
        });
      });
  };

  /**
   * 同步索引集到路由：有新 indexId 则写入，否则从 params 删除旧 indexId。
   * Vue Router 3 对 params.indexId = undefined 不会摘掉路径参数，必须 delete。
   */
  const stripRouteIndexId = () => {
    if (!route.params?.indexId) {
      return;
    }
    router.replace({
      params: omitRouteIndexId(route.params ?? {}),
      query: route.query,
    });
  };

  const syncIndexIdToRoute = (indexId?: string, unionList?: string[], queryTab: Record<string, any> = {}) => {
    const nextParams = indexId ? { ...(route.params ?? {}), indexId } : omitRouteIndexId(route.params ?? {});

    router.replace({
      params: nextParams,
      query: {
        ...route.query,
        ...queryTab,
        unionList: unionList ? JSON.stringify(unionList) : undefined,
      },
    });
  };

  // 解析默认URL为前端参数
  // 这里逻辑不要动，不做解析会导致后续前端查询相关参数的混乱
  const setDefaultRouteUrl = () => {
    const routeParams = store.retrieveParams;
    const resolver = new RetrieveUrlResolver({
      ...routeParams,
      datePickerValue: store.indexItem.datePickerValue,
      spaceUid: store.storage[BK_LOG_STORAGE.BK_SPACE_UID],
    });

    router.replace({
      query: { ...route.query, ...resolver.resolveParamsToUrl() },
    });
  };

  /**
   * 清空场景化检索条件并回退到常规检索
   */
  const clearSceneRetrieveToNormal = (configs: any[]) => {
    store.updateIndexItemParams({
      retrieve_type: 'normal',
      scene_active: '',
      scene_filter_values: {},
      keyword: '',
      addition: [],
    });
    store.updateStorage({ [BK_LOG_STORAGE.SEARCH_TYPE]: 0 });

    resetRetrieveData(store);

    // 从 URL 中清除场景相关参数及 keyword/addition
    const cleanQuery: Record<string, any> = { ...route.query, retrieve_type: 'normal' };
    delete cleanQuery.scene_active;
    delete cleanQuery.keyword;
    delete cleanQuery.addition;
    for (const key of getAllSceneFieldOpKeys(configs)) {
      delete cleanQuery[key];
    }
    router.replace({ query: cleanQuery });
  };

  /**
   * 请求场景配置数据，接口返回后从 URL query 中回填场景筛选值
   */
  const requestSceneConfigs = async (): Promise<boolean> => {
    const load = indexLoad;
    await useRetrieveStore().requestSceneConfigs();
    if (load !== indexLoad) return false;
    const configs = useRetrieveStore().sceneConfigList;
    const sceneActive = store.indexItem.scene_active;

    // 当前是场景化检索模式但不在灰度业务中，清空场景化检索条件并回退到常规检索
    if (sceneActive && !isFeatureToggleOn('scene_search', [String(bkBizId.value), String(spaceUid.value)])) {
      clearSceneRetrieveToNormal(configs);
      return true;
    }

    if (!sceneActive || !configs.length) return false;

    const sceneFieldKeys = getSceneFieldKeys(configs, sceneActive);
    if (!sceneFieldKeys.length) return false;

    // 读取当前业务的场景显示字段配置，以显示字段为主过滤回填值
    const allDisplayFields = store.storage[BK_LOG_STORAGE.SCENE_DISPLAY_FIELDS] ?? {};
    const bizDisplayFields = allDisplayFields[bkBizId.value] ?? {};
    // 格式: Array<[fieldKey, op]> | null
    const sceneDisplayFields: Array<[string, string]> | null | undefined = bizDisplayFields[sceneActive];
    const displayFieldKeys = sceneDisplayFields?.map(([k]) => k);

    const sceneConfig = getSceneConfig(configs, sceneActive);
    const fieldOpsMap = new Map<string, string[]>();
    sceneConfig?.fields.forEach(f => fieldOpsMap.set(f.key, f.ops ?? []));

    const result: Record<string, any> = {};
    for (const fieldKey of sceneFieldKeys) {
      const val = route.query[fieldKey];
      if (val === undefined || val === null || val === '') continue;
      // 显示字段为 null/undefined/空数组 表示全部显示，否则只回填显示字段中的值
      if (displayFieldKeys && displayFieldKeys.length > 0 && !displayFieldKeys.includes(fieldKey)) continue;

      // 读取 URL 中的操作符参数: field[op]=op，无则使用本地存储中的 op，再无则从字段配置取默认操作符
      const opFromUrl = route.query[`${fieldKey}[op]`];
      const storedTuple = sceneDisplayFields?.find(([k]) => k === fieldKey);
      const opFromStorage = Array.isArray(storedTuple) && storedTuple.length >= 2 ? storedTuple[1] : undefined;
      const defaultOp = getDefaultOp(fieldOpsMap.get(fieldKey));
      const op = opFromUrl || opFromStorage || defaultOp;

      result[fieldKey] = { op, value: val };
    }

    if (Object.keys(result).length) {
      store.updateIndexItem({ scene_filter_values: result });
    }

    return false;
  };

  getIndexSetList(() => {
    updateUrlArgs(route);
    restoreRouteParams();
  });

  // 只接收浏览器前进、后退和手动修改 hash。页面内部的 router.replace 已由操作方提交检索。
  let restoreSpaceHistory = false;
  const stopHistory = onRetrieveHistory(router, (to, from, changedSpace) => {
    if (changedSpace) {
      // 由空间 watcher 统一取消旧请求、加载目标索引列表，再恢复该历史条目的条件。
      restoreSpaceHistory = true;
      return;
    }
    const changed = (key: string) => to.query[key] !== from.query[key];
    // 同空间的历史条目也可能指向不同索引或不同检索模式，不能沿用当前字段和结果。
    if (from.path !== to.path || ['unionList', 'retrieve_type', 'scene_active', 'pid'].some(changed)) {
      handleSpaceIdChange(true);
      return;
    }
    if (store.isSceneMode) return;

    const conditions = ['keyword', 'addition', 'search_mode', 'ip_chooser', 'host_scopes'];
    const time = ['start_time', 'end_time', 'timezone', 'format', 'interval'];
    const restoreConditions = conditions.some(changed);
    const restoreTime = time.some(changed);
    if (!restoreConditions && !restoreTime) return;

    const resolver = new RouteUrlResolver({
      route: to,
      resolveFieldList: [...conditions, ...time, 'datePickerValue'],
    });
    const params = resolver.convertQueryToStore<Partial<RouteParams> & { interval?: string }>();
    if (restoreConditions) {
      const addition = params.addition ?? [];
      const searchMode = params.search_mode ?? 'ui';
      store.updateStorage({ [BK_LOG_STORAGE.SEARCH_TYPE]: searchMode === 'sql' ? 1 : 0 });
      store.updateIndexItemParams({
        keyword: params.keyword ?? '',
        addition,
        search_mode: searchMode,
        ip_chooser: params.ip_chooser ?? addition.find(item => item.field === '_ip-select_')?.value?.[0] ?? {},
        host_scopes: params.host_scopes ?? { modules: [], ips: '', target_nodes: [], target_node_type: '' },
      });
    }
    if (restoreTime) {
      const { start_time, end_time, datePickerValue, timezone, format, interval } = params;
      store.updateIndexItemParams({
        ...(start_time && end_time ? { start_time, end_time, datePickerValue } : {}),
        timezone: timezone ?? store.indexItem.timezone,
        format: format ?? store.indexItem.format,
        interval: interval ?? 'auto',
      });
    }
    RetrieveHelper.fire(RetrieveEvent.SEARCH_VALUE_CHANGE);
    if (!to.query.tab || to.query.tab === 'origin') {
      store.requestIndexSetQuery().catch(err => console.error('requestIndexSetQuery failed:', err));
    }
  });
  onUnmounted(() => {
    indexLoad++;
    stopHistory();
  });

  const handleSpaceIdChange = (restoreHistory: boolean) => {
    cancelPendingRetrieveRequests(store);
    // 与切换场景 tab 相同：取消请求后必须清字段/结果 loading，否则空筛选提前返回会永久转圈
    resetRetrieveData(store);

    const keepScene = shouldKeepSceneOnSpaceChange(store.indexItem.retrieve_type, route.query.retrieve_type);

    // resetIndexsetItemParams 的默认值取自上次解析的 URL，不得沿用旧空间的默认条件。
    if (restoreHistory || route.query.spaceUid === spaceUid.value) updateUrlArgs(route);
    const { start_time, end_time, timezone, datePickerValue } = store.indexItem;
    store.resetIndexsetItemParams({
      start_time,
      end_time,
      timezone,
      datePickerValue,
      pid: [],
      retrieve_type: keepScene ? RetrieveType.Scene : 'normal',
      scene_active: keepScene ? DEFAULT_SCENE_ACTIVE : '',
      scene_filter_values: {},
    });
    store.updateState({ indexId: '' });
    store.updateUnionIndexList([]);
    RetrieveHelper.setIndexsetId([], null);

    getIndexSetList(restoreHistory ? restoreRouteParams : undefined, { isSpaceChanging: !restoreHistory });
    store.requestFavoriteList();
  };

  // RetrieveHub 被 KeepAlive 缓存时，不能拿管理页的 query 发起检索或覆盖其地址。
  let reloadOnReturn = false;
  watch([spaceUid, () => route.name === 'retrieve'], ([uid, active], [previousUid, wasActive]) => {
    if (!active) {
      if (wasActive) indexLoad++;
      if (uid !== previousUid || !isPreApiLoaded.value) reloadOnReturn = true;
      return;
    }
    if (!wasActive) {
      if (reloadOnReturn || uid !== previousUid) handleSpaceIdChange(true);
      reloadOnReturn = false;
      restoreSpaceHistory = false;
      return;
    }
    const keepScene = shouldKeepSceneOnSpaceChange(store.indexItem.retrieve_type, route.query.retrieve_type);

    const restoreHistory = restoreSpaceHistory;
    restoreSpaceHistory = false;
    handleSpaceIdChange(restoreHistory);
    // 仅含 bizId 的合法历史地址也要完整保留，不能复用主动切空间的条件清理逻辑。
    if (restoreHistory) return;
    const routeQuery = route.query ?? {};

    if (routeQuery.spaceUid !== spaceUid.value) {
      const resolver = new RouteUrlResolver({ route });
      const nextParams = omitRouteIndexId(route.params ?? {});

      const nextQuery: Record<string, any> = {
        ...resolver.getDefUrlQuery(RETRIEVE_SPACE_SWITCH_KEEP_QUERY),
        spaceUid: spaceUid.value,
        bizId: bkBizId.value,
      };
      if (keepScene) {
        nextQuery.retrieve_type = RetrieveType.Scene;
        nextQuery.scene_active = DEFAULT_SCENE_ACTIVE;
      }

      router.replace({
        params: nextParams,
        query: nextQuery,
      });
    }
  });

  /** 开始处理滚动容器滚动时，收藏夹高度 */

  // 顶部二级导航高度，这个高度是固定的
  const subBarHeight = ref(64);

  // 计算滚动时二级导航和检索栏高度差
  // 这个高度差用来判定是够需要字段设置栏进行吸顶
  const paddingTop = ref(0);

  // 滚动容器高度
  const scrollContainerHeight = ref(0);

  // 滚动时，检索结果距离顶部高度
  const searchResultTop = ref(0);

  // 场景模式下记录原始滚动距离，用于与字段面板高度比较判断吸顶
  const sceneScrollTop = ref(0);
  const isSceneSearchStuck = ref(false);

  addEvent(RetrieveEvent.SCENE_SEARCH_STUCK, (stuck: boolean) => {
    isSceneSearchStuck.value = Boolean(stuck);
  });

  const isSceneMode = computed(() => store.isSceneMode);

  addEvent(RetrieveEvent.GLOBAL_SCROLL, event => {
    const scrollTop = (event.target as HTMLElement).scrollTop;
    paddingTop.value = scrollTop > subBarHeight.value ? subBarHeight.value : scrollTop;

    const diff = subBarHeight.value + trendGraphHeight.value;
    searchResultTop.value = scrollTop > diff ? diff : scrollTop;

    // 场景模式需要原始 scrollTop 判断字段面板是否滚出
    sceneScrollTop.value = scrollTop;
    if (!isSceneMode.value) {
      isSceneSearchStuck.value = false;
    }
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
   * 场景模式下：工具栏不吸顶，滚过工具栏 + 字段面板后检索条才吸顶
   * 常规模式下：阈值为二级导航栏高度（64px）
   */
  const SCENE_SUBBAR_HEIGHT = 52;

  const isSearchContextStickyTop = computed(() => {
    if (isSceneMode.value) {
      return isSceneSearchStuck.value;
    }
    return paddingTop.value === subBarHeight.value;
  });

  const hasSceneFilterTags = computed(() => {
    if (!isSceneMode.value) return false;
    return !store.isSceneFilterEmpty && isSearchContextStickyTop.value;
  });

  /**
   * 计算检索结果列表的滚动位置，监听是否滚动到顶部
   */
  const isSearchResultStickyTop = computed(() => {
    if (isSceneMode.value) {
      return (
        sceneFilterPanelHeight.value > 0 &&
        sceneScrollTop.value >=
          sceneFilterPanelHeight.value + SCENE_SUBBAR_HEIGHT + trendGraphHeight.value
      );
    }
    return searchResultTop.value === subBarHeight.value + trendGraphHeight.value;
  });

  /** * 结束计算 ***/
  watch(isSceneMode, sceneMode => {
    if (!sceneMode) {
      isSceneSearchStuck.value = false;
    }
  });

  onMounted(() => {
    RetrieveHelper.onMounted();
    store.requestFavoriteList();
  });

  onUnmounted(() => {
    store.requestPool.cancelAll();
    RetrieveHelper.destroy();
    const activeRowQueryKey = store.indexSetQueryResult.row_query_key;
    if (activeRowQueryKey) {
      storageHealthService.clearActiveQuery(activeRowQueryKey);
      retrieveRowCacheService.releaseQuery(activeRowQueryKey);
    }
    // 清理掉当前查询结果，避免下次进入空白展示，同时释放检索页大对象引用。
    store.resetIndexSetQueryResult({
      row_keys: [],
      row_query_key: '',
      cached_count: 0,
      is_error: false,
      exception_msg: '',
    });
    store.updateSqlQueryFieldList([]);
    store.resetIndexFieldInfo({
      fields: [],
      is_loading: false,
    });
    useRetrieveStore().updateIndexSetList([]);
    useRetrieveStore().resetRuntimeState();
  });

  return {
    isSearchContextStickyTop,
    isSearchResultStickyTop,
    stickyStyle,
    contentStyle,
    isFavoriteShown,
    isPreApiLoaded,
  };
};
