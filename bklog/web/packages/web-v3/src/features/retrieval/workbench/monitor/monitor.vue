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

<script setup>
  import RetrievePageSkeleton from '@/app/skeleton/retrieve-page-skeleton.vue';

import { useApplicationStore } from '@/app/state/domains/application-store';
import { useRetrieveStore } from '@/app/state/domains/retrieve-store';

  import { computed, ref, watch, provide } from 'vue';

  import * as authorityMap from '@/shared/lib/authority-map';
  import { handleTransformToTimestamp } from '@/shared/ui/time-range/utils';

  import { updateTimezone } from '@/platform/i18n/dayjs';
  import { ConditionOperator } from '@/app/state/condition-operator';
  import RouteUrlResolver, { RetrieveUrlResolver } from '@/app/state/url-resolver';
  import { isEqual } from 'lodash-es';
  import { useRoute, useRouter } from "vue-router";

  import useResizeObserve from '../../../../shared/composables/use-resize-observe';
  import useScroll from '../../../../shared/composables/use-scroll';
  import SelectIndexSet from '../condition-comp/select-index-set.tsx';
  import { getInputQueryIpSelectItem } from '../search-bar/utils/const.common.ts';
  import SearchBar from '../search-bar/index.vue';
  import QueryHistory from '../sub-bar/query-history.vue';
  import SearchResultPanel from '../search-result-panel/index.vue';
  import RetrieveHelper from '../../retrieve-helper.tsx';

  const GLOBAL_SCROLL_SELECTOR = RetrieveHelper.getScrollSelector();

  const props = defineProps({
    indexSetApi: {
      type: Function,
      default: null,
    },
    timeRange: {
      type: Array,
      default: () => ['now-15m', 'now'],
    },
    timezone: {
      type: String,
      default: '',
    },
    refleshImmediate: {
      type: String,
      default: '',
    },
    handleChartDataZoom: {
      type: Function,
      default: null,
    },
  });

  provide('handleChartDataZoom', props.handleChartDataZoom);

  const store = useApplicationStore();
  const router = useRouter();
  const route = useRoute();
  const indexSetParams = computed(() => store.indexItem);
  const initLoading = ref(true);

  // 解析默认URL为前端参数
  // 这里逻辑不要动，不做解析会导致后续前端查询相关参数的混乱
  // store.dispatch('updateIndexItemByRoute', { route, list: [] });

  // const setDefaultIndexsetId = () => {
  //   if (!route.query.indexId) {
  //     const routeParams = store.getters.retrieveParams;
  //     const resolver = new RetrieveUrlResolver({
  //       ...routeParams,
  //       datePickerValue: store.state.indexItem.datePickerValue,
  //     });
  //     if (store.getters.isUnionSearch) {
  //       router.replace({ query: { ...route.query, ...resolver.resolveParamsToUrl() } });
  //       return;
  //     }
  //     if (store.state.indexId) {
  //       router.replace({
  //         query: {
  //           ...route.query,
  //           indexId: store.state.indexId,
  //           ...resolver.resolveParamsToUrl(),
  //         },
  //       });
  //     }
  //   }
  // };

  const getApmIndexSetList = async () => {
    useRetrieveStore().updateIndexSetLoading(true);
    useRetrieveStore().updateIndexSetList([]);
    return props
      .indexSetApi()
      .then(res => {
        let indexSetList = [];
        if (res.length) {
          // 有索引集
          // 根据权限排序
          const s1 = [];
          const s2 = [];
          for (const item of res) {
            if (item.permission?.[authorityMap.SEARCH_LOG_AUTH]) {
              s1.push(item);
            } else {
              s2.push(item);
            }
          }
          indexSetList = s1.concat(s2);
          // 索引集数据加工
          indexSetList.forEach(item => {
            item.index_set_id = `${item.index_set_id}`;
            item.indexName = item.index_set_name;
            item.lightenName = ` (${item.indices.map(item => item.result_table_id).join(';')})`;
          });
          useRetrieveStore().updateIndexSetList(indexSetList);
          return indexSetList;
        }
      })
      .finally(() => {
        initLoading.value = false;
        useRetrieveStore().updateIndexSetLoading(false);
      });
  };

  /**
   * 拉取索引集列表
   */
  const getIndexSetList = () => {
    if (!props.indexSetApi) return;
    getApmIndexSetList().then(res => {
      if (!res?.length) return;
      // 拉取完毕根据当前路由参数回填默认选中索引集
      // store.dispatch('updateIndexItemByRoute', { route, list: res }).then(() => {
      //   setDefaultIndexsetId();
      //   store.dispatch('requestIndexSetFieldInfo').then(() => {
      //     store.dispatch('requestIndexSetQuery');
      //   });
      // });
    });
  };

  const setRouteQuery = query => {
    if (query) {
      router.replace({
        query,
      });
      return;
    }
    const routeQuery = { ...route.query };
    const { keyword, addition, ip_chooser, search_mode, begin, size } = store.retrieveParams;
    const resolver = new RetrieveUrlResolver({
      keyword,
      addition,
      ip_chooser,
      search_mode,
      begin,
      size,
    });
    Object.assign(routeQuery, resolver.resolveParamsToUrl());
    router.replace({
      query: routeQuery,
    });
  };

  const handleIndexSetSelected = payload => {
    if (!isEqual(indexSetParams.value.ids, payload.ids) || indexSetParams.value.isUnionIndex !== payload.isUnionIndex) {
      if (payload.isUnionIndex) {
        setRouteQuery({
          ...route.query,
          indexId: undefined,
          unionList: JSON.stringify(payload.ids),
          clusterParams: undefined,
        });
        return;
      }
      setRouteQuery({ ...route.query, indexId: payload.ids[0], unionList: undefined, clusterParams: undefined });
      store.updateUnionIndexList(payload.isUnionIndex ? (payload.ids ?? []) : []);
      store.requestIndexSetItemChanged(payload ?? {}).then(() => {
        useRetrieveStore().updateChartKey();
        store.requestIndexSetQuery();
      });
    }
  };

  const updateSearchParam = payload => {
    const { keyword, addition, ip_chooser, search_mode } = payload;
    const foramtAddition = (addition ?? []).map(item => {
      const instance = new ConditionOperator(item);
      return instance.formatApiOperatorToFront();
    });

    if (Object.keys(ip_chooser).length) {
      foramtAddition.unshift(getInputQueryIpSelectItem(ip_chooser));
    }

    setRouteQuery();

    store.updateIndexItemParams({
      keyword,
      addition: foramtAddition,
      ip_chooser,
      begin: 0,
      search_mode,
    });

    setTimeout(() => {
      store.requestIndexSetQuery();
    });
  };

  const init = () => {
    const result = handleTransformToTimestamp(props.timeRange, store.retrieveParams.format);
    const resolver = new RouteUrlResolver({ route });
    store.updateIndexItem({
      ...resolver.convertQueryToStore(),
      start_time: result[0],
      end_time: result[1],
      datePickerValue: props.timeRange,
    });
    getIndexSetList();
  };
  init();

  watch(
    () => props.timeRange,
    async val => {
      if (!val) return;
      getIndexSetList();
      store.updateIsSetDefaultTableColumn(false);
      const result = handleTransformToTimestamp(val, store.retrieveParams.format);
      store.updateIndexItemParams({ start_time: result[0], end_time: result[1], datePickerValue: val });
      if ((await store.requestIndexSetFieldInfo())?.ignored) return;
      store.requestIndexSetQuery();
    },
  );

  watch(
    () => props.timezone,
    val => {
      if (!val) return;
      store.updateIndexItemParams({ timezone: val });
      updateTimezone(val);
      store.requestIndexSetQuery();
    },
  );

  watch(
    () => props.refleshImmediate,
    () => {
      store.requestIndexSetQuery();
    },
  );

  const activeTab = ref('origin');
  const searchBarHeight = ref(0);
  const resultRow = ref();
  const handleHeightChange = height => {
    searchBarHeight.value = height;
  };

  const initIsShowClusterWatch = watch(
    () => store.clusterParams,
    () => {
      if (store.clusterParams) {
        activeTab.value = 'clustering';
        initIsShowClusterWatch();
      }
    },
    { deep: true },
  );

  watch(
    () => store.indexItem.isUnionIndex,
    () => {
      if (store.indexItem.isUnionIndex && activeTab.value === 'clustering') {
        activeTab.value = 'origin';
      }
    },
  );

  const stickyStyle = computed(() => {
    const searchBarOffset = `${searchBarHeight.value + 8}px`;
    return {
      '--offset-search-bar': searchBarOffset,
      '--top-searchbar-height': searchBarOffset,
    };
  });

  const contentStyle = computed(() => {
    return {
      '--left-width': `0px`,
    };
  });

  /** 开始处理滚动容器滚动时，收藏夹高度 */

  // 顶部二级导航高度，这个高度是固定的
  const subBarHeight = ref(64);
  const paddingTop = ref(0);
  // 滚动容器高度
  const scrollContainerHeight = ref(0);

  useScroll(GLOBAL_SCROLL_SELECTOR, event => {
    if (event.target) {
      const scrollTop = event.target.scrollTop;
      paddingTop.value = scrollTop > subBarHeight.value ? subBarHeight.value : scrollTop;
    }
  });

  useResizeObserve(
    GLOBAL_SCROLL_SELECTOR,
    entry => {
      scrollContainerHeight.value = entry.target.offsetHeight;
    },
    0,
  );

  const isStickyTop = computed(() => {
    if (window.__IS_MONITOR_TRACE__) {
      return false;
    }
    return paddingTop.value === subBarHeight.value;
  });

  // const isScrollY = computed(() => {
  //   return !window.__IS_MONITOR_TRACE__
  // })

  /** * 结束计算 ***/
</script>
<template>
  <div
    :style="stickyStyle"
    :class="['retrieve-v2-index', { 'scroll-y': true, 'is-sticky-top': isStickyTop }]"
  >
    <RetrievePageSkeleton v-if="initLoading" embedded />
    <div
      v-show="!initLoading"
      class="sub-head"
    >
      <SelectIndexSet
        :popover-options="{ offset: '-6,10' }"
        @collection="getIndexSetList"
        @selected="handleIndexSetSelected"
      ></SelectIndexSet>
      <QueryHistory @change="updateSearchParam"></QueryHistory>
    </div>
    <div
      v-show="!initLoading"
      :style="contentStyle"
      :class="['retrieve-v2-body']"
    >
      <div class="retrieve-v2-content">
        <SearchBar @height-change="handleHeightChange"></SearchBar>
        <div
          ref="resultRow"
          :style="{
            height: `calc(100% - ${searchBarHeight + 14}px)`,
          }"
          class="result-row"
        >
          <SearchResultPanel v-model:active-tab="activeTab"></SearchResultPanel>
        </div>
      </div>
    </div>
  </div>
</template>
<style lang="scss">
@use './monitor.scss' as *;
  @use '../../workspace/segment-pop.scss' as *;
</style>
