/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) available.
 *
 * Copyright (C) 2017-2025 Tencent.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台社区版 (BlueKing PaaS Community Edition):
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
  computed,
  defineAsyncComponent,
  defineComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  provide,
  reactive,
  ref,
  toRefs,
  watch,
} from 'vue';

import { Button, Checkbox, Loading, Message, Popover, ResizeLayout, Switcher, Tab } from 'bkui-vue';
import dayjs from 'dayjs';
import { CancelToken } from 'monitor-api/cancel';
import { traceDetail } from 'monitor-api/modules/apm_trace';
import { formatWithTimezone } from 'monitor-common/utils/timezone';
import { typeTools } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';
import { useRoute } from 'vue-router';

import CompareSelect from '../../../components/compare-select/compare-select';
import EmptyStatus from '../../../components/empty-status/empty-status';
import MonitorTab from '../../../components/monitor-tab/monitor-tab';
import StatisticsTable, { type IFilterItem } from '../../../components/statistics-table/statistics-table';
import TraceView from '../../../components/trace-view';
import SearchBar from '../../../components/trace-view/search-bar';
import { formatDuration } from '../../../components/trace-view/utils/date';
// import FlameGraph from '../../../plugins/charts/flame-graph/flame-graph';
import FlameGraphV2 from '../../../plugins/charts/flame-graph-v2/flame-graph';
import TopoSpanList from '../../../plugins/charts/span-list/topo-span-list';
import { useSpanDetailQueryStore } from '../../../store/modules/span-detail-query';
import { getAppLink } from '../../../utils/app-link';
import { toUnixMilliseconds } from '../../../utils/date';
import TraceLlmObservation from './llm-observation';
import { useLlmObservation } from './llm-observation/hooks/use-llm-observation';
import { useTracePanelPreference } from './llm-observation/hooks/use-trace-panel-preference';

import type { LlmSpanRowView } from './llm-observation/utils/typings';
const MonitorTraceLog = defineAsyncComponent(
  () =>
    import(/* webpackChunkName: "monitor-trace-log" */ '../../../plugins/charts/monitor-trace-log/monitor-trace-log')
);
import {
  DEFAULT_TRACE_DATA,
  QUERY_TRACE_RELATION_APP,
  SOURCE_CATEGORY_EBPF,
  TRACE_INFO_TOOL_FILTERS,
  VIRTUAL_SPAN,
} from '../../../store/constant';
import { useTraceStore } from '../../../store/modules/trace';
import {
  type DirectionType,
  type ISpanClassifyChild,
  type ISpanClassifyItem,
  type ITraceData,
  type ITraceTree,
  ETopoType,
} from '../../../typings';
import { COMPARE_DIFF_COLOR_LIST, updateTemporaryCompareTrace } from '../../../utils/compare';
import SpanDetails from '../span-details';
import NodeTopo from './node-topo';
import TraceDetailHeader from './trace-detail-header';

import type { Span } from '../../../components/trace-view/typings';

import './trace-detail.scss';

/**
 * Vite 不再将 mermaid 打包/拆分，内部的 import 'fork-mermaid' 留给宿主 webpack 按自身策略解析
 * 宿主 webpack 对 mermaid 的 bundling 方式与 trace 主站一致，不会出现 getBBox 问题
 */
const SequenceGraph = defineAsyncComponent(() => import('../../../plugins/charts/sequence-graph/sequence-graph'));
const { TabPanel } = Tab;

const TraceDetailProps = {
  isInTable: {
    type: Boolean,
    default: false,
  },
  appName: {
    type: String,
    default: '',
  },
  /** 跨业务打开时的目标业务 ID，缺省则使用当前 window 业务 */
  bizId: {
    type: [Number, String],
    default: undefined,
  },
  traceID: {
    type: String,
    default: '',
  },
};

type ErrorChildItem = {
  filter_key: string;
  filter_operator?: string;
  filter_value: number | string | string[];
  name: string;
  type: string;
};

type IPanelEnum = 'flame' | 'llm' | 'log' | 'sequence' | 'statistics' | 'timeline' | 'topo';

interface IState {
  activePanel: IPanelEnum;
  compareSpanList: Span[];
  compareTraceID: string;
  filterSpanIds: string[];
  filterSpanSubTitle: string;
  isClassifyFilter: boolean;
  isCollapsefilter: boolean;
  isCompareView: boolean;
  matchedSpanIds: number;
  searchKeywords: string[];
  selectClassifyFilters: { [key: string]: number | string };
  tabPanels: ITabItem[];
  traceMainStyle: string;
}

interface ITabItem {
  icon: string;
  id: string; // id
  name: string;
}

const TOOLS_ROW_HEIGHT = 90; // 工具栏高度 90 第三期功能不显示 暂时改为 58
const VIEW_CONTAINER_MIN_HEIGHT = 620; // 详情面板最小高度
/** 自身需要使用左右方向键的元素，焦点在其中时不触发搜索结果切换 */
const ARROW_KEY_OWNER_SELECTOR = [
  'input',
  'textarea',
  'select',
  '[contenteditable]:not([contenteditable="false"])',
  '[role="combobox"]',
  '[role="listbox"]',
  '[role="menu"]',
  '[role="radiogroup"]',
  '[role="slider"]',
  '[role="spinbutton"]',
  '[role="tablist"]',
].join(',');
/** 顶部分类按钮（服务 / 错误 / 最大耗时）点击后能过滤或定位内容的视图，其余视图下不可点击 */
const CLASSIFY_FILTER_PANELS: IPanelEnum[] = ['timeline', 'topo', 'statistics'];

/** OTLP StatusCode: 0 UNSET, 1 OK, 2 ERROR */
const ERROR_STATUS_CODE = 2;
/** 模型执行错误的执行节点类别，与后端 distribution 的键一致（AGENT / LLM / TOOL） */
const LLM_EXECUTION_SPAN_TYPES: string[] = ['AGENT', 'LLM', 'TOOL'];

export default defineComponent({
  name: 'TraceDetail',
  props: TraceDetailProps,
  setup(props) {
    const route = useRoute();
    /** 取消请求方法 */
    let searchCancelFn = () => {};
    const { t } = useI18n();
    const store = useTraceStore();
    /** 跨业务场景优先使用 props.bizId，供 SpanDetails 等子树 inject */
    const resolvedBizId = computed(() => {
      if (props.bizId != null && props.bizId !== '' && !Number.isNaN(+props.bizId)) {
        return +props.bizId;
      }
      return +(window.bk_biz_id || window.cc_biz_id);
    });
    const resolveBizId = () => resolvedBizId.value;
    provide('bizId', resolvedBizId);
    const spanDetailQueryStore = useSpanDetailQueryStore();
    /** 缓存不同tab下的过滤选项 */
    const cacheFilterToolsValues = {
      waterFallAndTopo: ['duration'],
      sequenceAndFlame: [''],
      statistics: ['endpoint', 'service'],
    };
    let resizeObserver: any = null;
    const state = reactive<IState>({
      /** 当前tab */
      activePanel: 'timeline',
      /** 搜索关键字 */
      searchKeywords: [],
      /** Classify 过滤 */
      selectClassifyFilters: {},
      /** 搜索结果 spanId */
      matchedSpanIds: 0,
      /** 瀑布图动态样式 计算高度 */
      traceMainStyle: '',
      /** tab panel 配置 */
      tabPanels: [
        { id: 'llm', name: t('LLM 观测'), icon: 'LLM' },
        { id: 'timeline', name: t('瀑布列表'), icon: 'Waterfall' },
        { id: 'topo', name: t('节点拓扑'), icon: 'Component' },
        { id: 'statistics', name: t('表格统计'), icon: 'table' },
        { id: 'sequence', name: t('时序图'), icon: 'Sequence' },
        { id: 'flame', name: t('火焰图'), icon: 'Flame' },
        { id: 'log', name: t('日志'), icon: 'a-logrizhi' },
      ],
      isClassifyFilter: false,
      filterSpanIds: [],
      filterSpanSubTitle: '',
      isCollapsefilter: false,
      isCompareView: false,
      compareTraceID: '',
      compareSpanList: [],
    });
    const traceView = ref(null);
    const traceDetailElem = ref(null);
    const traceMainElem = ref(null);
    const relationTopo = ref(null);
    const statisticsElem = ref(null);
    const searchBarElem = ref<InstanceType<typeof SearchBar>>(null);
    const baseMessage = ref<HTMLDivElement>();
    const isbaseMessageWrap = ref<boolean>(false);
    const isSticky = ref<boolean>(false); // 工具栏是否吸顶
    const showSpanDetails = ref(false); // span 详情弹窗
    const spanDetails = ref<null | Span>(null);
    const viewTool = ref(null);
    const traceGraphResize = ref(null);
    const compareSelect = ref(null);
    let resetFilterListFunc: (() => void) | null = null;
    /** span list 面板宽度 */
    const spanListWidth = ref(350);
    /** 记录 span list 面板关闭前宽度 由于组件参数执行顺序问题 需要记录关闭前重新打开后进行初始化 */
    const localSpanListWidth = ref(350);
    /** 工具栏输入框搜索内容 */
    const filterKeywords = ref<string[]>([]);
    const showCompareSelect = computed(() => {
      return ['topo', 'statistics', 'flame'].includes(state.activePanel) && topoType.value === ETopoType.time;
    });

    const isFullscreen = inject<boolean>('isFullscreen', false);
    const contentLoading = ref<boolean>(false);
    const traceData = computed<ITraceData>(() => store.traceData);
    const traceTree = computed<ITraceTree>(() => store.traceTree);
    const spanGroupTree = computed<Span[]>(() => store.spanGroupTree);
    const originCrossAppSpanMaps = computed(() => store.originCrossAppSpanMaps);
    const isLoading = computed<boolean>(() => store.traceLoading);
    const ellipsisDirection = computed(() => store.ellipsisDirection);
    const traceViewFilters = computed(() => store.traceViewFilters);
    const diffPercentList = computed(() => COMPARE_DIFF_COLOR_LIST.map(val => `${val.value}%`));
    const enabledTimeAlignment = ref(false);
    const curViewElem = computed(() => {
      switch (state.activePanel) {
        case 'timeline':
          return traceView.value as any;
        case 'topo':
          return relationTopo.value as any;
        case 'statistics':
          return statisticsElem.value as any;
      }
      return undefined;
    });
    const serviceCount = computed<number>(() =>
      traceData.value.span_classify.reduce((pre, cur) => {
        let total = pre;
        if (cur.type === 'service') {
          total += 1;
        }
        return total;
      }, 0)
    );
    // 层级数

    const spanDepth = computed<number>(() => {
      let maxDepth = -1;
      for (const span of traceTree.value.spans) maxDepth = Math.max(maxDepth, span.depth);
      return maxDepth + 1;
    });
    /** 工具栏过滤选项 */
    const filterToolList = computed(() =>
      TRACE_INFO_TOOL_FILTERS.filter(item => item.show && item.effect.includes(state.activePanel))
    );
    /** 是否展示 span list */
    const showSpanList = computed(() => ['sequence', 'topo'].includes(state.activePanel));
    /** 当前视图下顶部分类按钮是否可点击 */
    const isClassifyClickable = computed(() => CLASSIFY_FILTER_PANELS.includes(state.activePanel));
    const currentTraceId = computed(() => props.traceID || traceData.value.trace_id);
    /** 顶部错误卡片的子项：普通 Trace / 无模型错误的 LLM Trace 会返回 children=[] */
    const errorCardChildren = computed<ISpanClassifyChild[]>(
      () => traceData.value.span_classify.find(item => item.type === 'error')?.children || []
    );
    /**
     * 顶部错误分项。父级「总错误」恒为首项（展示态），
     * children 按接口数组顺序逐项追加，以兼容后台扩展的新类别；数量为 0 的分项置灰且不可点击。
     */
    const errorItemList = computed(() => {
      const errorCard = traceData.value.span_classify.find(item => item.type === 'error');
      if (!errorCard) return [];
      const total: {
        clickable: boolean;
        count: number;
        distribution?: Record<string, number>;
        filter_key: string;
        filter_operator?: string;
        filter_value: number | string | string[];
        id: string;
        isTotal: boolean;
        name: string;
        type: string;
      } = {
        id: errorCard.type,
        type: errorCard.type,
        name: errorCard.name,
        count: errorCard.count,
        filter_key: errorCard.filter_key,
        filter_value: errorCard.filter_value,
        filter_operator: undefined,
        distribution: undefined,
        clickable: errorCard.count > 0 && isClassifyClickable.value,
        isTotal: true,
      };
      return [
        total,
        ...errorCardChildren.value.map(child => ({
          id: child.type,
          type: child.type,
          name: child.name,
          count: child.count,
          filter_key: child.filter_key,
          filter_value: child.filter_value,
          filter_operator: child.filter_operator,
          distribution: child.distribution,
          // 模型执行错误会切到 LLM 观测、其他调用错误会切到瀑布列表，均不受当前视图是否可分类限制；
          // 其余扩展分项需所在视图支持分类定位，统计接口不支持按子项过滤，统计视图下置灰
          clickable:
            child.count > 0 &&
            (child.type === 'llm_error' ||
              child.type === 'other_error' ||
              (isClassifyClickable.value && state.activePanel !== 'statistics')),
          isTotal: false,
        })),
      ];
    });
    // 快捷跳转文案
    const exploreButtonName = computed(() => {
      if (state.activePanel === 'log') {
        return t('更多日志');
      }
      return '';
    });
    /* 当前应用名称：优先 props.appName（关联 trace 侧滑场景） */
    const appName = computed(() => props.appName || store.traceData.appName);
    const llmObservation = useLlmObservation({ appName, bizId: resolvedBizId, traceId: currentTraceId });
    const visibleTabPanels = computed(() =>
      state.tabPanels.filter(item => item.id !== 'llm' || llmObservation.hasTraces.value)
    );
    const panelPreference = useTracePanelPreference({
      appName,
      bizId: resolvedBizId,
      traceId: currentTraceId,
      hasLlmTraces: llmObservation.hasTraces,
      llmLoading: llmObservation.loading,
      traceLoading: computed(() => isLoading.value || store.loading || !traceTree.value.spans.length),
    });
    const traceInfoReady = computed(() => !isLoading.value && !store.loading && traceTree.value.spans.length > 0);
    const isEmpty = computed(
      () =>
        !isLoading.value &&
        !store.loading &&
        !llmObservation.loading.value &&
        !llmObservation.ioLoading.value &&
        !llmObservation.hasTraces.value &&
        !traceTree.value.spans.length
    );
    const pageLoading = computed(() =>
      state.activePanel === 'llm' && llmObservation.hasTraces.value
        ? false
        : isLoading.value ||
          store.loading ||
          (!traceTree.value.spans.length && (llmObservation.loading.value || llmObservation.ioLoading.value))
    );
    provide('traceId', currentTraceId);
    provide('appName', appName);
    /**
     * 如果 spanEnd - spanStart > 2h，时间范围固定为 [spanEnd - 2h, spanEnd]。
     * 如果 spanEnd - spanStart <= 2h，左边界固定为 spanStart - 1h；右边界则分两种：
     * spanEnd 在最近 1 小时内时取 now，否则取 spanEnd + 1h。
     */
    const customTimeProvider = computed(() => {
      const traceStartTime = Math.floor(traceData.value.trace_info.trace_start_time / 1000);
      const traceEndTime = Math.floor(traceData.value.trace_info.trace_end_time / 1000);
      const diff = dayjs(traceEndTime).diff(dayjs(traceStartTime), 'millisecond');

      /** end_time - start_time 没超过 2 小时 */
      if (Math.abs(diff) <= 2 * 60 * 60 * 1000) {
        const diff2 = dayjs().diff(dayjs(traceEndTime), 'millisecond');
        // span 的 end_time 在当前一小时内
        if (Math.abs(diff2) <= 60 * 60 * 1000) {
          return [
            dayjs(traceStartTime).subtract(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
            dayjs().format('YYYY-MM-DD HH:mm:ssZZ'),
          ];
        }
        return [
          dayjs(traceStartTime).subtract(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
          dayjs(traceEndTime).add(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
        ];
      }
      return [
        dayjs(traceEndTime).subtract(2, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
        dayjs(traceEndTime).format('YYYY-MM-DD HH:mm:ssZZ'),
      ];
    });
    provide('customTimeProvider', customTimeProvider);
    /* 节点拓扑类型 时间/服务 */
    const topoType = ref<ETopoType>(ETopoType.time);

    /**
     * @description: 选择过滤条件
     * @param {ISpanClassifyItem} classify
     */
    const handleSelectFilters = async (classify: ISpanClassifyItem) => {
      if (!isClassifyClickable.value) return;
      const { filter_key: filterKey, filter_value: filterValue, app_name: appName } = classify;
      // 取消已选
      if (state.selectClassifyFilters[filterKey] === filterValue && appName === state.selectClassifyFilters.app_name) {
        state.selectClassifyFilters = {};
        state.searchKeywords.splice(0, state.searchKeywords.length);
        state.searchKeywords = [];
        state.selectClassifyFilters = {};
        await searchBarElem.value?.handleChange([]);
        clearSearch();
        return;
      }
      state.selectClassifyFilters = {};
      state.searchKeywords.splice(0, state.searchKeywords.length);

      let keyword = '';
      const matchesIds: any = [];
      const mathesTopoNodeIds: string[] = [];
      const { original_data: originalData, topo_nodes: topoNodes } = traceData.value;
      switch (classify.type) {
        case 'error':
          keyword = classify.name;
          if (state.activePanel === 'timeline') {
            originalData.forEach((data: any) => {
              if (
                data.status.code === classify.filter_value &&
                spanGroupTree.value.some(span => span.span_id === data.span_id)
              ) {
                matchesIds.push(data.span_id);
              }
            });
          } else if (state.activePanel === 'topo') {
            topoNodes.forEach(node => {
              if (node.error) {
                mathesTopoNodeIds.push(node.id);
              }
            });
          }
          break;
        case 'max_duration':
          keyword = classify.name;
          if (state.activePanel === 'timeline') {
            originalData.forEach((data: any) => {
              if (
                data.elapsed_time === classify.filter_value &&
                spanGroupTree.value.some(span => span.span_id === data.span_id)
              ) {
                matchesIds.push(data.span_id);
              }
            });
          } else if (state.activePanel === 'topo') {
            topoNodes.forEach(node => {
              if (node.duration === classify.filter_value) {
                mathesTopoNodeIds.push(node.id);
              }
            });
          }
          break;
        default:
          keyword = `service:${classify.name}`;
          if (state.activePanel === 'timeline') {
            (originCrossAppSpanMaps.value[classify.app_name as string] || []).forEach((data: any) => {
              if (
                data.resource['service.name'] === classify.filter_value &&
                spanGroupTree.value.some(span => span.span_id === data.span_id)
              ) {
                matchesIds.push(data.span_id);
              }
            });
          } else if (state.activePanel === 'topo') {
            topoNodes.forEach(node => {
              if (node.service_name === classify.filter_value) {
                mathesTopoNodeIds.push(node.id);
              }
            });
          }
          break;
      }
      state.searchKeywords.push(keyword);
      state.selectClassifyFilters[filterKey] = filterValue;
      if (classify.app_name) {
        state.selectClassifyFilters.app_name = classify.app_name;
      }
      state.isClassifyFilter = true;
      await searchBarElem.value?.handleChange([keyword]);

      if (state.activePanel === 'statistics') {
        // 统计过滤参数
        const filterDict: IFilterItem = {
          type: classify.type,
          value: classify.type === 'service' ? classify.filter_value : '',
        };
        (statisticsElem.value as any).handleKeywordFilter(filterDict);
      } else if (['timeline', 'topo'].includes(state.activePanel)) {
        const comps = curViewElem.value;
        const isTopo = state.activePanel === 'topo';
        comps?.handleClassifyFilter(isTopo ? mathesTopoNodeIds : new Set(matchesIds), classify);
        state.matchedSpanIds = isTopo ? mathesTopoNodeIds.length : matchesIds.length;
        if (state.activePanel === 'topo') {
          state.filterSpanIds = matchesIds;
          state.filterSpanSubTitle = classify.type === 'service' ? (classify.filter_value as string) : classify.name;
          state.isCollapsefilter = false;
        }
      }
    };
    /** 读取 span 上的嵌套字段值，用于按接口下发的 filter_key（如 llm_detail.span_type）匹配 */
    const getSpanFilterField = (data: any, filterKey: string) =>
      filterKey.split('.').reduce((value, key) => (value == null ? undefined : value[key]), data);
    /** 在错误 Span 范围内按子项条件收集命中 spanId，语义对齐后端 filter_operator（in / not_in / 等于） */
    const collectErrorChildSpanIds = (item: {
      filter_key: string;
      filter_operator?: string;
      filter_value: number | string | string[];
    }) => {
      const ids = new Set<string>();
      const expect = Array.isArray(item.filter_value) ? item.filter_value : [item.filter_value];
      const inScope = new Set(spanGroupTree.value.map(span => span.span_id));
      traceData.value.original_data.forEach((data: any) => {
        if (data.status?.code !== ERROR_STATUS_CODE || !inScope.has(data.span_id)) return;
        const actual = getSpanFilterField(data, item.filter_key);
        const isIn = actual != null && expect.some(value => String(value) === String(actual));
        const matched = item.filter_operator === 'not_in' ? !isIn : isIn;
        if (matched) ids.add(data.span_id);
      });
      return ids;
    };
    /**
     * 点击子项：不切换标签页，在当前视图内按子项条件定位。条件由接口下发（filter_key / filter_value / filter_operator），
     * 不写死类别，以兼容后台扩展的新分项。
     */
    const handleErrorChildClick = (item: {
      filter_key: string;
      filter_operator?: string;
      filter_value: number | string | string[];
      name: string;
      type: string;
    }) => {
      if (!isClassifyClickable.value) return;
      const matched = collectErrorChildSpanIds(item);
      if (state.activePanel === 'timeline') {
        state.searchKeywords = [item.name];
        state.selectClassifyFilters = {
          'status.code': ERROR_STATUS_CODE,
          [item.filter_key]: Array.isArray(item.filter_value) ? item.filter_value.join(',') : item.filter_value,
        };
        state.isClassifyFilter = true;
        searchBarElem.value?.handleChange([item.name]);
        (traceView.value as any)?.handleClassifyFilter(matched);
        state.matchedSpanIds = matched.size;
      } else if (state.activePanel === 'topo') {
        const matchedNodeIds = traceData.value.topo_nodes.reduce<string[]>((acc, node) => {
          if (node.spans?.some(spanId => matched.has(spanId))) acc.push(node.id);
          return acc;
        }, []);
        state.searchKeywords = [item.name];
        state.selectClassifyFilters = {
          'status.code': ERROR_STATUS_CODE,
          [item.filter_key]: Array.isArray(item.filter_value) ? item.filter_value.join(',') : item.filter_value,
        };
        state.isClassifyFilter = true;
        searchBarElem.value?.handleChange([item.name]);
        (relationTopo.value as any)?.handleClassifyFilter(new Set(matchedNodeIds), {
          ...item,
          type: 'error',
        });
        state.matchedSpanIds = matchedNodeIds.length;
        state.filterSpanIds = Array.from(matched);
        state.filterSpanSubTitle = item.name;
        state.isCollapsefilter = false;
      }
    };
    /** 点击「模型执行错误」：切到 LLM 观测，按执行节点类别注入分类定位（不按关键词匹配） */
    const handleLlmErrorClick = (item: { filter_value: number | string | string[]; name: string }) => {
      const spanTypes = Array.isArray(item.filter_value) ? item.filter_value : [];
      if (!spanTypes.length) return;
      panelPreference.selectPanel('llm');
      llmObservation.applyErrorClassify({ label: `${t('当前 Trace')} · ${item.name}`, spanTypes });
    };
    /** 点击「总错误」：不切换标签页，复用原有分类筛选在当前视图内定位全部错误 */
    const handleTotalErrorClick = () => {
      const errorCard = traceData.value.span_classify.find(card => card.type === 'error');
      if (errorCard) handleSelectFilters(errorCard);
    };

    /** 切到瀑布列表后待执行的「其他调用错误」定位条件 */
    let pendingOtherErrorLocate: ErrorChildItem | null = null;
    /** 点击「其他调用错误」：切到瀑布列表后按子项条件定位对应的 Span */
    const handleOtherErrorClick = (item: ErrorChildItem) => {
      if (state.activePanel === 'timeline') {
        handleErrorChildClick(item);
        return;
      }
      pendingOtherErrorLocate = item;
      panelPreference.selectPanel('timeline');
    };
    /** 顶部分项点击统一入口：零值分项不可点击；模型执行错误切到 LLM 观测，其他调用错误切到瀑布列表 */
    const handleErrorItemClick = (item: {
      clickable: boolean;
      filter_key: string;
      filter_operator?: string;
      filter_value: number | string | string[];
      isTotal: boolean;
      name: string;
      type: string;
    }) => {
      if (!item.clickable) return;
      if (item.isTotal) {
        handleTotalErrorClick();
      } else if (item.type === 'llm_error') {
        handleLlmErrorClick(item);
      } else if (item.type === 'other_error') {
        handleOtherErrorClick(item);
      } else {
        handleErrorChildClick(item);
      }
    };
    /**
     * 错误分项渲染：总错误为展示态（红图标 + 深色）但可点击定位；模型执行错误整项即 hover 分布提示的触发区；
     * 零值分项置灰不可点。hover 分布仅在子项带有 distribution 时展示。
     */
    const renderErrorItem = (
      item: {
        clickable: boolean;
        count: number;
        distribution?: Record<string, number>;
        filter_key: string;
        filter_operator?: string;
        filter_value: number | string | string[];
        id: string;
        isTotal: boolean;
        name: string;
        type: string;
      },
      icon: string
    ) => {
      const content = [
        item.type === 'error' && icon ? (
          <span
            key='icon'
            class={`error-item-icon icon-monitor icon-${icon}`}
          />
        ) : undefined,
        <span
          key='name'
          class='error-item-name'
        >
          {item.name}
        </span>,
        <span
          key='count'
          class='error-item-count'
        >
          {item.count}
        </span>,
      ];
      if (item.distribution) {
        return (
          <Popover
            key={item.id}
            v-slots={{
              default: () => (
                <div
                  class={['error-item', { 'is-disabled': !item.clickable }]}
                  onClick={() => handleErrorItemClick(item)}
                >
                  {content}
                </div>
              ),
              content: () => (
                <div class='error-item-distribution'>
                  <div class='distribution-title'>{t('错误分布')}</div>
                  <div class='distribution-list'>
                    {LLM_EXECUTION_SPAN_TYPES.map(key => {
                      const count = item.distribution?.[key] ?? 0;
                      const label = key === 'AGENT' ? 'Agent' : key === 'LLM' ? t('模型') : t('工具');
                      return (
                        <div
                          key={key}
                          class={['distribution-item', { 'is-zero': !count }]}
                        >
                          <span class='distribution-label'>{label}</span>
                          <span class='distribution-count'>{count}</span>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ),
            }}
            placement='top'
            theme='light'
          />
        );
      }
      return (
        <div
          key={item.id}
          class={['error-item', { 'is-disabled': !item.clickable, 'is-total': item.isTotal }]}
          onClick={() => handleErrorItemClick(item)}
        >
          {content}
        </div>
      );
    };
    // 切换视图
    const handleTabChange = async (v: IPanelEnum) => {
      state.activePanel = v;
      state.filterSpanIds = [];
      state.filterSpanSubTitle = '';
      nextTick(() => {
        // 保证异步重新给过滤选项赋值
        if (v === 'statistics') {
          // 表格统计选项与其他tab视图不一致 重新从缓存中赋值
          store.updateTraceViewFilters(cacheFilterToolsValues.statistics);
        } else {
          // 时序图和火焰图需要过滤【耗时选项】
          const { waterFallAndTopo } = cacheFilterToolsValues;
          let newArr = ['flame', 'sequence'].includes(v)
            ? waterFallAndTopo.filter(val => val !== 'duration')
            : waterFallAndTopo;
          if (v !== 'timeline') {
            newArr = newArr.filter(val => val !== QUERY_TRACE_RELATION_APP);
          }
          store.updateTraceViewFilters(newArr);
        }
      });
      store.updateTraceViewFilterTab(v);
      if (traceDetailElem.value) (traceDetailElem.value as any).scrollTop = 0;
      handleResize();
      await cancelFilter();
      if (v === 'timeline' && pendingOtherErrorLocate) {
        const item = pendingOtherErrorLocate;
        pendingOtherErrorLocate = null;
        await nextTick();
        handleErrorChildClick(item);
      } else if (v !== 'timeline') {
        pendingOtherErrorLocate = null;
      }

      // TODO 目前只有拓扑图和表格统计存在对比 对比时禁用显示过滤
      if (state.isCompareView) {
        if (['topo', 'statistics', 'flame'].includes(v)) {
          setTimeout(() => {
            handleCompare(state.compareTraceID);
          }, 10);
        }
      }
    };
    // 取消过滤
    const cancelFilter = async () => {
      state.searchKeywords = [];
      state.selectClassifyFilters = {};
      await searchBarElem.value?.handleChange([]);
      clearSearch();
    };
    // 搜索结果选择下一个
    const nextResult = () => {
      const comps = curViewElem.value;
      comps?.nextResult();
    };
    // 搜索结果选择上一个
    const prevResult = () => {
      const comps = curViewElem.value;
      comps?.prevResult();
    };
    /**
     * 详情内左右方向键切换搜索结果，复用搜索栏左右按钮的处理逻辑
     * 仅监听当前详情容器（焦点在容器内才响应），避免多个详情实例同时响应
     */
    const handleResultNavigateKeydown = (e: KeyboardEvent) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      if (e.defaultPrevented || e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
      if ((e.target as HTMLElement)?.closest?.(ARROW_KEY_OWNER_SELECTOR)) return;
      const searchBar = searchBarElem.value;
      if (!searchBar?.canNavigate()) return;
      e.preventDefault();
      // 长按产生的重复事件不再推进，保证一次按键只切换一条
      if (e.repeat) return;
      if (e.key === 'ArrowLeft') {
        searchBar.handlePrevResult();
      } else {
        searchBar.handleNextResult();
      }
    };
    /** 点击详情内容时若焦点不在详情内（如被拖拽等阻止了默认聚焦），将焦点落回详情容器以便响应方向键 */
    const handleDetailClick = () => {
      const container = (traceDetailElem.value as any)?.$el as HTMLElement;
      if (!container?.focus) return;
      const activeElement = (container.getRootNode() as Document | ShadowRoot).activeElement;
      if (activeElement && container.contains(activeElement)) return;
      container.focus({ preventScroll: true });
    };
    // 清空搜索
    const clearSearch = () => {
      state.searchKeywords = [];
      state.selectClassifyFilters = {};
      state.matchedSpanIds = 0;
      const comps = curViewElem.value;
      if (state.activePanel === 'statistics') {
        searchBarElem.value?.handleChange([]);
        comps?.handleKeywordFilter(null);
      } else {
        comps?.clearSearch();
        if (state.activePanel === 'topo') {
          state.filterSpanIds = [];
          state.filterSpanSubTitle = '';
        }
      }
    };
    // 视图搜索
    const trackFilter = (val: string[]) => {
      filterKeywords.value = val;

      if (state.isClassifyFilter) {
        state.isClassifyFilter = false;
        return;
      }

      if (!val.length) {
        state.searchKeywords = [];
      }

      state.selectClassifyFilters = {};
      const comps = curViewElem.value;
      switch (state.activePanel) {
        case 'timeline':
          comps?.trackFilter(val);
          break;
        case 'topo':
          comps?.handleKeywordFilter(val);
          break;
        case 'statistics':
          {
            let filterDict: IFilterItem | null = null; // 统计内容搜索参数
            if (val.length) {
              filterDict = {
                type: 'keyword',
                value: val.toString(),
              };
            }
            comps?.handleKeywordFilter(filterDict);
          }
          break;
        default:
          break;
      }
    };
    // 根据窗口大小变化自适应视图高度
    const handleResize = () => {
      if (traceMainElem.value && (!isLoading.value || state.activePanel === 'llm')) {
        let containerHeight = document.querySelector('.trace-detail-wrapper')?.clientHeight as number; // 详情容器高度
        const { offsetTop, clientWidth } = traceMainElem.value as any; // 视图容器举例详情容器顶部高度
        const baseMessageRect = baseMessage.value?.getBoundingClientRect();
        if (containerHeight < VIEW_CONTAINER_MIN_HEIGHT) {
          // 浏览器窗口最小高度720情况下 详情容器的最小高度
          containerHeight = VIEW_CONTAINER_MIN_HEIGHT;
        }
        const toolRowHeight = TOOLS_ROW_HEIGHT;
        // 视图容器的最小高度
        let viewHeight = containerHeight - offsetTop - toolRowHeight - 12; // 12为padding大小
        if (state.activePanel === 'llm') {
          viewHeight += 50;
        }
        const viewWidth =
          showSpanList.value && !contentLoading.value && ['topo', 'sequence', 'flame'].includes(state.activePanel)
            ? `${clientWidth - spanListWidth.value}px`
            : '100%';
        const isHaveHeight = ['topo', 'statistics', 'flame', 'sequence', 'llm'].includes(state.activePanel);
        state.traceMainStyle = `width:${viewWidth};min-height: ${viewHeight}px${
          isHaveHeight ? `; height: ${viewHeight}px` : '; height: 100%'
        };padding-right:${showSpanList.value ? '0' : '40px'}`;
        if (baseMessageRect && baseMessageRect.height > 18) {
          // 基本信息是否换行 样式处理
          isbaseMessageWrap.value = true;
        } else {
          isbaseMessageWrap.value = false;
        }
        setTimeout(() => {
          setSpanListPosition();
        }, 10);
      }
    };
    // 监听滚动
    const handleScroll = (e: any) => {
      setSpanListPosition();
      const { offsetTop } = traceMainElem.value as any;
      isSticky.value = e.target.scrollTop >= offsetTop;
    };
    const updateMatchedSpanIds = (count: number) => {
      state.matchedSpanIds = count;
    };
    const updateEllipsisDirection = (val: DirectionType) => {
      store.updateEllipsisDirection(val);
    };
    // 获取两个数组差异元素
    const getArrDifference = (arr1: string[], arr2: string[]) => {
      return arr1.concat(arr2).filter((v, _i, arr) => {
        return arr.indexOf(v) === arr.lastIndexOf(v);
      });
    };
    // Span 类型过滤
    const handleSpanKindChange = async (val: string[]) => {
      // 耗时选项只影响视图元素变化 不需要重新请求接口数据
      if (getArrDifference(val, traceViewFilters.value)?.[0] === 'duration') {
        store.updateTraceViewFilters(val);
        return;
      }

      store.updateTraceViewFilters(val);
      if (state.activePanel === 'statistics') {
        cacheFilterToolsValues.statistics = val;
      } else {
        searchCancelFn();
        const selects = val.filter(item => item !== 'duration' && item !== QUERY_TRACE_RELATION_APP); // 排除 耗时、跨应用 选项
        const displays = ['source_category_opentelemetry'].concat(selects);
        const { trace_id: traceId } = traceData.value;
        contentLoading.value = true;
        if (state.activePanel === 'topo') handleResize();
        const params = {
          bk_biz_id: resolveBizId(),
          app_name: props.appName,
          trace_id: traceId,
          reduce_span_details: true,
          displays,
          enabled_time_alignment: enabledTimeAlignment.value,
        };
        clearCrossApp();
        if (state.activePanel === 'timeline') {
          params[QUERY_TRACE_RELATION_APP] = val.includes(QUERY_TRACE_RELATION_APP);
        }
        await traceDetail(params, {
          cancelToken: new CancelToken((c: any) => (searchCancelFn = c)),
        }).then(async data => {
          await store.setTraceData({ ...data, appName: props.appName, trace_id: traceId });
          contentLoading.value = false;
        });
        if (['flame', 'sequence'].includes(state.activePanel)) {
          cacheFilterToolsValues.sequenceAndFlame = val;
          // 由于 瀑布图/拓扑图 和 时序图/火焰图 的选项有重叠部分 需要做差异同步
          cacheFilterToolsValues.waterFallAndTopo = [
            ...cacheFilterToolsValues.waterFallAndTopo.filter(item => item === 'duration'),
            ...val,
          ];
        } else cacheFilterToolsValues.waterFallAndTopo = val;
      }
    };

    /**
     * @description: 判断checkbox是否禁用
     * @param kindId 类型ID
     * @returns { boolean }
     */
    const disabledSpanKindById = (kindId: string) => {
      if (kindId === SOURCE_CATEGORY_EBPF && !traceData.value?.ebpf_enabled) {
        return true;
      }
      return (
        (state.activePanel === 'statistics' &&
          traceViewFilters.value.length === 1 &&
          traceViewFilters.value.includes(kindId)) ||
        (state.activePanel === 'topo' &&
          [SOURCE_CATEGORY_EBPF, VIRTUAL_SPAN].includes(kindId) &&
          topoType.value === ETopoType.service)
      );
    };

    // 回到顶部操作
    const handleBackTop = () => {
      document.querySelector('.trace-detail-wrapper')?.scrollTo({ top: 0 });
    };
    /** 侧栏查看 span 详情 */
    const handleShowSpanDetails = (span: Span | string) => {
      if (typeTools.isString(span)) {
        const found = traceTree.value.spans.find(item => item.span_id === span);
        // 当前 Trace 瀑布图能命中则直接复用；关联 Trace 的 span 不在这棵树上，只传 stub 交给 SpanDetails 按 span_id 拉取
        const stub: Partial<Span> = { span_id: span as string };
        spanDetails.value = (found || stub) as Span;
      } else spanDetails.value = span as Span;
      showSpanDetails.value = true;
    };
    const handleShowLlmSpanDetails = (row: LlmSpanRowView) => {
      const span: Partial<Span> = {
        span_id: row.spanId,
        spanID: row.spanId,
        traceID: row.traceId,
        app_name: appName.value,
        bk_biz_id: resolvedBizId.value,
      };
      handleShowSpanDetails(span as Span);
    };
    /** 计算 span list 赋值的定位 */
    const setSpanListPosition = () => {
      const rect = viewTool.value?.getBoundingClientRect();
      const width = traceMainElem.value?.getBoundingClientRect()?.width;
      if (traceGraphResize.value && rect) {
        traceGraphResize.value.$el.style.top = `${rect.bottom}px`;
        traceGraphResize.value.$el.style.width = `${width}px`;
        traceGraphResize.value.$el.style.right = `${state.activePanel === 'topo' ? 16 : 20}px`;
      }
    };
    /** 时序图过滤 span */
    // biome-ignore lint/style/useDefaultParameterLast: <explanation>
    const handleSpanListFilter = (spanList: string[], subTitle = '', filterFunc: () => void) => {
      !spanList?.length && resetFilterListFunc?.();
      resetFilterListFunc = filterFunc;
      state.filterSpanIds = spanList;
      state.filterSpanSubTitle = subTitle;
      state.isCollapsefilter = true;
    };
    /** span list 面板拖拽 */
    const handleSpanListResizing = (width: number) => {
      spanListWidth.value = width;
      localSpanListWidth.value = width;
      handleResize();
    };
    /** 收起/展开 span list 面板 */
    const handleSpanListCollapseChange = (val: boolean) => {
      spanListWidth.value = val ? 0 : localSpanListWidth.value;
      handleResize();
    };
    const resizeObsever = () => {
      resizeObserver = new ResizeObserver(() => {
        handleResize();
      });
      // const elem = document.querySelector('.trace-detail-wrapper');
      const elem = traceDetailElem.value.$el;
      elem && resizeObserver.observe(elem);
    };

    watch(
      () => props.traceID,
      () => {
        clearCompareParams();
        clearCrossApp();
      }
    );

    watch(
      () => traceData.value,
      () => {
        cancelFilter();
        state.filterSpanIds = [];
        state.filterSpanSubTitle = '';
        clearCompareParams();
        nextTick(() => handleResize());
        compareSelect.value?.handleCancelCompare();
      }
    );

    watch(
      () => traceData.value.span_classify,
      val => {
        if (val && route.query?.incident_query) {
          const data = val.filter(f => f.type === 'error');
          // 只有从故障详情页跳转过来才会触发
          handleSelectFilters(data[0]);
        }
      },
      { deep: true }
    );

    onMounted(() => {
      handleResize();
      resizeObsever();
      document.querySelector('.trace-detail-wrapper')?.addEventListener('scroll', handleScroll);
      setSpanListPosition();
    });

    onBeforeUnmount(() => {
      const elem = document.querySelector('.trace-detail-wrapper');
      elem && resizeObserver.unobserve(elem);
      document.querySelector('.trace-detail-wrapper')?.addEventListener('scroll', handleScroll);
      nextTick(() => store.setTraceData({ ...DEFAULT_TRACE_DATA }));
      store.updateTraceViewFilters(['duration']);
    });
    const contentLoadingChange = (val: boolean) => {
      contentLoading.value = val;
      setSpanListPosition();
      handleResize();
    };
    /** 对比 */
    const handleCompare = (traceID: string) => {
      if (traceData.value.trace_id === traceID) {
        // 相同的traceID不对比
        Message({
          message: t('对比的TraceID相同'),
          theme: 'warning',
          width: 200,
        });
        return;
      }
      if (['topo', 'statistics'].includes(state.activePanel)) {
        const comps = curViewElem.value;
        comps.viewCompare(traceID);
        state.isCompareView = true;
      }
      state.filterSpanSubTitle = '';
      state.filterSpanIds = [];
      state.compareSpanList = [];
      state.compareTraceID = traceID;
    };
    /** 取消对比 */
    const handleCancelCompare = () => {
      if (['topo', 'statistics'].includes(state.activePanel)) {
        const comps = curViewElem.value;
        comps.viewCompare('');
      }
      clearCompareParams();
    };
    /** 更新对比 span list */
    const handleCompareSpanListChange = (list: Span[]) => {
      if (list.length) {
        updateCompareStatus(true);
        state.compareSpanList = list;
      } else {
        clearCompareParams();
        compareSelect.value.clearCompareTarget();
      }
    };
    /** 清空对比模式下相关配置参数 */
    const clearCompareParams = () => {
      updateCompareStatus(false);
      state.compareSpanList = [];
      state.compareTraceID = '';
    };

    /** 从非timeline视图切换Trace ID，过滤跨应用checkbox */
    const clearCrossApp = () => {
      if (
        state.activePanel !== 'timeline' &&
        cacheFilterToolsValues.waterFallAndTopo.includes(QUERY_TRACE_RELATION_APP)
      ) {
        cacheFilterToolsValues.waterFallAndTopo = cacheFilterToolsValues.waterFallAndTopo.filter(
          item => item !== QUERY_TRACE_RELATION_APP
        );
      }
    };
    /** 更新对比状态 */
    const updateCompareStatus = (isCompare = true) => {
      state.isCompareView = isCompare;
      isCompare && updateTemporaryCompareTrace(state.compareTraceID);
    };

    /**
     * @description 切换拓扑图类型
     * @param value
     */
    function handleTopoChangeType(value: ETopoType) {
      topoType.value = value;
      const viewFilters = traceViewFilters.value.filter(item => item !== 'duration');
      if (value === ETopoType.service) {
        // service 默认不展示耗时面板
        store.updateTraceViewFilters(viewFilters);
      } else {
        store.updateTraceViewFilters([...viewFilters, 'duration']);
        if (state.isCompareView) {
          setTimeout(() => {
            handleCompare(state.compareTraceID);
          }, 10);
        }
      }
      state.filterSpanIds = [];
      state.filterSpanSubTitle = '';
      cancelFilter();
      // 服务topo禁用 SOURCE_CATEGORY_EBPF, VIRTUAL_SPAN
      const traceViewFiltersV = [];
      if (topoType.value === ETopoType.service) {
        for (const v of traceViewFilters.value) {
          if (![SOURCE_CATEGORY_EBPF, VIRTUAL_SPAN].includes(v)) {
            traceViewFiltersV.push(v);
          }
        }
        handleSpanKindChange(traceViewFiltersV);
      }
    }

    /**
     * @description 选中了服务topo的节点或者边
     * @param _keys
     */
    async function handleServiceTopoClickItem(_keys) {
      await searchBarElem.value?.handleChange([]);
      clearSearch();
    }
    async function handleChangeEnableTimeALignment(v: boolean) {
      contentLoading.value = true;
      const { trace_id: traceId } = traceData.value;
      enabledTimeAlignment.value = v;
      const params = {
        bk_biz_id: resolveBizId(),
        app_name: props.appName,
        trace_id: traceId,
        reduce_span_details: true,
        enabled_time_alignment: enabledTimeAlignment.value,
      };
      const data = await traceDetail(params, {
        cancelToken: new CancelToken((c: any) => (searchCancelFn = c)),
      }).catch(() => false);
      data && (await store.setTraceData({ ...data, appName: props.appName, trace_id: traceId }));
      contentLoading.value = false;
    }

    // 日志检索快捷跳转
    const handleLogQuickJump = () => {
      if (!spanDetailQueryStore.queryData?.indexId && !spanDetailQueryStore.queryData?.unionList) return;
      const { indexId, unionList, start_time, end_time, addition, search_mode, keyword } =
        spanDetailQueryStore.queryData;
      const startMs = toUnixMilliseconds(start_time);
      const endMs = toUnixMilliseconds(end_time);
      let url = '';
      if (unionList) {
        url = `${window.bk_log_search_url}#/retrieve?bizId=${resolveBizId()}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}&unionList=${unionList}`;
      } else {
        url = `${window.bk_log_search_url}#/retrieve/${indexId}?bizId=${resolveBizId()}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}`;
      }
      window.open(url, '_blank');
    };

    // 跳转应用配置
    const handleConfigQuickJump = () => {
      const url = getAppLink(`#/apm/application/config/${props.appName}`);
      window.open(url, '_blank');
    };
    watch(panelPreference.panel, panel => {
      nextTick(() => {
        if (panelPreference.panel.value === panel) handleTabChange(panel as IPanelEnum);
      });
    });
    if (panelPreference.panel.value !== state.activePanel)
      state.activePanel = panelPreference.panel.value as IPanelEnum;
    return {
      ...toRefs(state),
      llmObservation,
      visibleTabPanels,
      pageLoading,
      traceInfoReady,
      isEmpty,
      handleShowLlmSpanDetails,
      isLoading,
      contentLoading,
      traceView,
      relationTopo,
      showCompareSelect,
      traceDetailElem,
      traceMainElem,
      statisticsElem,
      searchBarElem,
      exploreButtonName,
      handleSelectFilters,
      handleErrorItemClick,
      renderErrorItem,
      errorItemList,
      isClassifyClickable,
      handleTabChange: panelPreference.selectPanel,
      trackFilter,
      clearSearch,
      nextResult,
      prevResult,
      handleResultNavigateKeydown,
      handleDetailClick,
      traceData,
      traceTree,
      enabledTimeAlignment,
      updateMatchedSpanIds,
      isFullscreen,
      baseMessage,
      isbaseMessageWrap,
      serviceCount,
      spanDepth,
      ellipsisDirection,
      updateEllipsisDirection,
      traceViewFilters,
      handleSpanKindChange,
      isSticky,
      contentLoadingChange,
      handleBackTop,
      showSpanDetails,
      spanDetails,
      handleShowSpanDetails,
      filterToolList,
      viewTool,
      traceGraphResize,
      handleSpanListFilter,
      handleSpanListResizing,
      handleSpanListCollapseChange,
      showSpanList,
      diffPercentList,
      handleCompare,
      handleCancelCompare,
      compareSelect,
      handleCompareSpanListChange,
      filterKeywords,
      updateCompareStatus,
      topoType,
      handleTopoChangeType,
      handleServiceTopoClickItem,
      handleChangeEnableTimeALignment,
      disabledSpanKindById,
      handleLogQuickJump,
      handleConfigQuickJump,
      t,
    };
  },

  render() {
    const { trace_id: traceId, trace_info: traceInfo, span_classify: spanClassify } = this.traceData;
    const isStatisticsPanel = this.activePanel === 'statistics';
    if (this.isEmpty) {
      return (
        <div class='trace-detail-wrapper'>
          {!this.isInTable && (
            <TraceDetailHeader
              appName={this.appName}
              hasFullscreen={false}
              traceId={this.traceID || traceId}
            />
          )}
          <EmptyStatus
            showOperation={false}
            type='search-empty'
          />
        </div>
      );
    }

    return (
      <Loading
        ref='traceDetailElem'
        class={`trace-detail-wrapper is-fix ${this.isInTable ? 'is-table-detail' : ''} ${this.isSticky ? 'is-sticky' : ''}`}
        loading={this.pageLoading}
        zIndex={99999}
        // Loading 未声明 tabindex，以 attrs 透传到根节点，使详情容器可聚焦以响应方向键
        {...({ tabindex: -1 } as any)}
        onClick={this.handleDetailClick}
        onKeydown={this.handleResultNavigateKeydown}
      >
        {/* {this.isInTable && (
          <div
            class='fullscreen-btn toggle-full-screen'
            onClick={() => this.$emit('close')}
          >
            <div class='circle' />
            <span class='icon-monitor icon-mc-close icon-page-close' />
          </div>
        )} */}
        {!this.isInTable && (
          <TraceDetailHeader
            appName={this.appName}
            hasFullscreen={false}
            traceId={this.traceID || traceId}
          />
        )}

        <div
          ref='baseMessage'
          class={['base-message', { 'is-wrap': this.isbaseMessageWrap }]}
        >
          <div class='message-item'>
            <span>{this.t('产生时间')}</span>
            <span>{this.traceInfoReady ? (formatWithTimezone(traceInfo?.product_time) as string) : '--'}</span>
          </div>
          <div class='message-item'>
            <span>{this.t('总耗时')}</span>
            <span>{this.traceInfoReady ? formatDuration(traceInfo?.trace_duration) : '--'}</span>
            {traceInfo?.time_error && [
              this.enabledTimeAlignment ? (
                <span
                  key={1}
                  style='color: #699DF4; margin-left: 5px'
                  class='icon-monitor icon-mc-time'
                />
              ) : undefined,
              <Popover
                key={2}
                v-slots={{
                  default: () => <span class='icon-monitor icon-tips' />,
                  content: () => (
                    <div class='trace-duration-pop'>
                      <span style='color: #313238'>{this.t('时间校准')}</span>
                      <Switcher
                        modelValue={this.enabledTimeAlignment}
                        size='small'
                        theme='primary'
                        onChange={this.handleChangeEnableTimeALignment}
                      />
                      <span class='icon-monitor icon-hint' />
                      {this.t('开启时间校准，可同步服务所在时钟')}
                    </div>
                  ),
                }}
                placement='top'
                theme='light'
              />,
            ]}
          </div>
          <div class='message-item'>
            <span>{this.t('耗时分布')}</span>
            <span>
              {this.traceInfoReady
                ? `${formatDuration(traceInfo?.min_duration)} - ${formatDuration(traceInfo?.max_duration)}`
                : '--'}
            </span>
          </div>
          <div class='message-item'>
            <span>{this.t('服务数')}</span>
            <span>{this.serviceCount}</span>
          </div>
          <div class='message-item'>
            <span>{this.t('层级数')}</span>
            <span>{this.spanDepth}</span>
          </div>
          <div class='message-item'>
            <span>{this.t('span总数')}</span>
            <span>{this.traceTree?.spans?.length}</span>
          </div>
        </div>
        <div class='overview-content'>
          {spanClassify?.map((card, index) =>
            /* 错误卡片：始终展示「总错误」+ 各子项（children 为空时仅总错误），子项按接口数组顺序展开 */
            card.type === 'error' ? (
              <div
                key={index}
                class='error-classify-group'
              >
                {this.errorItemList.map((item, i) => [
                  i > 0 ? (
                    <span
                      key={`${item.id}-divider`}
                      class='error-divider'
                    />
                  ) : undefined,
                  this.renderErrorItem(item, card.icon),
                ])}
              </div>
            ) : (
              <div
                key={index}
                class={[
                  'item-card',
                  {
                    'is-service': card.type === 'service',
                    'is-disabled': !this.isClassifyClickable,
                    'is-selected':
                      this.selectClassifyFilters[card.filter_key] === card.filter_value &&
                      (this.selectClassifyFilters.app_name
                        ? this.selectClassifyFilters.app_name === card.app_name
                        : !card.app_name),
                  },
                ]}
                onClick={() => this.handleSelectFilters(card)}
              >
                {card.type === 'service' && (
                  <span
                    style={`background:${card.color}`}
                    class='service-mark'
                  />
                )}
                {}
                {card.type === 'service' ? (
                  card.icon ? (
                    <img
                      class='service-icon'
                      alt=''
                      src={card.icon}
                    />
                  ) : (
                    ''
                  )
                ) : (
                  <span class={`card-icon icon-monitor icon-${card.icon}`} />
                )}
                <span class='card-text'>{card.name}</span>
                {card.type !== 'max_duration' && <span class='card-count'>{card.count}</span>}
              </div>
            )
          )}
        </div>
        <div
          ref='traceMainElem'
          class={['trace-main', { 'is-height-auto': this.activePanel === 'timeline' }]}
        >
          <MonitorTab
            class='trace-main-tab'
            v-slots={{
              setting: () => {
                // 时序图暂不支持
                if (['timeline', 'topo', 'statistics', 'flame'].includes(this.activePanel)) {
                  return (
                    <div class='tab-setting'>
                      {this.showCompareSelect ? (
                        <CompareSelect
                          ref='compareSelect'
                          appName={this.appName}
                          targetTraceID={this.compareTraceID}
                          onCancel={this.handleCancelCompare}
                          onCompare={this.handleCompare}
                        />
                      ) : (
                        ''
                      )}
                      <SearchBar
                        ref='searchBarElem'
                        clearSearch={this.clearSearch}
                        limitClassify={!!Object.keys(this.selectClassifyFilters).length}
                        nextResult={this.nextResult}
                        prevResult={this.prevResult}
                        resultCount={this.matchedSpanIds}
                        showResultCount={this.activePanel !== 'statistics'}
                        trackFilter={val => this.trackFilter(val)}
                      />
                      {['timeline', 'flame'].includes(this.activePanel) ? (
                        <div class='ellipsis-direction'>
                          <Popover
                            content={'Head first'}
                            popoverDelay={[500, 0]}
                          >
                            <div
                              class={`item ${this.ellipsisDirection === 'ltr' ? 'active' : ''}`}
                              onClick={() => this.updateEllipsisDirection('ltr')}
                            >
                              <i class='icon-monitor icon-AB' />
                            </div>
                          </Popover>
                          <Popover
                            content={'Tail first'}
                            popoverDelay={[500, 0]}
                          >
                            <div
                              class={`item ${this.ellipsisDirection === 'rtl' ? 'active' : ''}`}
                              onClick={() => this.updateEllipsisDirection('rtl')}
                            >
                              <i class='icon-monitor icon-YZ' />
                            </div>
                          </Popover>
                        </div>
                      ) : (
                        ''
                      )}
                    </div>
                  );
                }
                if (this.exploreButtonName) {
                  return (
                    <div class='quick-jump-container'>
                      {this.activePanel === 'log' && (
                        <Button
                          class='quick-jump'
                          size='small'
                          theme='primary'
                          outline
                          text
                          onClick={this.handleConfigQuickJump}
                        >
                          {this.t('关联配置')}
                          <i class='icon-monitor icon-fenxiang' />
                        </Button>
                      )}
                      <Button
                        class='quick-jump'
                        size='small'
                        theme='primary'
                        outline
                        text
                        onClick={this.handleLogQuickJump}
                      >
                        {this.exploreButtonName}
                        <i class='icon-monitor icon-fenxiang' />
                      </Button>
                    </div>
                  );
                }
                return '';
              },
            }}
            active={this.activePanel}
            onTabChange={this.handleTabChange}
          >
            {this.visibleTabPanels.map(item => (
              <TabPanel
                key={item.id}
                v-slots={{
                  label: () => (
                    <span class='tab-label'>
                      <i class={`icon-monitor icon-${item.icon}`} />
                      {item.name}
                    </span>
                  ),
                }}
                label={item.name}
                name={item.id}
              />
            ))}
          </MonitorTab>
          {/* 工具栏 */}
          {!['log', 'llm'].includes(this.activePanel) && (
            <div
              ref='viewTool'
              class='view-tools'
            >
              {
                /** 拓扑图、火焰图在对比模式下不显示节点过滤选项 */
                <div
                  class={`span-kind-filters ${
                    ['topo', 'flame'].includes(this.activePanel) && this.isCompareView ? 'is-hidden' : ''
                  }`}
                >
                  <span class={`label ${isStatisticsPanel ? 'is-required' : ''}`}>
                    {`${isStatisticsPanel ? this.t('分组') : this.t('显示')}`}
                  </span>
                  :
                  <Checkbox.Group
                    class='span-kind-checkbox'
                    v-model={this.traceViewFilters}
                    onChange={this.handleSpanKindChange}
                  >
                    {this.filterToolList.map((kind, index) => (
                      <Checkbox
                        key={index}
                        disabled={this.disabledSpanKindById(kind.id)}
                        label={kind.id}
                        size='small'
                      >
                        {/* 增加特殊过滤类型说明 */}
                        <Popover
                          key={kind.id}
                          disabled={!kind.desc}
                          placement='top'
                          popoverDelay={[500, 50]}
                        >
                          {{
                            default: () => <span>{kind.label}</span>,
                            content: () => {
                              if (kind.id !== SOURCE_CATEGORY_EBPF) {
                                return kind.desc;
                              }
                              return this.traceData?.ebpf_enabled ? kind.desc : kind.disabledDesc;
                            },
                          }}
                        </Popover>
                      </Checkbox>
                    ))}
                  </Checkbox.Group>
                </div>
              }
              {['topo', 'flame'].includes(this.activePanel) && this.isCompareView && this.showCompareSelect ? (
                <div class='compare-legend'>
                  <span class='tag tag-new'>added</span>
                  <div class='percent-queue'>
                    {this.diffPercentList.map((item, index) => (
                      <span
                        key={index}
                        class={`percent-tag tag-${index + 1}`}
                      >
                        {item}
                      </span>
                    ))}
                  </div>
                  <span class='tag tag-removed'>removed</span>
                </div>
              ) : (
                ''
              )}
            </div>
          )}
          {this.traceTree && (
            <div
              style={this.traceMainStyle}
              class='tab-panel-content'
            >
              <Loading
                loading={this.activePanel !== 'llm' && this.contentLoading}
                zIndex={9999999}
              >
                {/* 瀑布图 */}
                {this.activePanel === 'timeline' && (
                  <TraceView
                    ref='traceView'
                    updateMatchedSpanIds={this.updateMatchedSpanIds}
                  />
                )}
                {/* 拓扑视图 */}
                {this.activePanel === 'topo' && (
                  <NodeTopo
                    key={traceInfo?.root_span_id || ''}
                    ref='relationTopo'
                    compareTraceID={this.compareTraceID}
                    type={this.topoType}
                    updateMatchedSpanIds={this.updateMatchedSpanIds}
                    onCompareSpanListChange={this.handleCompareSpanListChange}
                    onServiceTopoClickItem={keys => this.handleServiceTopoClickItem(keys)}
                    onShowSpanDetail={this.handleShowSpanDetails}
                    onSpanListChange={this.handleSpanListFilter}
                    onTypeChange={this.handleTopoChangeType}
                    onUpdate:loading={this.contentLoadingChange}
                  />
                )}
                {/* 统计视图 */}
                {this.activePanel === 'statistics' && (
                  <div class='statistics-container'>
                    <StatisticsTable
                      ref='statisticsElem'
                      appName={this.appName}
                      compareTraceID={this.compareTraceID}
                      traceId={this.traceID || traceId}
                      onClearKeyword={() => this.clearSearch()}
                      onUpdate:loading={this.contentLoadingChange}
                    />
                  </div>
                )}
                {/* 火焰图 */}
                {this.activePanel === 'flame' && (
                  <FlameGraphV2
                    appName={this.appName}
                    diffTraceId={this.compareTraceID}
                    filterKeywords={this.filterKeywords}
                    filters={this.traceViewFilters}
                    textDirection={this.ellipsisDirection}
                    traceId={this.traceID || traceId}
                    onDiffTraceSuccess={this.updateCompareStatus}
                    onShowSpanDetail={this.handleShowSpanDetails}
                    onUpdate:loading={this.contentLoadingChange}
                  />
                )}
                {this.activePanel === 'sequence' && (
                  <SequenceGraph
                    appName={this.appName}
                    filters={this.traceViewFilters}
                    traceId={this.traceID || traceId}
                    onShowSpanDetail={this.handleShowSpanDetails}
                    onSpanListChange={this.handleSpanListFilter}
                    onUpdate:loading={this.contentLoadingChange}
                  />
                )}
                {/* 日志视图 */}
                {this.activePanel === 'log' && <MonitorTraceLog />}
                {/* LLM 观测 */}
                {this.activePanel === 'llm' && (
                  <TraceLlmObservation
                    observation={this.llmObservation}
                    onShowSpanDetail={this.handleShowLlmSpanDetails}
                  />
                )}
              </Loading>
              <ResizeLayout
                key={this.activePanel}
                ref='traceGraphResize'
                class={`trace-graph-resize ${this.showSpanList && !this.contentLoading ? 'is-visibility' : ''}`}
                border={false}
                initialDivide={'350px'}
                placement='right'
                triggerWidth={12}
                collapsible
                immediate
                onCollapse-change={this.handleSpanListCollapseChange}
                onResizing={this.handleSpanListResizing}
              >
                {{
                  main: () => <div />,
                  aside: () => (
                    <TopoSpanList
                      compareSpanList={this.compareSpanList}
                      filterSpanIds={this.filterSpanIds}
                      isCompare={this.isCompareView}
                      subTitle={this.filterSpanSubTitle}
                      type={this.topoType}
                      onListChange={this.handleSpanListFilter}
                      onViewDetail={this.handleShowSpanDetails}
                    />
                  ),
                }}
              </ResizeLayout>
            </div>
          )}
        </div>
        {this.isSticky && (
          <div
            class='back-top'
            onClick={this.handleBackTop}
          >
            <i class='icon-monitor icon-back-up' />
          </div>
        )}
        <SpanDetails
          appName={this.appName}
          bizId={this.bizId}
          isFullscreen={this.isFullscreen}
          show={this.showSpanDetails}
          spanDetails={this.spanDetails as Span}
          onChangeSpan={this.handleShowSpanDetails}
          onShow={v => (this.showSpanDetails = v)}
        />
      </Loading>
    );
  },
});
