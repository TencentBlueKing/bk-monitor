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
import {
  type ComponentPublicInstance,
  computed,
  ref as deepRef,
  defineComponent,
  inject,
  onMounted,
  onUnmounted,
  shallowRef,
  useTemplateRef,
  watch,
} from 'vue';

import { Message } from 'bkui-vue';
import { listApplicationInfo } from 'monitor-api/modules/apm_meta';
import { listTraceViewConfig, traceGenerateQueryString } from 'monitor-api/modules/apm_trace';
import { updateFavorite } from 'monitor-api/modules/model';
import { copyText, random } from 'monitor-common/utils';
import pinyin from 'tiny-pinyin';
import { useI18n } from 'vue-i18n';
import { useRoute, useRouter } from 'vue-router';

import EmptyStatus from '../../components/empty-status/empty-status';
import RetrievalFilter from '../../components/retrieval-filter/retrieval-filter';
import {
  type IGetValueFnParams,
  type IWhereItem,
  EFieldType,
  EMethod,
  EMode,
} from '../../components/retrieval-filter/typing';
import {
  mergeWhereList,
  traceWhereChangeFormatter,
  traceWhereFormatter,
} from '../../components/retrieval-filter/utils';
import { DEFAULT_TIME_RANGE, handleTransformToTimestamp } from '../../components/time-range/utils';
import useUserConfig from '../../hooks/useUserConfig';
import { updateTimezone } from '../../i18n/dayjs';
import { useIsEnabledProfilingProvider } from '../../plugins/hooks';
import { useAppStore } from '../../store/modules/app';
import { useTraceExploreStore } from '../../store/modules/explore';
import DimensionFilterPanel from './components/dimension-filter-panel';
import FavoriteBox, { type IFavoriteGroup, EditFavorite } from './components/favorite-box';
import TraceExploreHeader from './components/trace-explore-header';
import TraceExploreLayout from './components/trace-explore-layout';
import TraceExploreSkeleton from './components/trace-explore-skeleton';
import TraceExploreView from './components/trace-explore-view/trace-explore-view';
import { useCandidateValue } from './hooks/use-candidate-value';
import {
  type TraceExploreApmHooks,
  type TraceExploreEmbedQuery,
  BRIDGE_PROPS_KEY,
  TRACE_EXPLORE_APM_HOOKS_KEY,
} from './trace-explore-apm';
import { getFilterByCheckboxFilter, safeParseJsonValueForWhere, tryURLDecodeParse } from './utils';

import type { ConditionChangeEvent, ExploreFieldList, HideFeatures, IApplicationItem, ICommonParams } from './typing';
/** 被 APM 宿主嵌入时，应用与时间范围由宿主页头提供，检索页头内不再重复渲染 */
const APM_EMBED_HIDE_FEATURES: HideFeatures = ['application', 'dateRange', 'gotoOld'];
/** trace检索默认选择的应用 */
const TRACE_EXPLORE_DEFAULT_APPLICATION = 'TRACE_EXPLORE_DEFAULT_APPLICATION';
/** 应用置顶列表 */
const TRACE_EXPLORE_APPLICATION_ID_THUMBTACK = 'trace_explore_application_id_thumbtack';

const TRACE_DEFAULT_RESIDENT_SETTING_KEY = [
  'trace_id',
  'trace_duration',
  'resource.service.name',
  'collections.resource.service.name',
  'span_name',
  'collections.span_name',
];
const SPAN_DEFAULT_RESIDENT_SETTING_KEY = ['trace_id', 'elapsed_time', 'resource.service.name', 'span_name'];
const DURATION_KEYS = ['trace_duration', 'elapsed_time'];
const INPUT_TAG_KEYS = ['span_id', 'trace_id'];
/* Span 不支持弹出枚举值的字段 */
const SPAN_NOT_SUPPORT_ENUM_KEYS = ['time', 'start_time', 'end_time', 'parent_span_id', 'span_id', 'trace_id'];
/* Trace 不支持弹出枚举值的字段 */
const TRACE_NOT_SUPPORT_ENUM_KEYS = ['min_start_time', 'max_end_time', 'trace_id', 'root_span_id'];

updateTimezone(window.timezone);
import { useFavoriteFieldsState } from './components/trace-explore-table/utils/favorite-fields';

import './trace-explore.scss';

export default defineComponent({
  name: 'TraceExplore',
  props: {},
  setup() {
    const { handleGetUserConfig, handleSetUserConfig } = useUserConfig();
    const { handleGetUserConfig: handleGetThumbtackUserConfig, handleSetUserConfig: handleSetThumbtackUserConfig } =
      useUserConfig();
    const { handleGetUserConfig: getResidentSettingUserConfig, handleSetUserConfig: setResidentSettingUserConfig } =
      useUserConfig();
    const {
      saveKey: saveTableFieldsKey,
      config: tableFieldsConfig,
      setConfig: setFavoriteTableConfig,
      refreshConfig: refreshTableFieldsConfig,
    } = useFavoriteFieldsState();
    const { t } = useI18n();
    const route = useRoute();
    const router = useRouter();
    const store = useTraceExploreStore();
    const appStore = useAppStore();
    const apmHooks = inject<null | TraceExploreApmHooks>(TRACE_EXPLORE_APM_HOOKS_KEY, null);
    const bridgeProps = inject(BRIDGE_PROPS_KEY, {});
    const bizId = computed(() => appStore.bizId);
    const favoriteBox = useTemplateRef<ComponentPublicInstance<typeof FavoriteBox>>('favoriteBox');
    const isCollapsed = shallowRef(false);
    const allFavoriteList = computed(() => {
      return favoriteBox.value?.getFavoriteList() || [];
    });
    /** 自动查询定时器 */
    let autoQueryTimer = null;
    const applicationLoading = shallowRef(true);
    const initializing = shallowRef(true);
    const queryPending = shallowRef(false);
    let disposed = false;
    let viewConfigRequest = 0;
    let queryRequest = 0;
    /** 默认选择的应用列表 */
    const defaultApplication = shallowRef('');
    /** 应用列表 */
    const applicationList = shallowRef<IApplicationItem[]>([]);
    const thumbtackList = shallowRef<string[]>([]);
    /** 是否展示收藏夹 */
    const isShowFavorite = shallowRef(false);
    /** 视角切换查询 */
    const cacheSceneQuery = new Map<string, Record<string, any>>();

    const filterMode = shallowRef<EMode>(EMode.ui);

    const where = shallowRef<IWhereItem[]>([]);
    /** 常驻筛选 */
    const commonWhere = shallowRef<IWhereItem[]>([]);
    /** 是否展示常驻筛选 */
    const showResidentBtn = shallowRef(true);
    /** 不同视角下维度字段的列表 */
    const fieldListMap = shallowRef<ExploreFieldList>({ trace: [], span: [] });
    /** table上方快捷筛选操作区域（ "包含" 区域中的 复选框组）选中的值 */
    const checkboxFilters = deepRef([]);
    /** 维度字段列表 */
    const fieldList = computed(() => {
      return store.mode === 'trace' ? fieldListMap.value.trace : fieldListMap.value.span;
    });
    const retrievalFields = computed(() => {
      function getType(item) {
        if (DURATION_KEYS.includes(item.name)) {
          return EFieldType.duration;
        }
        if (INPUT_TAG_KEYS.includes(item.name)) {
          return EFieldType.input;
        }
        return item.type;
      }
      return (fieldList.value as any[])
        .filter(item => item?.is_searched)
        .map(item => {
          const type = getType(item);
          const isEnableOptions = notSupportEnumKeys.value.includes(item.name)
            ? false
            : !!item?.is_dimensions || item?.type === EFieldType.boolean;
          return {
            ...item,
            isEnableOptions,
            /** 不支持聚合或无需拉取枚举值的字符串字段没有候选值，改用无需下拉的 tag 输入框 */
            type:
              !isEnableOptions && [EFieldType.keyword, EFieldType.input].includes(type)
                ? EFieldType.keywordInput
                : type,
            methods:
              item?.supported_operations?.map(s => ({
                ...s,
                alias: s.label,
                value: s.operator,
                wildcardValue: s?.wildcard_operator || '',
              })) || [],
          };
        });
    });

    /** 展示侧栏详情 */
    const showSlideDetail = shallowRef(null);
    /** 打开跨业务详情前缓存的业务上下文，关闭时还原 */
    let cachedBizContext: null | { bizId: number; spaceUid?: string } = null;

    const switchBizContextIfNeeded = (bizId?: number) => {
      if (bizId == null || Number.isNaN(+bizId)) return;
      const targetBizId = +bizId;
      const currentBizId = +(window.bk_biz_id || window.cc_biz_id);
      if (targetBizId === currentBizId) return;

      cachedBizContext = {
        bizId: currentBizId,
        spaceUid: window.space_uid,
      };
      window.bk_biz_id = targetBizId;
      window.cc_biz_id = targetBizId;
      const space = window.space_list?.find(item => +item.bk_biz_id === targetBizId);
      if (space?.space_uid) {
        window.space_uid = `${space.space_uid}`;
      }
    };

    const restoreBizContextIfNeeded = () => {
      if (!cachedBizContext) return;
      window.bk_biz_id = cachedBizContext.bizId;
      window.cc_biz_id = cachedBizContext.bizId;
      if (cachedBizContext.spaceUid != null) {
        window.space_uid = cachedBizContext.spaceUid;
      } else {
        const space = window.space_list?.find(item => +item.bk_biz_id === cachedBizContext.bizId);
        if (space?.space_uid) {
          window.space_uid = `${space.space_uid}`;
        }
      }
      cachedBizContext = null;
    };

    /** 宿主通过 bridgeProps.slideDetail 打开 Trace 详情侧边窗 */
    watch(
      () => bridgeProps?.slideDetail as null | { appName?: string; bizId?: number; traceId?: string },
      val => {
        if (!val?.traceId) {
          showSlideDetail.value = null;
          return;
        }
        // 仅切换业务上下文；appName 经 slideDetail 传给侧栏，不改 store，避免触发表格/图表重新请求
        switchBizContextIfNeeded(val.bizId);
        showSlideDetail.value = {
          type: 'trace',
          id: val.traceId,
          bizId: val.bizId,
          appName: val.appName,
        };
      },
      {
        deep: true,
        immediate: true,
      }
    );

    /** 侧边窗关闭：清空本地状态、还原业务并通知宿主（不改 store.appName，避免触发 getExploreList） */
    function handleSliderClose() {
      showSlideDetail.value = null;
      restoreBizContextIfNeeded();
      apmHooks?.onSliderClose?.();
    }

    const commonParams = shallowRef<ICommonParams>({
      app_name: '',
      query_string: '',
      filters: [],
      mode: store.mode,
    });

    // 字段配置就绪后再挂过滤栏，避免空字段参与 URL 条件恢复。
    const loading = shallowRef(true);
    const queryString = shallowRef('');
    const queryStringInput = shallowRef('');
    /** 默认选择的收藏Id */
    const defaultFavoriteId = shallowRef(null);
    /* 当前选择的收藏项 */
    const currentFavorite = shallowRef(null);
    const editFavoriteData = shallowRef<IFavoriteGroup['favorites'][number]>(null);
    const editFavoriteShow = shallowRef(false);
    let axiosController = new AbortController();

    const { getFieldsOptionValuesProxy } = useCandidateValue();

    const residentSettingOnlyId = computed(() => {
      const RESIDENT_SETTING = 'TRACE_RESIDENT_SETTING';
      return `${store.mode}_${store.appName}_${RESIDENT_SETTING}`;
    });
    /* 默认设置筛选字段 */
    const defaultResidentSetting = computed(() => {
      return store.mode === 'span'
        ? store.currentApp?.view_config?.span_config?.resident_setting || SPAN_DEFAULT_RESIDENT_SETTING_KEY
        : store.currentApp?.view_config?.trace_config?.resident_setting || TRACE_DEFAULT_RESIDENT_SETTING_KEY;
    });
    const residentConfig = shallowRef<{ fields: string[]; key: string }>();

    watch(
      () =>
        !applicationLoading.value && store.appName && showResidentBtn.value && filterMode.value !== EMode.queryString
          ? residentSettingOnlyId.value
          : '',
      async (key, _, onCleanup) => {
        let active = true;
        onCleanup(() => {
          active = false;
        });
        if (!key || residentConfig.value?.key === key) return;
        const fields = await getResidentSettingUserConfig<string[]>(key).catch(() => []);
        if (!active) return;
        residentConfig.value = { key, fields: fields || [] };
      },
      { immediate: true }
    );

    function handleGetResidentSettingUserConfig(key: string) {
      return residentConfig.value?.key === key
        ? Promise.resolve(residentConfig.value.fields)
        : getResidentSettingUserConfig<string[]>(key);
    }

    async function handleSetResidentSettingUserConfig(value: string) {
      const key = residentSettingOnlyId.value;
      const saved = await setResidentSettingUserConfig(value);
      if (saved && key === residentSettingOnlyId.value) residentConfig.value = { key, fields: JSON.parse(value) };
      return saved;
    }
    const appName = computed(() => store.appName);
    /** 当前应用是否开启 profiling 功能 */
    const enableProfiling = computed(() => !!store?.currentApp?.is_enabled_profiling);
    /* 过滤栏组件无需拉取枚举值的field */
    const notSupportEnumKeys = computed(() => {
      return store.mode === 'trace' ? TRACE_NOT_SUPPORT_ENUM_KEYS : SPAN_NOT_SUPPORT_ENUM_KEYS;
    });
    const retrievalFilterPlaceholder = computed(() => {
      return t('快捷键 / ，可直接输入 Trace ID / Span ID 快捷检索');
      // return store.mode === 'trace'
      //   ? t('快捷键 / ，可直接输入TraceID快捷检索')
      //   : t('快捷键 / ，可直接输入SpanID快捷检索');
    });
    const curFavoriteId = computed(() => currentFavorite.value?.config?.queryParams?.app_name);
    // 当前是否采用默认常驻设置 （检索条件栏使用）
    const isDefaultResidentSetting = computed(() => {
      if (curFavoriteId.value === appName.value) {
        return false;
      }
      return true;
    });
    // 当前选择的收藏项（检索条件栏使用）
    const retrievalSelectFavorite = computed(() => {
      if (currentFavorite.value) {
        return {
          commonWhere: currentFavorite.value?.config?.componentData?.commonWhere || [],
          where: currentFavorite.value?.config?.queryParams?.filters || [],
        };
      }
      return null;
    });
    // 收藏列表（检索条件栏使用）
    const retrievalFavoriteList = computed(() => {
      return allFavoriteList.value.map(item => ({
        ...item,
        config: {
          queryString: item?.config?.queryParams?.query || '',
          where: item?.config?.queryParams?.filters || [],
          commonWhere: item?.config?.componentData?.commonWhere || [],
        },
      }));
    });
    useIsEnabledProfilingProvider(enableProfiling);

    const cloneEmbedList = <T,>(val: T[]): T[] => JSON.parse(JSON.stringify(val || []));
    const applyEmbedQueryFromBridge = () => {
      try {
        const embedQuery = bridgeProps?.exploreQuery as TraceExploreEmbedQuery | undefined;
        if (!embedQuery?.hasUrlWhere) {
          return false;
        }
        const nextWhere = Array.isArray(embedQuery.where) ? cloneEmbedList(embedQuery.where) : [];
        const nextCommonWhere = Array.isArray(embedQuery.commonWhere) ? cloneEmbedList(embedQuery.commonWhere) : [];
        const nextQueryString = typeof embedQuery.queryString === 'string' ? embedQuery.queryString : '';
        const nextFilterMode = embedQuery.filterMode === EMode.queryString ? EMode.queryString : EMode.ui;
        const nextSelectedType = Array.isArray(embedQuery.selectedType) ? cloneEmbedList(embedQuery.selectedType) : [];
        where.value = nextWhere;
        commonWhere.value = nextCommonWhere;
        queryString.value = nextQueryString;
        filterMode.value = nextFilterMode;
        checkboxFilters.value = nextSelectedType;
        return true;
      } catch {
        return false;
      }
    };
    // 只在挂载时从宿主 URL 恢复一次。继续 watch exploreQuery 会把自身回写当新输入，触发递归更新。
    const embedRestoredFromUrl = apmHooks ? applyEmbedQueryFromBridge() : false;
    let lastEmbedQueryKey = embedRestoredFromUrl
      ? JSON.stringify({
          where: where.value,
          queryString: queryString.value,
          filterMode: filterMode.value,
          commonWhere: commonWhere.value,
          selectedType: checkboxFilters.value,
        })
      : '';

    watch(
      () => [bridgeProps?.viewOptions?.filters?.service_name, appName.value],
      ([serviceName, nextAppName], prev) => {
        if (!serviceName || !nextAppName) {
          return;
        }
        // URL 已恢复过滤条件时，不要用默认服务名覆盖 kind 等用户条件
        // if (embedRestoredFromUrl) {
        //   return;
        // }
        // 同名服务只换应用：应用名变化但服务名不变，保留用户已有过滤条件
        if (prev?.[0] && prev[1] && prev[0] === serviceName) {
          return;
        }
        if (where.value.length === 0) {
          where.value = [
            {
              key: 'resource.service.name',
              operator: 'equal',
              options: {
                group_relation: 'OR',
              },
              value: [serviceName],
            },
          ];
        }
        cacheSceneQuery.set(
          `trace_${nextAppName}`,
          structuredClone({
            where: [
              {
                key: 'collections.resource.service.name',
                operator: 'equal',
                options: { group_relation: 'OR' },
                value: [serviceName],
              },
            ],
            query_string: queryString.value,
            commonWhere: commonWhere.value,
          })
        );
      },
      {
        immediate: true,
      }
    );
    watch(
      () => store.refreshInterval,
      val => {
        autoQueryTimer && clearInterval(autoQueryTimer);
        if (val !== -1) {
          autoQueryTimer = setInterval(() => {
            handleQuery();
          }, val);
        }
      }
    );

    watch([() => store.timeRange, () => store.timezone, () => store.refreshImmediate], () => {
      handleQuery();
    });

    /** 视角切换 */
    function handelSceneChange(val: ICommonParams['mode'], oldVal: ICommonParams['mode']) {
      checkboxFilters.value = [];
      cacheSceneQuery.set(
        `${oldVal}_${appName.value}`,
        structuredClone({
          where: where.value,
          query_string: queryString.value,
          commonWhere: commonWhere.value,
        })
      );
      const cacheQuery = cacheSceneQuery.get(`${val}_${appName.value}`);
      where.value = cacheQuery?.where || [];
      queryString.value = cacheQuery?.query_string || '';
      commonWhere.value = cacheQuery?.commonWhere || [];
      handleQuery();
    }

    /** 应用切换 */
    function handleAppNameChange() {
      where.value = [];
      commonWhere.value = [];
      handleSetUserConfig(JSON.stringify(store.appName));
      handleQuery();
    }

    /** 获取应用列表 */
    async function getApplicationList() {
      applicationLoading.value = true;
      const [data] = await Promise.all([listApplicationInfo().catch(() => []), getAllUserConfig()]);
      if (disposed) return;
      applicationLoading.value = false;
      applicationList.value = data;
      store.updateAppList(data);
      if (window.source_app === 'apm') {
        store.updateAppName(bridgeProps.viewOptions?.filters?.app_name);
        return;
      }
      if (!store.appName || !data.find(item => item.app_name === store.appName)) {
        const defaultId = defaultApplication.value || thumbtackList.value?.[0];
        if (data.find(item => item.app_name === defaultId)) {
          store.updateAppName(defaultId);
        } else {
          store.updateAppName(data[0]?.app_name);
        }
      }
    }

    /** 应用置顶 */
    async function handleThumbtackChange(list: string[]) {
      thumbtackList.value = list;
      await handleSetThumbtackUserConfig(JSON.stringify(list));
    }

    /** 关闭维度列表 */
    function updateIsCollapsed(v: boolean) {
      isCollapsed.value = v;
    }

    function handleConditionChange(item: ConditionChangeEvent, isFromDimensionFilterPanel = false) {
      const { key, method: operator, value } = item;
      const isDuration = ['trace_duration', 'elapsed_time'].includes(key);
      const matched = value.match(/^(-?\d+)-(-?\d+)$/);
      if (filterMode.value === EMode.ui) {
        const newWhere = mergeWhereList(
          where.value,
          [
            {
              key,
              operator,
              value: isDuration && matched ? [matched[1], matched[2]] : safeParseJsonValueForWhere(value),
            },
          ],
          isFromDimensionFilterPanel
        );
        // TODO: 图表分析入口（仅在这个入口做）进行过滤时，同类字段做下合并
        handleWhereChange(newWhere);
        return;
      }
      let endStr = `NOT ${key} : "${value || ''}"`;
      if (operator === EMethod.eq) {
        endStr = `${key} : "${value || ''}"`;
      }
      if (isDuration && matched) {
        const [start, end] = value.split('-');
        endStr = `${key} : [${start} TO ${end}]`;
      }
      handleQueryStringChange(queryString.value ? `${queryString.value} AND ${endStr}` : `${endStr}`);
    }

    const handleQuery = async () => {
      if (initializing.value || disposed) return;
      const requestId = ++queryRequest;
      queryPending.value = true;
      axiosController.abort();
      axiosController = new AbortController();
      let query_string = '';
      let filters = mergeWhereList(where.value || [], commonWhere.value || []);
      if (filterMode.value === EMode.ui) {
        // 全文检索补充到query_string里
        const fullFilters = filters
          .filter(item => item.key === '*')
          .map(item => ({
            key: item.key,
            operator: 'equal',
            value: item.value,
            options: {},
          }));
        if (fullFilters.length) {
          if (fullFilters.length > 1) {
            const str = await traceGenerateQueryString(
              {
                filters: fullFilters,
              },
              {
                signal: axiosController.signal,
                needMessage: false,
              }
            ).catch(() => {
              return '';
            });
            query_string = str;
          } else {
            query_string = fullFilters[0]?.value?.[0] ? `"${fullFilters[0].value[0]}"` : '';
          }
        }
        filters = filters.filter(item => item.key !== '*');
      } else {
        query_string = queryString.value;
        filters = [];
      }

      if (disposed || requestId !== queryRequest) return;
      filters = [...filters, ...checkboxFilters.value.map(v => getFilterByCheckboxFilter(store.mode, v))];
      commonParams.value = {
        app_name: store.appName,
        mode: store.mode,
        query_string,
        filters,
      };
      queryPending.value = false;

      /** 携带traceId检索，展开详情侧栏 */
      const hasIdFilter = filters.find(item => item.key === 'trace_id');
      if (hasIdFilter) {
        showSlideDetail.value = {
          type: 'trace',
          id: hasIdFilter.value[0],
        };
      }
      setUrlParams();
    };

    async function getViewConfig() {
      const requestId = ++viewConfigRequest;
      if (!store.appName) {
        fieldListMap.value = { trace: [], span: [] };
        loading.value = false;
        return true;
      }
      loading.value = true;
      const requestAppName = store.appName;
      const { trace_config = [], span_config = [] } = await listTraceViewConfig({
        app_name: requestAppName,
      }).catch(() => ({ trace_config: [], span_config: [] }));
      if (disposed || requestId !== viewConfigRequest) return;
      if (requestAppName !== store.appName) return getViewConfig();

      fieldListMap.value = {
        trace: trace_config.map(item => ({
          ...item,
          pinyinStr: pinyin.convertToPinyin(`${item.alias}(${item.name})`, '').toLocaleLowerCase(),
        })),
        span: span_config.map(item => ({
          ...item,
          pinyinStr: pinyin.convertToPinyin(`${item.alias}(${item.name})`, '').toLocaleLowerCase(),
        })),
      };
      loading.value = false;
      return true;
    }

    /** 获取所有的用户相关配置（默认应用，收藏栏显隐，应用置顶列表） */
    async function getAllUserConfig() {
      await Promise.allSettled([
        handleGetUserConfig<string>(TRACE_EXPLORE_DEFAULT_APPLICATION).then(res => {
          defaultApplication.value = res;
        }),
        handleGetThumbtackUserConfig<string[]>(TRACE_EXPLORE_APPLICATION_ID_THUMBTACK).then(res => {
          thumbtackList.value = res || [];
        }),
      ]);
    }

    onMounted(async () => {
      if (!apmHooks) {
        getUrlParams();
      }
      await getApplicationList();
      if (disposed) return;
      await getViewConfig();
      if (disposed) return;
      initializing.value = false;
      handleQuery();
    });

    watch(appName, async () => {
      if (initializing.value) return;
      if (await getViewConfig()) handleQuery();
    });

    onUnmounted(() => {
      disposed = true;
      viewConfigRequest += 1;
      queryRequest += 1;
      axiosController.abort();
      autoQueryTimer && clearInterval(autoQueryTimer);
    });

    function getUrlParams() {
      const {
        start_time,
        end_time,
        timezone,
        refreshInterval,
        sceneMode,
        app_name,
        filterMode: queryFilterMode,
        where: queryWhere,
        commonWhere: queryCommonWhere,
        showResidentBtn: queryShowResidentBtn,
        queryString: queryQueryString,
        selectedType,
        favorite_id,
        trace_id,
        slideDetail /** 兼容一下老版本的listType和query参数 */: listType,
        query,
        sortBy,
        descending,
      } = route.query;
      try {
        store.init({
          timeRange: start_time ? [start_time as string, end_time as string] : DEFAULT_TIME_RANGE,
          timezone: timezone as string,
          mode: ((listType || sceneMode) as 'span' | 'trace') || 'span',
          appName: app_name as string,
          refreshInterval: Number(refreshInterval) || -1,
          refreshImmediate: random(3),
          tableSortContainer: {
            sortBy: (sortBy as string) || '',
            descending: descending === 'false' ? false : descending === 'true' ? true : null,
          },
        });
        where.value = tryURLDecodeParse(queryWhere as string, []);
        commonWhere.value = tryURLDecodeParse(queryCommonWhere as string, []);
        checkboxFilters.value = tryURLDecodeParse(selectedType as string, []);
        queryString.value = (query || queryQueryString) as string;
        if (typeof queryShowResidentBtn === 'undefined') {
          showResidentBtn.value = true;
        } else {
          showResidentBtn.value = tryURLDecodeParse<boolean>(queryShowResidentBtn as string, false);
        }
        filterMode.value = (queryFilterMode as EMode) || EMode.ui;
        if (favorite_id) {
          defaultFavoriteId.value = Number(favorite_id);
        }
        if (trace_id) {
          where.value.push({ key: 'trace_id', operator: 'equal', value: [trace_id as string] });
        }
      } catch (error) {
        console.log('route query:', error);
      }
    }

    function setUrlParams() {
      if (apmHooks) {
        const nextQuery = {
          where: where.value,
          queryString: queryString.value,
          filterMode: filterMode.value,
          commonWhere: commonWhere.value,
          selectedType: checkboxFilters.value,
        };
        const nextKey = JSON.stringify(nextQuery);
        if (nextKey === lastEmbedQueryKey) {
          return;
        }
        lastEmbedQueryKey = nextKey;
        apmHooks.onExploreQueryChange?.(nextQuery);
        return;
      }
      const { ...otherQuery } = route.query;
      const queryParams = {
        ...otherQuery,
        start_time: store.timeRange[0],
        end_time: store.timeRange[1],
        timezone: store.timezone,
        refreshInterval: String(store.refreshInterval),
        sceneMode: store.mode,
        app_name: store.appName,
        queryString: queryString.value,
        where: JSON.stringify(where.value),
        commonWhere: JSON.stringify(commonWhere.value),
        showResidentBtn: String(showResidentBtn.value),
        filterMode: filterMode.value,
        selectedType: JSON.stringify(checkboxFilters.value),
        sortBy: store.tableSortContainer?.sortBy || '',
        descending: String(store.tableSortContainer?.descending),
      };

      const targetRoute = router.resolve({
        query: queryParams,
      });
      // /** 防止出现跳转当前地址导致报错 */
      if (targetRoute.fullPath !== route.fullPath) {
        router.replace({
          query: queryParams,
        });
      }
    }

    function handleCommonWhereChange(whereP: IWhereItem[]) {
      commonWhere.value = whereP;
      handleQuery();
    }
    function handleWhereChange(whereP: IWhereItem[]) {
      where.value = whereP;
      apmHooks?.onConditionChange?.(whereP);
      handleQuery();
    }
    function handleQueryStringChange(val: string) {
      queryString.value = val;
      apmHooks?.onQueryStringChange?.(val);
      handleQuery();
    }
    function handleQueryStringInputChange(val: string) {
      queryStringInput.value = val;
    }
    function handleShowResidentBtnChange(val: boolean) {
      showResidentBtn.value = val;
      setUrlParams();
    }
    function handleFilterModeChange(filterModeP: EMode) {
      filterMode.value = filterModeP;
      apmHooks?.onFilterModeChange?.(filterModeP);
      handleQuery();
    }
    function handleFilterSearch() {
      handleQuery();
    }

    /**
     * @description table上方快捷筛选操作区域（ "包含" 区域中的 复选框组）值改变后回调
     *
     */
    function handleCheckboxFiltersChange(checkboxGroupEvent: string[]) {
      checkboxFilters.value = checkboxGroupEvent;
      handleQuery();
    }

    function getRetrievalFilterValueData(params: IGetValueFnParams) {
      const [startTime, endTime] = handleTransformToTimestamp(store.timeRange);
      return getFieldsOptionValuesProxy(
        {
          app_name: store.appName,
          start_time: startTime,
          end_time: endTime,
          fields: params?.fields || [],
          limit: params?.limit || 5,
          filters:
            params?.where?.map(item => ({
              key: item.key,
              operator: 'like',
              value: item.value || [],
            })) || [],
          query_string: params?.queryString || '',
          mode: store.mode,
          isInit__: params?.isInit__ || false,
        } as any,
        fieldList.value
      )
        .then(res => {
          return {
            count: res.count,
            list: res.list,
          };
        })
        .catch(() => ({
          count: 0,
          list: [],
        }));
      // return getFieldsOptionValues(
      //   {
      //     app_name: store.appName,
      //     start_time: startTime,
      //     end_time: endTime,
      //     fields: params?.fields || [],
      //     limit: params?.limit || 5,
      //     filters:
      //       params?.where?.map(item => ({
      //         key: item.key,
      //         operator: 'like',
      //         value: item.value || [],
      //       })) || [],
      //     query_string: params?.queryString || '',
      //     mode: store.mode,
      //   },
      //   {
      //     signal: axiosController.signal,
      //   }
      // )
      //   .then(res => {
      //     const data = res?.[params?.fields?.[0]] || [];
      //     return {
      //       count: +data?.length || 0,
      //       list:
      //         data?.map(item => ({
      //           id: item,
      //           name: item,
      //         })) || [],
      //     };
      //   })
      //   .catch(() => {
      //     return {
      //       count: 0,
      //       list: [],
      //     };
      //   });
    }

    /**
     * 处理收藏夹变更的回调函数
     * @param {object} data - 收藏夹配置数据,为空时表示清除收藏
     * @description 当收藏夹变更时:
     * 1. 更新当前收藏夹值
     * 2. 如果有收藏数据,则用收藏的配置更新查询条件(where)、通用查询条件(commonWhere)和查询语句(queryString)
     * 3. 如果清除收藏,则重置所有查询条件为空
     */
    function handleFavoriteChange(data) {
      currentFavorite.value = data || null;
      if (data) {
        const favoriteConfig = data?.config;
        where.value = favoriteConfig?.queryParams?.filters || [];
        // commonWhere.value = favoriteConfig?.componentData?.commonWhere || [];
        // 收藏的filters字段已经包含了commonWhere的条件，所以这里不需要再设置commonWhere
        commonWhere.value = [];
        queryString.value = favoriteConfig?.queryParams?.query || '';
        filterMode.value = favoriteConfig?.componentData?.filterMode || EMode.ui;
        if (favoriteConfig?.componentData?.tableFieldsConfig?.key) {
          setFavoriteTableConfig(
            favoriteConfig.componentData.tableFieldsConfig.key,
            favoriteConfig.componentData.tableFieldsConfig?.config || {
              displayFields: [],
              fieldsWidth: {},
            }
          );
          refreshTableFieldsConfig();
        }
        store.init({
          mode: favoriteConfig?.queryParams?.mode || 'span',
          appName: favoriteConfig?.queryParams?.app_name || store.appName,
          timeRange: favoriteConfig?.componentData?.timeRange || DEFAULT_TIME_RANGE,
          refreshInterval: favoriteConfig?.componentData?.refreshInterval || -1,
        });
        store.sortParamsToTableSortContainer(favoriteConfig?.queryParams?.sort || []);
      } else {
        where.value = [];
        queryString.value = '';
        commonWhere.value = [];
      }
      handleQuery();
    }

    /** 收藏夹新开标签页 */
    function handleFavoriteOpenBlank(data) {
      const href = `${location.origin}${location.pathname}?bizId=${bizId.value}#${route.path}`;
      window.open(`${href}?favorite_id=${data.id}`, '_blank');
    }

    /**
     * 处理收藏保存的异步函数
     * @param {boolean} isEdit - 是否为编辑模式，默认为 false
     * @description
     * 该函数用于处理 Trace 探索页面的收藏功能：
     * - 收集当前的时间范围、过滤条件等查询参数
     * - 根据 isEdit 参数决定是更新现有收藏还是创建新收藏
     * - 编辑模式下直接更新收藏并刷新列表
     * - 非编辑模式下打开收藏编辑弹窗
     */
    async function handleFavoriteSave(isEdit = false) {
      const [startTime, endTime] = handleTransformToTimestamp(store.timeRange);
      const filters = mergeWhereList(where.value || [], commonWhere.value || []);
      const params = {
        config: {
          componentData: {
            mode: store.mode,
            filterMode: filterMode.value,
            commonWhere: commonWhere.value,
            timeRange: store.timeRange,
            refreshInterval: store.refreshInterval,
            tableFieldsConfig: {
              // 表格显示字段也需要收藏
              key: saveTableFieldsKey.value,
              config: tableFieldsConfig.value,
            },
          },
          queryParams: {
            app_name: store.appName,
            start_time: startTime,
            end_time: endTime,
            filters: filterMode.value === EMode.queryString ? [] : filters,
            offset: 0,
            limit: 30,
            query: filterMode.value === EMode.queryString ? queryString.value : '',
            sort: store.sortParams,
            mode: store.mode,
          },
        },
      } as any;
      if (isEdit) {
        await updateFavorite(currentFavorite.value.id, {
          type: 'trace',
          ...params,
        });
        favoriteBox.value.refreshGroupList();
        Message({
          theme: 'success',
          message: t('收藏成功'),
        });
      } else {
        editFavoriteData.value = params;
        editFavoriteShow.value = true;
      }
    }

    function handleEditFavoriteShow(isShow) {
      editFavoriteShow.value = isShow;
    }
    function handleFavoriteShowChange(isShow: boolean) {
      isShowFavorite.value = isShow;
    }

    function handleCreateApp() {
      const url = location.href.replace(location.hash, '#/apm/home');
      window.open(url, '_blank');
    }
    function handleClearRetrievalFilter() {
      commonWhere.value = [];
      where.value = [];
      queryString.value = '';
      defaultFavoriteId.value = null;
      currentFavorite.value = null;
      handleQuery();
    }

    async function handleCopyWhereQueryString(whereParams: IWhereItem[]) {
      const filters = whereParams.map(item => {
        if (item.key === '*') {
          return {
            ...item,
            operator: 'equal',
            options: {},
          };
        }
        const type = fieldList.value.find(v => v.name === item.key)?.type || 'keyword';
        return {
          ...item,
          value: [EFieldType.integer, EFieldType.long].includes(type as EFieldType)
            ? item.value.map(v => {
                const numberV = Number(v);
                return numberV === 0 ? 0 : numberV || v;
              })
            : item.value,
        };
      });
      if (filters.length) {
        const copyStr = await traceGenerateQueryString({
          filters,
        }).catch(() => {
          return '';
        });
        if (copyStr) {
          copyText(copyStr, msg => {
            Message({
              message: msg,
              theme: 'error',
            });
            return;
          });
          Message({
            message: t('复制成功'),
            theme: 'success',
          });
        }
      }
    }

    function handleSetCommonWhereToFavoriteCache(whereP: IWhereItem[]) {
      if (currentFavorite.value) {
        currentFavorite.value = {
          ...currentFavorite.value,
          config: {
            ...(currentFavorite.value?.config || {}),
            componentData: {
              ...(currentFavorite.value?.config?.componentData || {}),
              commonWhere: whereP,
            },
          },
        };
      }
    }
    return {
      apmHooks,
      t,
      isCollapsed,
      defaultApplication,
      applicationLoading,
      initializing,
      isQueryStringMode: computed(() => filterMode.value === EMode.queryString),
      queryPending,
      applicationList,
      thumbtackList,
      isShowFavorite,
      fieldListMap,
      where,
      fieldList,
      commonParams,
      loading,
      queryString,
      residentSettingOnlyId,
      commonWhere,
      showResidentBtn,
      filterMode,
      checkboxFilters,
      defaultResidentSetting,
      appName,
      allFavoriteList,
      defaultFavoriteId,
      currentFavorite,
      editFavoriteShow,
      editFavoriteData,
      notSupportEnumKeys,
      showSlideDetail,
      retrievalFilterPlaceholder,
      retrievalFields,
      isDefaultResidentSetting,
      retrievalSelectFavorite,
      retrievalFavoriteList,
      setUrlParams,
      handleQuery,
      handleAppNameChange,
      handleThumbtackChange,
      handelSceneChange,
      handleFavoriteShowChange,
      updateIsCollapsed,
      handleConditionChange,
      getRetrievalFilterValueData,
      handleCommonWhereChange,
      handleWhereChange,
      handleQueryStringChange,
      handleQueryStringInputChange,
      handleShowResidentBtnChange,
      handleFilterModeChange,
      handleFilterSearch,
      handleCheckboxFiltersChange,
      handleFavoriteChange,
      handleFavoriteOpenBlank,
      handleFavoriteSave,
      handleEditFavoriteShow,
      handleCreateApp,
      handleClearRetrievalFilter,
      handleCopyWhereQueryString,
      handleSetCommonWhereToFavoriteCache,
      handleGetResidentSettingUserConfig,
      handleSetResidentSettingUserConfig,
      handleSliderClose,
    };
  },
  render() {
    return (
      <div class='trace-explore'>
        <div
          style={{ display: this.isShowFavorite ? 'block' : 'none' }}
          class='favorite-panel'
        >
          <FavoriteBox
            ref='favoriteBox'
            defaultFavoriteId={this.defaultFavoriteId}
            type='trace'
            onChange={this.handleFavoriteChange}
            onClose={() => this.handleFavoriteShowChange(false)}
            onOpenBlank={this.handleFavoriteOpenBlank}
          />
        </div>
        <div class='main-panel'>
          <div class={['header-panel', { 'is-apm-trace': window.source_app === 'apm' }]}>
            <TraceExploreHeader
              applicationLoading={this.applicationLoading}
              hideFeatures={this.apmHooks ? APM_EMBED_HIDE_FEATURES : []}
              isShowFavorite={this.isShowFavorite}
              list={this.applicationList}
              thumbtackList={this.thumbtackList}
              onAppNameChange={this.handleAppNameChange}
              onFavoriteShowChange={this.handleFavoriteShowChange}
              onSceneModeChange={this.handelSceneChange}
              onThumbtackChange={this.handleThumbtackChange}
            />
          </div>
          <div class={['trace-explore-content', { 'is-apm-trace': window.source_app === 'apm' }]}>
            {this.initializing || this.loading ? (
              <TraceExploreSkeleton
                showResident={this.showResidentBtn && !this.isQueryStringMode}
                type='filter'
              />
            ) : (
              <RetrievalFilter
                v-slots={{ residentSkeleton: () => <TraceExploreSkeleton type='resident' /> }}
                changeWhereFormatter={traceWhereChangeFormatter}
                commonWhere={this.commonWhere}
                defaultResidentSetting={this.defaultResidentSetting}
                defaultShowResidentBtn={this.showResidentBtn}
                favoriteList={this.retrievalFavoriteList}
                fields={this.retrievalFields as any[]}
                filterMode={this.filterMode}
                getValueFn={this.getRetrievalFilterValueData}
                handleGetUserConfig={this.handleGetResidentSettingUserConfig}
                handleSetUserConfig={this.handleSetResidentSettingUserConfig}
                isDefaultResidentSetting={this.isDefaultResidentSetting}
                isShowClear={true}
                isShowCopy={true}
                isShowFavorite={true}
                isShowResident={true}
                loadDelay={300}
                placeholder={this.retrievalFilterPlaceholder}
                queryString={this.queryString}
                residentSettingOnlyId={this.residentSettingOnlyId}
                selectFavorite={this.retrievalSelectFavorite}
                where={this.where}
                whereFormatter={traceWhereFormatter}
                onCommonWhereChange={this.handleCommonWhereChange}
                onCopyWhere={this.handleCopyWhereQueryString}
                onFavorite={this.handleFavoriteSave}
                onModeChange={this.handleFilterModeChange}
                onQueryStringChange={this.handleQueryStringChange}
                onQueryStringInputChange={this.handleQueryStringInputChange}
                onSearch={this.handleFilterSearch}
                onSetFavoriteCache={this.handleSetCommonWhereToFavoriteCache}
                onShowResidentBtnChange={this.handleShowResidentBtnChange}
                onWhereChange={this.handleWhereChange}
              />
            )}
            {!this.initializing && !this.applicationLoading && !this.applicationList.length && (
              <div class='create-app-guide'>
                <EmptyStatus
                  textMap={{ 'empty-app': this.t('暂无应用') }}
                  type='empty-app'
                >
                  <p class='subTitle'>
                    <i18n-t keypath='无法查询调用链，请先 {0}'>
                      <span onClick={() => this.handleCreateApp()}>{this.t('创建应用')}</span>
                    </i18n-t>
                  </p>
                </EmptyStatus>
              </div>
            )}
            {(this.initializing || !!this.applicationList.length) && (
              <TraceExploreLayout
                class='content-container'
                isCollapsed={this.isCollapsed}
                onUpdate:isCollapsed={this.updateIsCollapsed}
              >
                {{
                  aside: () => (
                    <div class='dimension-filter-panel'>
                      <DimensionFilterPanel
                        list={this.fieldList}
                        listLoading={this.initializing || this.loading}
                        params={this.commonParams}
                        onClose={() => this.updateIsCollapsed(true)}
                        onConditionChange={this.handleConditionChange}
                      />
                    </div>
                  ),
                  default: () => (
                    <div class='result-content-panel'>
                      {this.applicationLoading || !this.appName ? (
                        <TraceExploreSkeleton
                          mode={this.commonParams.mode}
                          type='results'
                        />
                      ) : (
                        <TraceExploreView
                          checkboxFilters={this.checkboxFilters}
                          commonParams={this.commonParams}
                          configLoading={this.initializing || this.loading}
                          fieldListMap={this.fieldListMap}
                          queryPending={this.queryPending}
                          showSlideDetail={this.showSlideDetail}
                          onCheckboxFiltersChange={this.handleCheckboxFiltersChange}
                          onClearRetrievalFilter={this.handleClearRetrievalFilter}
                          onConditionChange={this.handleConditionChange}
                          onSetUrlParams={this.setUrlParams}
                          onSliderClose={this.handleSliderClose}
                        />
                      )}
                    </div>
                  ),
                }}
              </TraceExploreLayout>
            )}
          </div>
        </div>
        <EditFavorite
          data={this.editFavoriteData}
          isCreate={true}
          isShow={this.editFavoriteShow}
          onClose={() => this.handleEditFavoriteShow(false)}
          onSuccess={() => this.handleEditFavoriteShow(false)}
        />
      </div>
    );
  },
});
