/* eslint-disable @typescript-eslint/naming-convention */
/** biome-ignore-all lint/suspicious/noExplicitAny: 兼容原始 Span 的动态属性及不同详情区块的数据结构。 */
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
  type PropType,
  type Ref,
  computed,
  ref as deepRef,
  defineComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  provide,
  reactive,
  shallowRef,
  watch,
} from 'vue';

import { Button, Exception, Loading, Message, Popover, Sideslider, Switcher, Tab } from 'bkui-vue';
import { EnlargeLine } from 'bkui-vue/lib/icon';
import dayjs from 'dayjs';
import { CancelToken } from 'monitor-api/cancel';
import { query as apmProfileQuery } from 'monitor-api/modules/apm_profile';
import { listLinks, spanDetail } from 'monitor-api/modules/apm_trace';
import { getSceneView } from 'monitor-api/modules/scene_view';
import { buildHostMonitorTarget, hostMonitorHash } from 'monitor-common/utils/host-monitor-url';
import { profilingExploreHash } from 'monitor-common/utils/profiling-url';
import { copyText, deepClone, random } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';
import VueJsonPretty from 'vue-json-pretty';

import ExceptionGuide, { type IGuideInfo } from '../../components/exception-guide/exception-guide';
import MonitorTab from '../../components/monitor-tab/monitor-tab';
import {
  hideSelectionDecoder,
  isSelectionDecoderTrigger,
  showSelectionDecoder,
} from '../../components/selection-decoder';
import transformTraceTree from '../../components/trace-view/model/transform-trace-data';
import { formatDate, formatDuration, formatTime } from '../../components/trace-view/utils/date';
import ProfilingFlameGraph from '../../plugins/charts/profiling-graph/profiling-flame-graph/flame-graph';
import FlexDashboardPanel from '../../plugins/components/flex-dashboard-panel';
import { useIsEnabledProfilingInject } from '../../plugins/hooks';
import { BookMarkModel } from '../../plugins/typings';
import EmptyEvent from '../../static/img/empty-event.svg';
import { SPAN_KIND_MAPS } from '../../store/constant';
import { useAppStore } from '../../store/modules/app';
import { useSpanDetailQueryStore } from '../../store/modules/span-detail-query';
import { useTraceStore } from '../../store/modules/trace';
import {
  type IInfo,
  type ISpanLinkItem,
  type IStageTimeItem,
  type IStageTimeItemContent,
  type ITagContent,
  type ITagsItem,
  EListItemType,
} from '../../typings/trace';
import { downFile } from '../../utils';
import { getAppLink, resolveStandaloneLink } from '../../utils/app-link';
import { toUnixMilliseconds } from '../../utils/date';
import { SPAN_KIND_MAPS as SPAN_KIND_MAPS_NEW } from '../trace-explore/components/trace-explore-table/constants';
import { safeParseJsonValueForWhere } from '../trace-explore/utils';
import {
  NESTED_SPAN_DETAILS_SLIDER_WIDTH,
  NESTED_SPAN_DETAILS_Z_INDEX_GAP,
  SPAN_DETAILS_SLIDER_WIDTH,
  SPAN_DETAILS_Z_INDEX,
  TRACE_SPAN_DETAIL_BASIC_INFO_EXPAND_KEY,
} from './constants';
// import AiBluekingIcon from '@/components/ai-blueking-icon/ai-blueking-icon';
import DashboardPanel from './dashboard-panel/dashboard-panel';
import K8sContainer from './k8s-container';
import LlmObservation from './llm-observation';
import ObservationSearch from './llm-observation/components/observation-search';
import { LLM_OPEN_SPAN_DETAIL_KEY } from './llm-observation/utils/open-span-detail';
import { formatSpanLinks } from './utils/format-span-links';

import type { Span } from '../../components/trace-view/typings';
import type { IFlameGraphData } from '../../plugins/charts/profiling-graph/profiling-flame-graph/types';

import './span-details.scss';
import 'vue-json-pretty/lib/styles.css';
const guideInfoData: Record<string, IGuideInfo> = {
  Event: {
    type: '',
    icon: EmptyEvent,
    title: window.i18n.t('当前无异常事件'),
    subTitle: window.i18n.t('异常事件获取来源\n1. events.attributes.exception_stacktrace 字段\n2. status.message 字段'),
    link: null,
  },
  // Log: {},
  // Host: {},
  // Process: {},
  // Container: {},
  // Index: {}
};

type SpanDetailResponseCache = {
  key: string;
  originData: null | Record<string, any>;
  span: Span;
};

type SpanLinksRequestParams = {
  requestAppName: string;
  requestSpanId: string;
  requestTraceId: string;
};

type SpanLinksResponse = Record<string, unknown>[] | { links?: Record<string, unknown>[] };

type TabName =
  | 'BasicInfo'
  | 'Container'
  | 'Event'
  | 'Host'
  | 'Index'
  | 'LlmObservation'
  | 'Log'
  | 'Process'
  | 'Profiling';

/** 不需要解码的属性名白名单 */
const UNDECODED_PROPERTY_NAMES_WHITELIST = ['net.peer.port', 'span_id', 'trace_id'];
const SpanDetails = defineComponent({
  name: 'SpanDetails',
  props: {
    show: { type: Boolean, default: false },
    isShowPrevNextButtons: { type: Boolean, default: false }, // 是否展示上一跳/下一跳
    withSideSlider: { type: Boolean, default: true }, // 详情信息在侧滑弹窗展示
    spanDetails: { type: Object as PropType<Span>, default: () => null },
    isFullscreen: { type: Boolean, default: false } /* 当前是否为全屏状态 */,
    isPageLoading: { type: Boolean, default: false },
    activeTab: { type: String, default: 'BasicInfo' },
    defaultExpand: { type: Boolean, default: false } /* 是否默认展开所有详情项 */,
    /** 跨业务场景优先使用的业务 ID（与 TraceDetail 对齐） */
    bizId: { type: [Number, String], default: undefined },
    /** 优先使用的应用名（与 TraceDetail 对齐） */
    appName: { type: String, default: undefined },
    /** 侧滑层级，从当前详情再开一层时累加 */
    zIndex: { type: Number, default: SPAN_DETAILS_Z_INDEX },
    /** 由当前 Span 详情再开出的嵌套层，宽度收窄以便与父层区分 */
    nested: { type: Boolean, default: false },
  },
  emits: ['show', 'prevNextClicked', 'changeSpan'],
  setup(props, { emit }) {
    const store = useTraceStore();
    /** 当前基础信息默认展开的项 */
    const basicInfoExpand = shallowRef([]);
    const spanDetailQueryStore = useSpanDetailQueryStore();
    const { t } = useI18n();
    /* 侧栏show */
    const localShow = shallowRef(false);
    /* 详情数据 */
    const tempInfo = {
      title: '',
      header: {
        title: '',
        timeTag: '',
        others: [],
      },
      list: [],
    };
    const info = reactive<IInfo>(deepClone(tempInfo));

    /** 切换显示原始数据 */
    const showOriginalData = shallowRef(false);

    /** 原始数据 */
    const originalData = deepRef<null | Record<string, any>>(null);

    /** TraceDetail 等上级注入的当前页面业务 / 应用上下文 */
    const injectedBizId = inject<Ref<number | string> | undefined>('bizId', undefined);
    const injectedAppName = inject<Ref<string> | undefined>('appName', undefined);
    const appStore = useAppStore();

    const viewAppName = computed(() => props.appName || injectedAppName?.value || store.traceData.appName || '');

    const viewBizId = computed(() => {
      const contextBizId =
        props.bizId ?? injectedBizId?.value ?? appStore.bizId ?? window.bk_biz_id ?? window.cc_biz_id;
      return contextBizId != null && contextBizId !== '' && !Number.isNaN(+contextBizId) ? +contextBizId : 0;
    });

    const loadedSpan = shallowRef<Span>(null);
    const spanDetailLoading = shallowRef(false);
    let spanDetailRequestKey = '';
    let spanDetailRequestSeq = 0;
    let spanDetailCancel: (() => void) | null = null;
    let spanDetailResponseCache: null | SpanDetailResponseCache = null;

    const detailSpan = computed<Span>(() => loadedSpan.value || props.spanDetails);

    /** 后端补充的标准 LLM Span，仅命中 LLM 语义层级的 Span 才有 */
    const llmDetail = computed(() => detailSpan.value?.llm_detail ?? null);

    function shouldLoadSpanDetail(span: Span): boolean {
      if (!span) return false;
      const sourceSpanId = span.span_id || span.spanID;
      if (!sourceSpanId) return false;
      // 首屏可省略详情字段；关联 Trace / 检索入口也可能只传入 span_id stub。
      const incomplete = (!span.operationName && !span.startTime) || !span.attributes?.length;
      const appMismatch = Boolean(span.app_name && viewAppName.value && span.app_name !== viewAppName.value);
      const bizMismatch =
        span.bk_biz_id != null &&
        span.bk_biz_id !== '' &&
        Boolean(viewBizId.value) &&
        String(span.bk_biz_id) !== String(viewBizId.value);
      return Boolean(span.llm_detail && !span.llm_detail.attributes) || incomplete || appMismatch || bizMismatch;
    }

    /** 详情及其所有 Tab 统一使用 Span 自带上下文，存量数据缺字段时回退页面上下文。 */
    const appName = computed(() => props.spanDetails?.app_name || viewAppName.value);

    const bizId = computed(() => {
      const spanBizId = props.spanDetails?.bk_biz_id;
      return spanBizId != null && spanBizId !== '' && !Number.isNaN(+spanBizId) ? +spanBizId : viewBizId.value;
    });

    const spanStatus = computed<{ alias: string; icon: string }>(() => {
      const statusMap = {
        0: { alias: t('未设置'), icon: 'warning' },
        1: { alias: t('正常'), icon: 'normal' },
        2: { alias: t('异常'), icon: 'failed' },
      };
      const status = detailSpan.value?.attributes?.find(item => item.query_key === 'status.code')?.query_value;
      return statusMap[status];
    });

    const fullscreen = shallowRef(false);

    const ellipsisDirection = computed(() => store.ellipsisDirection);

    const spans = computed(() => store.spanGroupTree);

    const profilingFlameGraph = shallowRef<IFlameGraphData>(null);

    /** 主机容器接口 */
    let hostAndContainerCancelToken = null;

    // const countOfInfo = ref<object | Record<TabName, number>>({});
    const enableProfiling = useIsEnabledProfilingInject();
    const activeTab = shallowRef<TabName>('BasicInfo');

    /** 主机和容器的自定义时间，不走右上角的时间选择器 */
    const customTimeProvider = computed(() => {
      if (activeTab.value === 'Container' || activeTab.value === 'Host' || activeTab.value === 'Log') {
        const diff = dayjs(spanEndTime.value).diff(dayjs(spanStartTime.value), 'millisecond');
        /**
         * 2025/2/12 容器，主机，日志 时间规则调整
           【如果 end_time - start_time 没超过 2 小时，即 span 跨度在 2 小时内】
           1.  如果 span 的 end_time 比当前一小时外，那么时间范围就是 span 的 start_time - 1h 到 span 的 end_time + 1h
           2.  如果 span 的 end_time 在当前一小时内，那么时间范围就是 span 的 start_time - 1h 到当前时间
           【如果 end_time - start_time 超过 2 小时】
           时间范围固定为：end_time - 2h ，  end_time
         */
        /** end_time - start_time 没超过 2 小时 */
        if (Math.abs(diff) <= 2 * 60 * 60 * 1000) {
          const diff2 = dayjs().diff(dayjs(spanEndTime.value), 'millisecond');
          // span 的 end_time 在当前一小时内
          if (Math.abs(diff2) <= 60 * 60 * 1000)
            return [
              dayjs(spanStartTime.value).subtract(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
              dayjs().format('YYYY-MM-DD HH:mm:ssZZ'),
            ];
          return [
            dayjs(spanStartTime.value).subtract(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
            dayjs(spanEndTime.value).add(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
          ];
        }
        return [
          dayjs(spanEndTime.value).subtract(2, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
          dayjs(spanEndTime.value).format('YYYY-MM-DD HH:mm:ssZZ'),
        ];
      }
      return [];
    });
    provide('customTimeProvider', customTimeProvider);

    const serviceNameProvider = shallowRef('');
    // 服务、应用 名在日志 tab 里能用到
    provide('serviceName', serviceNameProvider);
    provide('appName', appName);
    provide('bizId', bizId);

    // 用于关联日志跳转信息
    const traceId = shallowRef('');
    provide('traceId', traceId);
    const spanTime = shallowRef(0);
    const spanStartTime = shallowRef(0);
    const spanEndTime = shallowRef(0);
    const originSpanStartTime = shallowRef(0);
    provide('originSpanStartTime', originSpanStartTime);
    const originSpanEndTime = shallowRef(0);
    provide('originSpanEndTime', originSpanEndTime);

    const spanId = computed(() => props.spanDetails.span_id);
    provide('spanId', spanId);
    provide('spanDetailsZIndex', computed(() => props.zIndex));
    const nestedSpanDetails = shallowRef<Span | null>(null);
    const showNestedSpanDetails = shallowRef(false);
    const nestedSpanZIndex = computed(() => props.zIndex + NESTED_SPAN_DETAILS_Z_INDEX_GAP);
    const closeNestedSpanDetails = () => {
      showNestedSpanDetails.value = false;
      nestedSpanDetails.value = null;
    };
    const handleNestedSpanShow = (visible: boolean) => {
      showNestedSpanDetails.value = visible;
      if (!visible) nestedSpanDetails.value = null;
    };
    provide(LLM_OPEN_SPAN_DETAIL_KEY, (span: Partial<Span>) => {
      nestedSpanDetails.value = {
        ...span,
        traceID: span.traceID || traceId.value,
        app_name: span.app_name || appName.value,
        bk_biz_id: span.bk_biz_id ?? bizId.value,
      } as Span;
      showNestedSpanDetails.value = true;
    });
    // 用作 Event 栏的首行打开。
    let isInvokeOnceFlag = true;
    let spanLinksCancelToken: (() => void) | null = null;
    let spanLinksRequestKey = '';
    let spanLinksRequestSeq = 0;
    let spanLinksResponseKey = '';
    let spanLinksResponseLinks: Record<string, unknown>[] = [];

    const getSpanDetailExpandUserConfig = () => {
      const allExpandTypes = [
        EListItemType.tags,
        EListItemType.stageTime,
        EListItemType.resource,
        EListItemType.links,
        EListItemType.events,
      ];
      // 如果 defaultExpand 为 true，强制展开所有项
      if (props.defaultExpand) {
        basicInfoExpand.value = allExpandTypes;
        window.localStorage.setItem(TRACE_SPAN_DETAIL_BASIC_INFO_EXPAND_KEY, JSON.stringify(allExpandTypes));
        return;
      }
      // 缓存有值则取缓存，否则默认展开所有项
      const cachedExpand = window.localStorage.getItem(TRACE_SPAN_DETAIL_BASIC_INFO_EXPAND_KEY);
      basicInfoExpand.value = cachedExpand ? JSON.parse(cachedExpand) : allExpandTypes;
    };

    /** 获取 span 类型描述 */
    function getTypeText() {
      const { kind, source, ebpf_kind: ebpfKind, is_virtual: isVirtual } = detailSpan.value;
      if (isVirtual) return t('推断');
      if (source === 'ebpf') return ebpfKind;
      return SPAN_KIND_MAPS[kind];
    }

    function buildSpanLinksInfoItem(linkList: ISpanLinkItem[], isExpan?: boolean): IInfo['list'][number] {
      return {
        type: EListItemType.links,
        isExpan: isExpan ?? basicInfoExpand.value.includes(EListItemType.links),
        title: 'Links',
        [EListItemType.links]: {
          list: linkList,
        },
      };
    }

    function updateSpanLinksInfo(linkList: ISpanLinkItem[]): void {
      const linkInfoIndex = info.list.findIndex(item => item.type === EListItemType.links);
      if (!linkList.length) {
        if (linkInfoIndex > -1) info.list.splice(linkInfoIndex, 1);
        return;
      }

      const currentExpandStatus = linkInfoIndex > -1 ? info.list[linkInfoIndex].isExpan : undefined;
      const linkInfoItem = buildSpanLinksInfoItem(linkList, currentExpandStatus);
      if (linkInfoIndex > -1) {
        info.list.splice(linkInfoIndex, 1, linkInfoItem);
        return;
      }

      const eventInfoIndex = info.list.findIndex(item => item.type === EListItemType.events);
      info.list.splice(eventInfoIndex > -1 ? eventInfoIndex : info.list.length, 0, linkInfoItem);
    }

    function buildSpanLinksRequestKey(params: SpanLinksRequestParams): string {
      return JSON.stringify([params.requestAppName, params.requestTraceId, params.requestSpanId]);
    }

    function getSpanLinks(response: null | SpanLinksResponse): Record<string, unknown>[] {
      if (Array.isArray(response)) return response;
      if (Array.isArray(response?.links)) return response.links;
      return [];
    }

    function resetSpanLinksRequestState(): void {
      if (spanLinksCancelToken) {
        spanLinksCancelToken();
        spanLinksCancelToken = null;
      }
      spanLinksRequestKey = '';
      spanLinksRequestSeq += 1;
      spanLinksResponseKey = '';
      spanLinksResponseLinks = [];
    }

    async function loadSpanLinks(params: SpanLinksRequestParams): Promise<void> {
      const { requestAppName, requestSpanId, requestTraceId } = params;
      if (!requestAppName || !requestSpanId || !requestTraceId) return;

      const requestKey = buildSpanLinksRequestKey(params);
      if (requestKey === spanLinksResponseKey) {
        updateSpanLinksInfo(formatSpanLinks(spanLinksResponseLinks));
        return;
      }
      if (requestKey === spanLinksRequestKey) return;

      if (spanLinksCancelToken) {
        spanLinksCancelToken();
        spanLinksCancelToken = null;
      }
      spanLinksRequestKey = requestKey;
      const requestSeq = ++spanLinksRequestSeq;

      const response = await listLinks(
        {
          bk_biz_id: bizId.value,
          app_name: requestAppName,
          trace_id: requestTraceId,
          span_id: requestSpanId,
        },
        {
          cancelToken: new CancelToken((cancel: () => void) => {
            spanLinksCancelToken = cancel;
          }),
        }
      ).catch(() => null);
      if (
        requestSeq !== spanLinksRequestSeq ||
        requestKey !== spanLinksRequestKey ||
        !props.show ||
        props.spanDetails?.app_name !== requestAppName ||
        props.spanDetails?.span_id !== requestSpanId ||
        (props.spanDetails?.traceID || traceId.value) !== requestTraceId
      ) {
        return;
      }
      spanLinksCancelToken = null;
      if (!response) {
        spanLinksRequestKey = '';
        return;
      }

      spanLinksResponseKey = requestKey;
      spanLinksResponseLinks = getSpanLinks(response);
      updateSpanLinksInfo(formatSpanLinks(spanLinksResponseLinks));
    }

    async function loadSpanDetail(sourceSpan: Span): Promise<null | Record<string, any>> {
      const sourceBizId = sourceSpan.bk_biz_id ?? viewBizId.value;
      const sourceAppName = sourceSpan.app_name || viewAppName.value;
      const sourceSpanId = sourceSpan.span_id || sourceSpan.spanID;
      if (!sourceBizId || !sourceAppName || !sourceSpanId) {
        spanDetailRequestKey = '';
        spanDetailRequestSeq += 1;
        spanDetailLoading.value = false;
        return null;
      }

      const requestKey = JSON.stringify([sourceBizId, sourceAppName, sourceSpanId]);
      if (requestKey === spanDetailResponseCache?.key) {
        spanDetailCancel?.();
        spanDetailRequestSeq += 1;
        spanDetailRequestKey = '';
        spanDetailLoading.value = false;
        loadedSpan.value = {
          ...sourceSpan,
          ...spanDetailResponseCache.span,
        };
        return spanDetailResponseCache.originData;
      }
      if (requestKey === spanDetailRequestKey) return null;

      spanDetailCancel?.();
      spanDetailRequestKey = requestKey;
      const requestSeq = ++spanDetailRequestSeq;
      spanDetailLoading.value = true;
      const result = await spanDetail(
        { bk_biz_id: sourceBizId, app_name: sourceAppName, span_id: sourceSpanId },
        {
          cancelToken: new CancelToken((cancel: () => void) => {
            spanDetailCancel = cancel;
          }),
        }
      ).catch(() => null);

      if (requestSeq !== spanDetailRequestSeq) return null;

      spanDetailRequestKey = '';
      spanDetailLoading.value = false;
      const traceTree = result?.trace_tree;
      if (!traceTree?.spans?.length) return null;

      traceTree.traceID = traceTree.spans[0].traceID;
      const loadedDetailSpan = transformTraceTree(traceTree)?.spans?.[0];
      if (!loadedDetailSpan) return null;

      const originData = result.origin_data ?? null;
      spanDetailResponseCache = {
        key: requestKey,
        originData,
        span: loadedDetailSpan,
      };
      loadedSpan.value = {
        ...sourceSpan,
        ...loadedDetailSpan,
      };
      return originData;
    }

    async function prepareDetails(): Promise<void> {
      loadedSpan.value = null;
      const sourceSpan = props.spanDetails;
      if (!shouldLoadSpanDetail(sourceSpan)) {
        spanDetailRequestKey = '';
        spanDetailRequestSeq += 1;
        spanDetailLoading.value = false;
        getDetails();
        return;
      }

      const loadedOriginData = await loadSpanDetail(sourceSpan);
      if (!props.show || props.spanDetails !== sourceSpan || (!loadedOriginData && !loadedSpan.value)) return;
      getDetails(loadedOriginData);
    }

    /* 获取详情数据 */
    function getDetails(loadedOriginData?: null | Record<string, any>) {
      if (!detailSpan.value) return;
      const {
        span_id: originalSpanId,
        app_name: appName,
        service_name: serviceName,
        duration,
        startTime,
        operationName,
        attributes,
        events,
        process,
        source,
        stage_duration,
        resource: spanResource,
      } = detailSpan.value as any | Span;
      // 服务、应用 名在日志 tab 里能用到
      serviceNameProvider.value = serviceName;
      const originalDataList = [
        loadedOriginData,
        ...store.traceData.original_data,
        ...store.compareTraceOriginalData,
      ].filter(Boolean);
      // 根据span_id获取原始数据
      const curSpan = originalDataList.find((data: any) => data.span_id === originalSpanId);
      if (!curSpan) {
        resetSpanLinksRequestState();
        return;
      }
      spanStartTime.value = Math.floor(curSpan.start_time / 1000) || 0;
      spanEndTime.value = Math.floor(curSpan.end_time / 1000) || 0;
      spanTime.value = Number(curSpan.time || 0);
      originSpanStartTime.value = Math.floor(startTime / 1000);
      originSpanEndTime.value = Math.floor((startTime + duration) / 1000);
      if (curSpan) originalData.value = handleFormatJson(curSpan);
      const {
        kind,
        links,
        trace_id: originTraceId,
        resource,
        is_virtual: isVirtual,
      } = originalData.value as Record<string, any>;
      traceId.value = originTraceId;

      info.title = originalSpanId;
      const startTimeText = dayjs.tz(startTime / 1e3).format('YYYY-MM-DD HH:mm:ss.SSSZZ');
      /** 头部基本信息 */
      info.header = {
        title: operationName,
        timeTag: formatDuration(duration),
        others: [
          {
            label: t('服务'),
            content: (
              <span
                style='max-width: 168px'
                class='link'
                onClick={() => handleToServiceName(serviceName)}
              >
                <i class='icon-monitor icon-wangye' />
                <span>{serviceName}</span>
                <i class='icon-monitor icon-fenxiang' />
              </span>
            ),
            title: serviceName,
          },
          {
            label: t('应用'),
            content: (
              <span
                style='max-width: 168px'
                class='link'
                onClick={() => handleToAppName(appName)}
              >
                <span>{appName}</span>
                <i class='icon-monitor icon-fenxiang' />
              </span>
            ),
            title: appName,
          },
          // { label: '日志', content: logs.length ? '有日志' :  '无日志' },
          {
            label: t('开始时间'),
            content: startTimeText,
            title: startTimeText,
          },
          {
            label: t('来源'),
            content: source || '--',
            title: source || '',
          },
          {
            label: t('类型'),
            content: (
              <span class='content-detail-type'>
                {/* {!isVirtual && <i class={`icon-monitor icon-type icon-${getTypeIcon()}`} />} */}
                {!isVirtual && kind < 6 && (SPAN_KIND_MAPS_NEW[kind].prefixIcon as () => any)()}
                <span>{getTypeText()}</span>
              </span>
            ),
            title: SPAN_KIND_MAPS[kind],
          },
          {
            label: t('SDK 版本'),
            content: resource['telemetry.sdk.version'] || '--',
            title: resource['telemetry.sdk.version'] || '',
          },
          {
            label: t('所属 Trace'),
            content: (
              <span
                class='link'
                onClick={() => handleToTraceQuery(traceId.value)}
              >
                <span>{traceId.value}</span>
                <i class='icon-monitor icon-fenxiang' />
              </span>
            ),
            title: traceId.value,
          },
        ],
      };
      info.list = [];
      /** Tags 信息 */
      if (attributes?.length) {
        info.list.push({
          type: EListItemType.tags,
          isExpan: basicInfoExpand.value.includes(EListItemType.tags),
          title: 'Attributes',
          [EListItemType.tags]: {
            list:
              attributes.map(
                (item: { key: string; query_key: string; query_value: any; type: string; value: string }) => ({
                  label: item.key,
                  content: item.value === '' || item.value == null ? '--' : item.value,
                  type: item.type,
                  isFormat: false,
                  query_key: item.query_key,
                  query_value: item.query_value,
                })
              ) || [],
          },
        });
      }
      /** 阶段耗时信息 */
      if (stage_duration) {
        const active = stage_duration[stage_duration.target].type;
        info.list.push({
          type: EListItemType.stageTime,
          isExpan: basicInfoExpand.value.includes(EListItemType.stageTime),
          title: t('阶段耗时 (同步)'),
          [EListItemType.stageTime]: {
            active,
            list: [
              {
                id: stage_duration.left.type,
                label: stage_duration.left.label,
                error: stage_duration.left.error,
                errorMsg: stage_duration.left.error_message,
              },
              {
                id: stage_duration.right.type,
                label: stage_duration.right.label,
                error: stage_duration.right.error,
                errorMsg: stage_duration.right.error_message,
              },
            ],
            content: {
              [active]: [
                {
                  type: 'useTime',
                  useTime: {
                    tags: [
                      `send: ${formatDate(stage_duration.left.start_time)} ${formatTime(
                        stage_duration.left.start_time,
                        true
                      )}`,
                      `receive: ${formatDate(stage_duration.right.start_time)} ${formatTime(
                        stage_duration.right.start_time,
                        true
                      )}`,
                    ],
                    gap: {
                      type: 'toRight',
                      value: formatDuration(stage_duration.right.start_time - stage_duration.left.start_time),
                    },
                  },
                },
                {
                  type: 'gapTime',
                  gapTime: formatDuration(stage_duration.right.end_time - stage_duration.right.start_time),
                },
                {
                  type: 'useTime',
                  useTime: {
                    tags: [
                      `receive: ${formatDate(stage_duration.left.end_time)} ${formatTime(
                        stage_duration.left.end_time,
                        true
                      )}`,
                      `send: ${formatDate(stage_duration.right.end_time)} ${formatTime(
                        stage_duration.right.end_time,
                        true
                      )}`,
                    ],
                    gap: {
                      type: 'toLeft',
                      value: formatDuration(stage_duration.left.end_time - stage_duration.right.end_time),
                    },
                  },
                },
              ],
            },
          },
        });
      }
      const processTags = spanResource || process?.tags || [];
      /** process信息 */
      if (processTags.length) {
        info.list.push({
          type: EListItemType.resource,
          isExpan: basicInfoExpand.value.includes(EListItemType.resource),
          title: 'Resource',
          [EListItemType.resource]: {
            list:
              processTags.map((item: { key: any; query_key: string; query_value: any; type: string; value: any }) => ({
                label: item.key,
                content: item.value === '' || item.value == null ? '--' : item.value,
                type: item.type,
                isFormat: false,
                query_key: item.query_key,
                query_value: item.query_value,
              })) || [],
          },
        });
      }
      const linkList = formatSpanLinks(links);
      /** Links 信息 */
      updateSpanLinksInfo(linkList);
      loadSpanLinks({
        requestAppName: appName,
        requestSpanId: originalSpanId,
        requestTraceId: originTraceId,
      });
      /** Events信息 来源：status_message & events */
      if (events?.length) {
        const eventList = [];
        eventList.push(
          ...events
            .sort((a, b) => b.timestamp - a.timestamp)
            .map(
              (item: {
                attributes: { key: string; query_key?: string; query_value?: any; type: string; value: string }[];
                duration: number;
                name: any;
                timestamp: number;
              }) => ({
                isExpan: false,
                header: {
                  timestamp: item.timestamp,
                  date: `${formatDate(item.timestamp)} ${formatTime(item.timestamp)}`,
                  duration: formatDuration(item.duration),
                  name: item.name,
                },
                content: item.attributes.map(attribute => ({
                  label: attribute.key,
                  content: attribute.value === '' || attribute.value == null ? '--' : attribute.value,
                  type: attribute.type,
                  isFormat: false,
                  query_key: attribute?.query_key || '',
                  query_value: attribute?.query_value || '',
                })),
              })
            )
        );
        info.list.push({
          type: EListItemType.events,
          isExpan: basicInfoExpand.value.includes(EListItemType.events),
          title: 'Events',
          [EListItemType.events]: {
            list: eventList,
          },
        });
      }

      // // TODO：先统计事件的数量
      // info.list.forEach(item => {
      //   if (item.type === EListItemType.events) {
      //     countOfInfo.value = Object.assign({}, { Event: item?.Events?.list?.length || 0 });
      //   }
      // });
    }

    /** 递归检测符合json格式的字符串并转化 */
    function handleFormatJson(obj: unknown) {
      try {
        const newData: Record<string, unknown> = {};
        for (const [key, value] of Object.entries(JSON.parse(JSON.stringify(obj)))) {
          if (Object.prototype.toString.call(value) === '[object Object]') {
            newData[key] = handleFormatJson(value);
          } else if (Object.prototype.toString.call(value) === '[object Array]') {
            newData[key] = (value as unknown[]).map(item => {
              if (!item || typeof item !== 'object') {
                return item;
              }
              return handleFormatJson(item);
            });
          } else if (typeof value === 'string' && isJson(value)) {
            newData[key] = handleFormatJson(JSON.parse(value));
          } else {
            newData[key] = value;
          }
        }
        return newData;
      } catch {
        return obj;
      }
    }

    /* 关闭侧栏 */
    const handleHiddenChange = () => {
      hideSelectionDecoder();
      localShow.value = false;
      emit('show', localShow.value);
    };

    /** 划选或双击选中 .right 区域文本后弹出复制 / 自动解码，纯单击忽略 */
    const handleRightTextSelect = (event: MouseEvent) => {
      const selection = window.getSelection();
      const text = selection?.toString() ?? '';
      if (!selection || !text.trim()) {
        hideSelectionDecoder();
        return;
      }

      if (!isSelectionDecoderTrigger(event)) {
        return;
      }

      if (!event.currentTarget) {
        return;
      }

      showSelectionDecoder(text, event);
    };

    /* 上一跳/下一跳 */
    const handlePrevNextClick = val => {
      handleActiveTabChange();
      emit('prevNextClicked', val);
    };

    /* 展开收起 */
    const handleExpanChange = (isExpan: boolean, index: number) => {
      info.list[index].isExpan = !isExpan;
      window.localStorage.setItem(
        TRACE_SPAN_DETAIL_BASIC_INFO_EXPAND_KEY,
        JSON.stringify(info.list.filter(item => item.isExpan).map(item => item.type))
      );
    };

    const handleSmallExpanChange = (isExpan: boolean, index: number, childIndex: number) => {
      const item = info.list[index];
      if (item.type === EListItemType.links) {
        item[EListItemType.links].list[childIndex].isExpan = !isExpan;
        return;
      }
      if (item.type === EListItemType.events) {
        item[EListItemType.events].list[childIndex].isExpan = !isExpan;
      }
    };

    /** 添加查询语句查询 */
    const handleKvQuery = (content: ITagContent) => {
      const where = encodeURIComponent(
        JSON.stringify([
          {
            key: content.query_key,
            operator: 'equal',
            value: safeParseJsonValueForWhere(content.query_value),
          },
        ])
      );
      const url = getAppLink(`#/trace/home?app_name=${appName.value}&sceneMode=span&where=${where}&filterMode=ui`);
      window.open(url, '_blank');
    };

    /* 复制kv行展示的原始值，检索条件由同行的检索按钮负责 */
    const handleCopy = (content: ITagContent) => {
      copyText(
        content.content ?? '',
        (msg: string) => {
          Message({
            message: msg,
            theme: 'error',
          });
          return;
        },
        props.isFullscreen ? '.trace-table-main' : ''
      );
      Message({
        theme: 'success',
        message: t('复制成功'),
        width: 200,
      });
    };

    /* event 错误链接 */
    function handleEventErrLink() {
      const { app_name: appName } = props.spanDetails;
      const hash = `#/apm/application?filter-app_name=${appName}&method=AVG&interval=auto&dashboardId=error&from=now-1h&to=now&refreshInterval=-1`;
      window.open(getAppLink(hash), '_blank');
    }

    /* 跳转到服务 */
    function handleToServiceName(serviceName: string) {
      const { app_name: appName } = props.spanDetails;
      const hash = `#/apm/service?filter-service_name=${serviceName}&filter-app_name=${appName}&method=AVG&interval=auto&from=now-1h&to=now&refreshInterval=-1`;
      window.open(getAppLink(hash), '_blank');
    }

    /** 跳转到应用 */
    function handleToAppName(appName?: string) {
      const hash = `#/apm/application?filter-app_name=${appName}`;
      window.open(getAppLink(hash), '_blank');
    }

    /** 跳转traceId精确查询 */
    function handleToTraceQuery(traceId: string) {
      const hash = `#/trace/home?app_name=${appName.value}&sceneMode=trace&trace_id=${traceId}`;
      window.open(getAppLink(hash), '_blank');
    }

    /** 切换原始数据 */
    function handleOriginalDataChange(val: boolean) {
      showOriginalData.value = val;
    }

    function handleFullScreen(status = false) {
      fullscreen.value = status;
    }

    // 复制操作
    function handleTitleCopy(content: string) {
      let text = '';
      const { spanID } = props.spanDetails;
      switch (content) {
        case 'text': {
          text = spanID;
          break;
        }
        case 'original': {
          text = JSON.stringify(originalData.value);
          break;
        }
        default: {
          // 检索页按 span_id 条件定位；它默认只查近 1 小时，链接需带上覆盖该 Span 的时间范围
          const query = new URLSearchParams({
            app_name: appName.value,
            sceneMode: 'span',
            filterMode: 'ui',
            where: JSON.stringify([{ key: 'span_id', operator: 'equal', value: [spanID] }]),
            start_time: dayjs(spanStartTime.value).subtract(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
            end_time: dayjs(spanEndTime.value).add(1, 'hour').format('YYYY-MM-DD HH:mm:ssZZ'),
          });
          text = getAppLink(`#/trace/home?${query}`, { withTimeRange: false });
          break;
        }
      }
      copyText(text, (msg: string) => {
        Message({
          message: msg,
          theme: 'error',
        });
        return;
      });
      Message({
        message: window.i18n.t('复制成功'),
        width: 200,
        theme: 'success',
      });
    }

    async function getFlameGraphData() {
      const { start_time, end_time } = getProfilingTimeRange();
      const data: { flame_data?: IFlameGraphData } = await apmProfileQuery(
        {
          bk_biz_id: bizId.value,
          app_name: appName.value,
          service_name: serviceNameProvider.value,
          start: start_time,
          end: end_time,
          profile_id: originalData.value.span_id,
          diagram_types: ['flamegraph'],
        },
        {
          needCancel: true,
        }
      ).catch(() => null);
      profilingFlameGraph.value = data?.flame_data || [];
    }

    /* 折叠 */
    const expandItem = (
      isExpand: boolean,
      title: string | undefined,
      content: any,
      subTitle: any = '',
      expanChange: (v: boolean) => void
    ) => (
      <div class='expan-item'>
        <div
          class='expan-item-head'
          onClick={() => expanChange(isExpand)}
        >
          <span class={['icon-monitor icon-mc-arrow-down', { active: isExpand }]} />
          <span class='expan-item-title'>{title}</span>
          {subTitle || undefined}
        </div>
        <div class={['expan-item-content', { active: isExpand }]}>{content}</div>
      </div>
    );

    /* 折叠(small) */
    const expanItemSmall = (
      isExpan: boolean,
      title: string,
      content: any,
      subTitle: any = '',
      expanChange: (v: boolean) => void
    ) => (
      <div class='expan-item-small'>
        <div
          class={['expan-item-small-head', 'grey']}
          onClick={() => expanChange(isExpan)}
        >
          <span class={['icon-monitor icon-arrow-down', { active: isExpan }]} />
          <span
            class='title'
            title={title}
          >
            {title}
          </span>
          {subTitle || undefined}
        </div>
        <div class={['expan-item-small-content', { active: isExpan }]}>{content}</div>
      </div>
    );

    /** 判断是否符合Json格式 */
    const isJson = (str?: string) => {
      if (typeof str === 'string') {
        try {
          return typeof JSON.parse(str) === 'object';
        } catch {
          return false;
        }
      }

      return false;
    };

    const formatContent = (content?: number | string, isFormat?: boolean) => {
      if ((typeof content === 'number' && content.toString().length < 10) || typeof content === 'undefined')
        return content;
      if (!isJson(content?.toString())) {
        return typeof content === 'string' ? content : JSON.stringify(content);
      }
      const data = JSON.parse(content?.toString() || '');
      return isFormat ? <VueJsonPretty data={handleFormatJson(data)} /> : content;
    };

    /** 导出原始数据 json */
    const handleExportOriginData = () => {
      if (originalData.value) {
        const jsonString = JSON.stringify(originalData.value, null, 4);
        const blob = new Blob([jsonString], { type: 'application/json' });
        const fileUrl = URL.createObjectURL(blob);
        downFile(fileUrl, `${originalData.value.span_id}.json`);
      }
    };

    /* kv 结构数据展示 */
    const tagsTemplate = (data: ITagsItem['list']) => {
      data.sort(({ label: labelA }, { label: labelB }) => {
        return labelA.toUpperCase() >= labelB.toUpperCase() ? 1 : -1;
      });
      return (
        <div class='tags-template'>
          {data.map((item, index) => (
            <div
              key={item.label}
              class={['tags-row', { grey: !(index % 2) }]}
            >
              <span class='left'>
                <span
                  class='left-title'
                  v-overflow-tips
                >
                  {item.label}
                </span>
                <div class='operator'>
                  <EnlargeLine
                    class='icon-add-query'
                    v-bk-tooltips={{
                      content: t('检索'),
                    }}
                    onClick={() => handleKvQuery(item)}
                  />
                  <span
                    class='icon-monitor icon-mc-copy'
                    v-bk-tooltips={{
                      content: t('复制'),
                    }}
                    onClick={() => handleCopy(item)}
                  />
                </div>
              </span>
              {item.type === 'error' ? (
                <div
                  class='right'
                  onMouseup={handleRightTextSelect}
                >
                  <span class='error-text'>{formatContent(item.content, item.isFormat)}</span>
                  <span class='icon-monitor icon-mind-fill' />
                </div>
              ) : (
                <div
                  class='right'
                  onMouseup={handleRightTextSelect}
                >
                  {UNDECODED_PROPERTY_NAMES_WHITELIST.includes(item.label)
                    ? item.content
                    : formatContent(item.content, item.isFormat)}
                </div>
              )}
              {isJson(item.content) && (
                <Button
                  class='format-button'
                  outline={!item.isFormat}
                  size='small'
                  theme='primary'
                  onClick={() => {
                    item.isFormat = !item.isFormat;
                  }}
                >
                  <i class='icon-monitor icon-code' />
                  {t('格式化')}
                </Button>
              )}
            </div>
          ))}
        </div>
      );
    };

    /* 阶段耗时 */
    const stageTimeTemplate = (active: string, list: IStageTimeItem['list'], content: IStageTimeItemContent[]) => (
      <div class='stage-time'>
        <div class='stage-time-list'>
          {list.map(item => (
            <Popover
              key={item.id}
              content={item.errorMsg}
              disabled={!item.error || !item.errorMsg}
              placement={'left'}
            >
              <div class={['list-item', { active: active === item.id }]}>
                <span class='title'>{item.id}</span>
                <div class='content'>
                  {item.error ? (
                    <span class='err-point'>
                      <span class='red-point' />
                    </span>
                  ) : undefined}
                  {item.label}
                </div>
              </div>
            </Popover>
          ))}
        </div>
        <div class='stage-time-content'>
          {content.map(item => {
            if (item.type === 'useTime') {
              const times = item[item.type] as any;
              return (
                <div
                  key={times.gap.type}
                  class='use-time'
                >
                  <span class='left'>{times.tags[0]}</span>
                  <span class='center'>
                    {times.gap.type === 'toLeft'
                      ? [
                          <span
                            key={1}
                            class='to-left'
                          />,
                          <span
                            key={2}
                            class='center-text'
                          >
                            {times.gap.value}
                          </span>,
                          <span
                            key={3}
                            class='line'
                          />,
                        ]
                      : [
                          <span
                            key={1}
                            class='line'
                          />,
                          <span
                            key={2}
                            class='center-text'
                          >
                            {times.gap.value}
                          </span>,
                          <span
                            key={3}
                            class='to-right'
                          />,
                        ]}
                  </span>
                  <span class='right'>{times.tags[1]}</span>
                </div>
              );
            }
            if (item.type === 'gapTime') {
              return (
                <div
                  key={item.type}
                  class='gap-time'
                >
                  <div class='top' />
                  <div class='center'>{item[item.type]}</div>
                  <div class='bottom' />
                </div>
              );
            }
            return undefined;
          })}
        </div>
      </div>
    );

    const tabList = computed(() => [
      ...(llmDetail.value
        ? // LLM Span 以观测数据为主，排在基础信息之前
          [
            {
              label: t('LLM 观测'),
              name: 'LlmObservation',
            },
          ]
        : []),
      {
        label: t('基础信息'),
        name: 'BasicInfo',
      },
      // {
      //   label: t('事件'),
      //   name: 'Event',
      // },
      {
        label: t('日志'),
        name: 'Log',
      },
      {
        label: t('主机'),
        name: 'Host',
      },
      {
        label: t('容器'),
        name: 'Container',
      },
      // 20230525 这期暂时不需要
      // {
      //   label: t('进程'),
      //   name: 'Process'
      // },
      // {
      //   label: t('容器'),
      //   name: 'Container'
      // },
      // {
      //   label: t('指标'),
      //   name: 'Index'
      // }
      ...(window.enable_apm_profiling
        ? [
            {
              label: t('性能分析'),
              name: 'Profiling',
            },
          ]
        : []),
    ]);

    // 快捷跳转文案
    const exploreButtonName = computed(() => {
      switch (activeTab.value) {
        case 'Container':
          return spanDetailQueryStore.queryData?.pod_name ? t('容器监控') : '';
        case 'Host':
          return spanDetailQueryStore.queryData?.bk_host_id ? t('主机监控') : '';
        case 'Log':
          return spanDetailQueryStore.queryData?.indexId || spanDetailQueryStore.queryData.unionList
            ? t('更多日志')
            : '';
        case 'Profiling':
          return spanId.value ? t('Profiling检索') : '';
      }
      return '';
    });

    /** LLM 观测 Tab 页内搜索：状态放在详情侧，避免切 Span 后子树重建丢词 */
    const llmSearchKeyword = shallowRef('');
    const llmSearchActiveIndex = shallowRef(0);
    const llmSearchMatchCount = shallowRef(0);
    /** 第一层 Tab 已吸顶（header 滚出后）才与第二层拉开 4px，默认贴紧内容 */
    const infoTabStuck = shallowRef(false);
    let unbindInfoTabSticky: (() => void) | undefined;
    // 嵌套详情是独立实例，同一份 class 在文档里会有多份，必须按实例自身节点定位，
    // 否则内层重置滚动时会命中外层内容节点，把外层列表滚回顶部
    const contentRef = shallowRef<HTMLElement>();
    const setContentRef = (el: unknown) => {
      contentRef.value = el instanceof HTMLElement ? el : undefined;
    };

    const syncInfoTabStuck = () => {
      const content = contentRef.value;
      const header = content?.querySelector('.details-header') as HTMLElement | undefined;
      if (!content || !header) {
        infoTabStuck.value = false;
        return;
      }
      const scroller = (content.closest('.bk-modal-content') as HTMLElement | null) || content;
      infoTabStuck.value = header.getBoundingClientRect().bottom <= scroller.getBoundingClientRect().top + 1;
    };

    const bindInfoTabSticky = () => {
      unbindInfoTabSticky?.();
      const content = contentRef.value;
      const scroller = (content?.closest('.bk-modal-content') as HTMLElement | null) || content;
      if (!scroller) return;
      scroller.addEventListener('scroll', syncInfoTabStuck, { passive: true });
      syncInfoTabStuck();
      unbindInfoTabSticky = () => {
        scroller.removeEventListener('scroll', syncInfoTabStuck);
        unbindInfoTabSticky = undefined;
      };
    };

    /** LLM 观测外滚吸顶后切走，父级高度收回但祖先 scrollTop 仍在，整栏会被顶出视口 */
    const resetInfoTabScroll = () => {
      let el: HTMLElement | null = contentRef.value ?? null;
      while (el && el !== document.body) {
        if (el.scrollTop) {
          el.scrollTop = 0;
        }
        el = el.parentElement;
      }
      infoTabStuck.value = false;
    };

    const resetLlmSearch = () => {
      llmSearchKeyword.value = '';
      llmSearchActiveIndex.value = 0;
      llmSearchMatchCount.value = 0;
    };

    const handleLlmSearchKeyword = (value: string) => {
      llmSearchKeyword.value = value;
      // 换词后 hits 重算，序号从第一条重新数
      llmSearchActiveIndex.value = 0;
    };

    const handleLlmSearchStep = (step: number) => {
      const total = llmSearchMatchCount.value;
      if (!total) return;
      llmSearchActiveIndex.value = (llmSearchActiveIndex.value + step + total) % total;
    };

    const handleLlmSearchMatchCount = (count: number) => {
      llmSearchMatchCount.value = count;
      if (count > 0 && llmSearchActiveIndex.value >= count) {
        llmSearchActiveIndex.value = count - 1;
      }
    };

    const handleLlmSearchActiveIndex = (index: number) => {
      if (index < 0) return;
      llmSearchActiveIndex.value = index;
    };

    watch(
      () => [props.show, props.spanDetails?.span_id],
      () => {
        resetLlmSearch();
      }
    );

    const sceneData = deepRef<BookMarkModel>({});
    const isSingleChart = computed<boolean>(() => {
      return (
        sceneData.value?.panelCount < 2 &&
        sceneData.value?.panels?.some(item => item.type !== 'graph') &&
        sceneData.value.panels.length < 2 &&
        (sceneData.value.panels?.[0].type === 'row'
          ? sceneData.value.panels[0]?.panels?.some(item => item.type !== 'graph')
          : true)
      );
    });
    // 第一个span禁用上一跳
    const isDisabledPre = computed(
      () => spans.value.findIndex(span => span.span_id === props.spanDetails?.span_id) === 0
    );
    // 最后一个span禁用下一跳
    const isDisabledNext = computed(
      () => spans.value.findIndex(span => span.span_id === props.spanDetails?.span_id) === spans.value.length - 1
    );
    const isTabPanelLoading = shallowRef(false);
    const handleActiveTabChange = async () => {
      isTabPanelLoading.value = true;
      if (hostAndContainerCancelToken) {
        hostAndContainerCancelToken?.();
        hostAndContainerCancelToken = null;
      }
      if (activeTab.value === 'Log') {
        const result = await getSceneView({
          scene_id: 'apm_trace',
          id: activeTab.value.toLowerCase(),
          bk_biz_id: bizId.value,
          apm_app_name: appName.value,
          apm_service_name: props.spanDetails.service_name || serviceNameProvider.value,
          apm_span_id: props.spanDetails.span_id,
          apm_trace_id: traceId.value || props.spanDetails.traceID,
        }).catch(console.log);
        if (result?.overview_panels?.length) {
          result.overview_panels[0] = {
            ...result.overview_panels[0],
            type: 'monitor-trace-log',
          };
          result.overview_panels[0].options = {
            ...result.overview_panels[0].options,
            related_log_chart: {
              defaultKeyword: traceId.value || '',
            },
          };
        }
        sceneData.value = new BookMarkModel(result);
      }
      if (activeTab.value === 'Host') {
        const result = await getSceneView(
          {
            scene_id: 'apm_trace',
            id: 'host',
            bk_biz_id: bizId.value,
            apm_app_name: appName.value,
            apm_service_name: props.spanDetails.service_name,
            apm_span_id: props.spanDetails.span_id,
          },
          {
            cancelToken: new CancelToken(cb => {
              hostAndContainerCancelToken = cb;
            }),
          }
        ).catch(() => null);
        sceneData.value = new BookMarkModel(result);
      }
      if (activeTab.value === 'Container') {
        const startTime = dayjs(spanTime.value).unix() - 60 * 60;
        let endTime = dayjs(spanTime.value).unix() + 30 * 60;
        const curUnix = dayjs().unix();
        endTime = endTime > curUnix ? curUnix : endTime;
        const result = await getSceneView(
          {
            scene_id: 'apm_trace',
            id: 'container',
            bk_biz_id: bizId.value,
            apm_app_name: appName.value,
            apm_service_name: props.spanDetails.service_name,
            apm_span_id: props.spanDetails.span_id,
            start_time: startTime,
            end_time: endTime,
          },
          {
            cancelToken: new CancelToken(cb => {
              hostAndContainerCancelToken = cb;
            }),
          }
        ).catch(() => null);
        sceneData.value = new BookMarkModel(result);
      }
      if (activeTab.value === 'Profiling' && enableProfiling.value) {
        await getFlameGraphData();
      }
      // 统一收口：基础信息、LLM 观测这类无需取数的页签也要清掉开头置上的 loading，
      // 否则它会一直留着，被下一个走 loading 的页签继承
      isTabPanelLoading.value = false;
    };
    const getProfilingTimeRange = () => {
      const halfHour = 18 * 10 ** 8;
      return {
        start_time: originalData.value?.start_time - halfHour,
        end_time: originalData.value?.start_time + halfHour,
      };
    };
    // 快捷跳转
    const handleQuickJump = () => {
      switch (activeTab.value) {
        case 'Log': {
          if (!spanDetailQueryStore.queryData?.indexId && !spanDetailQueryStore.queryData?.unionList) return;
          const { indexId, unionList, start_time, end_time, addition, search_mode, keyword } =
            spanDetailQueryStore.queryData;
          const startMs = toUnixMilliseconds(start_time);
          const endMs = toUnixMilliseconds(end_time);
          let url = '';
          if (unionList) {
            url = `${window.bk_log_search_url}#/retrieve?bizId=${bizId.value}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}&unionList=${unionList}`;
          } else {
            url = `${window.bk_log_search_url}#/retrieve/${indexId}?bizId=${bizId.value}&search_mode=${search_mode}&keyword=${keyword}&start_time=${startMs}&end_time=${endMs}&addition=${addition || ''}`;
          }
          window.open(url, '_blank');
          return;
        }
        case 'Host': {
          if (!spanDetailQueryStore.queryData?.bk_host_id) return;
          const hostTarget = buildHostMonitorTarget({ bkHostId: String(spanDetailQueryStore.queryData.bk_host_id) });
          window.open(resolveStandaloneLink(hostMonitorHash(hostTarget)), '_blank');
          return;
        }
        case 'Container': {
          if (!spanDetailQueryStore.queryData?.pod_name) return;
          const { pod_name, bcs_cluster_id, namespace } = spanDetailQueryStore.queryData;
          const hash = `#/k8s-new/?sceneId=kubernetes&cluster=${bcs_cluster_id}&filterBy=${encodeURIComponent(JSON.stringify({ namespace: [namespace], pod: [pod_name] }))}&groupBy=${encodeURIComponent(JSON.stringify(['namespace', 'pod']))}`;
          window.open(resolveStandaloneLink(hash));
          return;
        }
        case 'Profiling': {
          const { app_name, service_name, span_id } = props.spanDetails;
          if (!span_id) return;
          const { start_time, end_time } = getProfilingTimeRange();
          const hash = profilingExploreHash({
            app_name,
            service_name,
            start: (start_time / 1000).toFixed(0),
            end: (end_time / 1000).toFixed(0),
            filter_labels: {
              span_id,
            },
          });
          window.open(resolveStandaloneLink(hash));
          return;
        }
      }
    };

    // 跳转服务下的关联配置
    const handleConfigQuickJump = () => {
      const url = getAppLink(
        `#/apm/service-config?app_name=${appName.value}&service_name=${props.spanDetails.service_name}`
      );
      window.open(url, '_blank');
    };

    /** 是否显示空数据提示 */
    const showEmptyGuide = () => {
      if (activeTab.value === 'Event') {
        return !info.list.filter(val => val.type === EListItemType.events).length;
      }

      return false;
    };

    const titleInfoElem = () => (
      <div
        key={props.spanDetails?.span_id}
        class='title-info'
      >
        <span class='trace-id'>Span ID:&nbsp;&nbsp;{props.spanDetails?.span_id}</span>
        <span class='tag'>{info.header.timeTag}</span>
        <Popover
          content={t('复制 Span ID')}
          placement='right'
          theme='light'
        >
          <span
            class='icon-monitor icon-mc-copy'
            onClick={() => handleTitleCopy('text')}
          />
        </Popover>
        <Popover
          content={t('复制链接')}
          placement='right'
          theme='light'
        >
          <span
            class='icon-monitor icon-copy-link'
            onClick={() => handleTitleCopy('link')}
          />
        </Popover>
      </div>
    );

    // 复制json字符串数据的icon
    const copyOriginalElem = () => (
      <div class='json-head'>
        <Popover
          content={t('复制')}
          placement='right'
          theme='light'
        >
          <span
            class='icon-monitor icon-mc-copy'
            onClick={() => handleTitleCopy('original')}
          />
        </Popover>
      </div>
    );
    const detailsMain = () => {
      // profiling 查询起始时间根据 span 开始时间前后各推半小时
      const { start_time, end_time } = getProfilingTimeRange();
      return (
        <Loading
          style='height: 100%;'
          loading={props.isPageLoading || spanDetailLoading.value}
        >
          {props.withSideSlider && showOriginalData.value ? (
            <div class='json-text-style'>
              {copyOriginalElem()}
              <VueJsonPretty data={originalData.value} />
            </div>
          ) : (
            <div
              ref={setContentRef}
              class={`span-details-sideslider-content ${!props.withSideSlider ? 'is-main' : ''}`}
            >
              {!props.withSideSlider && (
                <div class='header-tool'>
                  <Switcher
                    class='switcher'
                    v-model={showOriginalData.value}
                    size='small'
                    theme='primary'
                    onChange={handleOriginalDataChange}
                  />
                  <span>{t('原始数据')}</span>
                  <Button
                    class='download-btn'
                    size='small'
                    onClick={handleExportOriginData}
                  >
                    <i class='icon-monitor icon-xiazai1' />
                    <span>{t('下载')}</span>
                  </Button>
                </div>
              )}
              {showOriginalData.value ? (
                <div class='accurate-original-panel'>
                  {titleInfoElem()}
                  <div class='json-text-style'>
                    {copyOriginalElem()}
                    <VueJsonPretty data={originalData.value} />
                  </div>
                </div>
              ) : (
                [
                  <div
                    key='header'
                    class='details-header'
                  >
                    {props.withSideSlider ? (
                      <div class='title'>
                        <span
                          class='name'
                          title={info.header.title}
                        >
                          {info.header.title}
                        </span>
                        <span class='tag'>{info.header.timeTag}</span>
                      </div>
                    ) : (
                      titleInfoElem()
                    )}
                    <div class='details-others'>
                      {info.header.others.map(item => (
                        <span
                          key={item.label}
                          class='other-item'
                        >
                          <span class='label'>{`${item.label}: `}</span>
                          <span
                            class='content'
                            title={item.title}
                          >
                            {item.content}
                          </span>
                        </span>
                      ))}
                    </div>
                  </div>,
                  <MonitorTab
                    key='info-tab'
                    class={['info-tab', { 'is-stuck': infoTabStuck.value }]}
                    v-slots={{
                      setting: () => {
                        if (exploreButtonName.value) {
                          return (
                            <div class='quick-jump-container'>
                              {activeTab.value === 'Log' && (
                                <Button
                                  class='quick-jump'
                                  size='small'
                                  theme='primary'
                                  outline
                                  text
                                  onClick={handleConfigQuickJump}
                                >
                                  {t('关联配置')}
                                  <i class='icon-monitor icon-fenxiang' />
                                </Button>
                              )}
                              <Button
                                class='quick-jump'
                                size='small'
                                theme='primary'
                                outline
                                text
                                onClick={handleQuickJump}
                              >
                                {exploreButtonName.value}
                                <i class='icon-monitor icon-fenxiang' />
                              </Button>
                            </div>
                          );
                        }
                        if (activeTab.value === 'LlmObservation') {
                          return (
                            <ObservationSearch
                              activeIndex={llmSearchActiveIndex.value}
                              keyword={llmSearchKeyword.value}
                              matchCount={llmSearchMatchCount.value}
                              onNext={() => handleLlmSearchStep(1)}
                              onPrev={() => handleLlmSearchStep(-1)}
                              onUpdate:keyword={handleLlmSearchKeyword}
                            />
                          );
                        }
                      },
                    }}
                    active={activeTab.value}
                    onTabChange={v => {
                      activeTab.value = v;
                      handleActiveTabChange();
                    }}
                  >
                    {tabList.value.map(item => (
                      <Tab.TabPanel
                        key={item.name}
                        v-slots={{
                          label: () => (
                            <div style='display: flex;'>
                              <span>{item.label || '-'}</span>
                              {/* {countOfInfo.value?.[item.name] ? (
                                <span
                                  class={{
                                    'num-badge': true,
                                    'num-badge-active': activeTab.value === item.name,
                                  }}
                                >
                                  {countOfInfo.value[item.name]}
                                </span>
                              ) : (
                                ''
                              )} */}
                            </div>
                          ),
                        }}
                        name={item.name}
                      />
                    ))}
                  </MonitorTab>,
                  <div
                    key='content-list'
                    class={{
                      'content-list': true,
                      // 以下 is-xxx-tab 用于 Span ID 精确查询下的 日志、主机 tap 的样式进行动态调整。以免影响 span id 列表下打开弹窗的 span detail 样式。
                      'is-log-tab': activeTab.value === 'Log',
                      'is-host-tab': activeTab.value === 'Host',
                      'is-container-tab': activeTab.value === 'Container',
                      'is-llm-tab': activeTab.value === 'LlmObservation',
                    }}
                  >
                    {info.list.map((item, index) => {
                      if (
                        (item.type === EListItemType.tags || item.type === EListItemType.resource) &&
                        activeTab.value === 'BasicInfo'
                      ) {
                        const content = item[item.type];
                        return expandItem(
                          item.isExpan,
                          item.title,
                          tagsTemplate(content.list),
                          <span class='expan-item-subtitle'>
                            {item.isExpan ? '' : content.list.map(kv => `${kv.label} = ${kv.content}`).join('  |  ')}
                          </span>,
                          isExpan => handleExpanChange(isExpan, index)
                        );
                      }
                      if (item.type === EListItemType.links && activeTab.value === 'BasicInfo') {
                        const content = item[item.type];
                        return expandItem(
                          item.isExpan,
                          item.title,
                          <div>
                            {content.list.map((child, childIndex) => (
                              <div key={child.content.map(kv => `${kv.label}:${kv.content}`).join('|')}>
                                {expanItemSmall(
                                  child.isExpan,
                                  child.header.name,
                                  tagsTemplate(child.content),
                                  <span class='expan-item-small-subtitle'>
                                    {child.isExpan
                                      ? ''
                                      : child.content.map(kv => `${kv.label} = ${kv.content}`).join('  |  ')}
                                  </span>,
                                  isExpan => handleSmallExpanChange(isExpan, index, childIndex)
                                )}
                              </div>
                            ))}
                          </div>,
                          '',
                          isExpan => handleExpanChange(isExpan, index)
                        );
                      }
                      if (item.type === EListItemType.events && activeTab.value === 'BasicInfo') {
                        const content = item[item.type];
                        const isException =
                          content?.list.some(val => val.header?.name === 'exception') && props.spanDetails?.error;
                        return expandItem(
                          item.isExpan,
                          item.title,
                          <div>
                            {isException && (
                              <Button
                                style='margin: 16px 0;'
                                onClick={handleEventErrLink}
                              >
                                {t('错误分析')}
                                <span
                                  style='margin-left: 8px;'
                                  class='icon-monitor icon-fenxiang'
                                />
                              </Button>
                            )}
                            {content.list.map((child, childIndex) => {
                              // 默认开启第一个
                              if (childIndex === 0 && isInvokeOnceFlag) {
                                isInvokeOnceFlag = false;
                                handleSmallExpanChange(false, index, childIndex);
                              }
                              return (
                                // biome-ignore lint/suspicious/noArrayIndexKey: 事件列表加载后不增删或重排，同名同时间的事件也需按原始位置区分。
                                <div key={childIndex}>
                                  {expanItemSmall(
                                    child.isExpan,
                                    child.header.name,
                                    tagsTemplate(child.content),
                                    [
                                      <span
                                        key='subtitle'
                                        class='expan-item-small-subtitle'
                                      >
                                        {child.isExpan
                                          ? ''
                                          : child.content.map(kv => `${kv.label} = ${kv.content}`).join('  |  ')}
                                      </span>,
                                      <span
                                        key='time'
                                        class='time'
                                      >
                                        {child.header.date}
                                      </span>,
                                      child.header.duration ? (
                                        <span
                                          key='tag'
                                          class='tag'
                                        >
                                          {child.header.duration}
                                        </span>
                                      ) : (
                                        ''
                                      ),
                                    ],
                                    isExpan => handleSmallExpanChange(isExpan, index, childIndex)
                                  )}
                                </div>
                              );
                            })}
                          </div>,
                          ` (${content.list.length})`,
                          isExpan => handleExpanChange(isExpan, index)
                        );
                      }
                      if (item.type === EListItemType.stageTime && activeTab.value === 'BasicInfo') {
                        const content = item[item.type];
                        return expandItem(
                          item.isExpan,
                          item.title,
                          stageTimeTemplate(
                            content.active,
                            content.list,
                            content.content[content.active]
                            // stageItem => handleStageTimeChange(stageItem, index)
                          ),
                          '',
                          isExpan => handleExpanChange(isExpan, index)
                        );
                      }
                      return undefined;
                    })}
                    {
                      // 日志 部分
                      activeTab.value === 'Log' && (
                        <Loading
                          style='height: 100%;'
                          loading={isTabPanelLoading.value}
                        >
                          {/* 由于视图早于数据先加载好会导致样式错乱，故 loading 完再加载视图 */}
                          {!isTabPanelLoading.value && (
                            <div>
                              <FlexDashboardPanel
                                id={random(10)}
                                column={0}
                                dashboardId={random(10)}
                                isSingleChart={isSingleChart.value}
                                needOverviewBtn={!!sceneData.value?.list?.length}
                                panels={sceneData.value.overview_panels}
                              />
                            </div>
                          )}
                        </Loading>
                      )
                    }
                    {
                      // 主机 部分
                      activeTab.value === 'Host' && (
                        <Loading
                          style='height: 100%;'
                          loading={isTabPanelLoading.value}
                        >
                          {/* 由于视图早于数据先加载好会导致样式错乱，故 loading 完再加载视图 */}
                          {!isTabPanelLoading.value && (
                            <div class='host-tab-container'>
                              <DashboardPanel
                                groupTitle={t('主机列表')}
                                isSingleChart={isSingleChart.value}
                                sceneData={sceneData.value}
                                sceneId={'host'}
                              />
                            </div>
                          )}
                        </Loading>
                      )
                    }
                    {
                      // 容器 部分
                      activeTab.value === 'Container' && (
                        <Loading
                          style='height: 100%;'
                          loading={isTabPanelLoading.value}
                        >
                          {/* 由于视图早于数据先加载好会导致样式错乱，故 loading 完再加载视图 */}
                          {!isTabPanelLoading.value && (
                            <div class='host-tab-container'>
                              <K8sContainer sceneData={sceneData.value} />
                            </div>
                          )}
                        </Loading>
                      )
                    }
                    {
                      // LLM 观测
                      activeTab.value === 'LlmObservation' && llmDetail.value && (
                        <Loading
                          style='height: 100%;'
                          loading={isTabPanelLoading.value}
                        >
                          {/* 由于视图早于数据先加载好会导致样式错乱，故 loading 完再加载视图 */}
                          {!isTabPanelLoading.value && (
                            <div class='host-tab-container'>
                              <LlmObservation
                                key={`${detailSpan.value.traceID}:${detailSpan.value.span_id}`}
                                llmDetail={llmDetail.value}
                                searchActiveIndex={llmSearchActiveIndex.value}
                                searchKeyword={llmSearchKeyword.value}
                                onMatchCount={handleLlmSearchMatchCount}
                                onSearchActiveIndex={handleLlmSearchActiveIndex}
                              />
                            </div>
                          )}
                        </Loading>
                      )
                    }
                    {
                      // 火焰图 部分
                      activeTab.value === 'Profiling' && (
                        <Loading
                          style='height: 100%;'
                          loading={enableProfiling.value && isTabPanelLoading.value}
                        >
                          {!isTabPanelLoading.value &&
                            (enableProfiling.value ? (
                              <ProfilingFlameGraph
                                appName={appName.value}
                                bizId={bizId.value}
                                data={profilingFlameGraph.value}
                                end={start_time}
                                profileId={originalData.value.span_id}
                                serviceName={serviceNameProvider.value}
                                start={end_time}
                                textDirection={ellipsisDirection.value}
                                onUpdate:loading={val => {
                                  isTabPanelLoading.value = val;
                                }}
                              />
                            ) : (
                              <div class='exception-guide-wrap'>
                                <Exception type='building'>
                                  <span>{t('暂未开启 Profiling 功能')}</span>
                                  <div class='text-wrap'>
                                    <pre class='text-row'>{t('该服务所在 APM 应用未开启 Profiling 功能')}</pre>
                                  </div>
                                </Exception>
                              </div>
                            ))}
                        </Loading>
                      )
                    }
                    {showEmptyGuide() && <ExceptionGuide guideInfo={guideInfoData[activeTab.value]} />}
                  </div>,
                ]
              )}
            </div>
          )}
        </Loading>
      );
    };

    const renderDom = () => (
      <Sideslider
        width={fullscreen.value ? '100%' : props.nested ? NESTED_SPAN_DETAILS_SLIDER_WIDTH : SPAN_DETAILS_SLIDER_WIDTH}
        ext-cls={`span-details-sideslider ${props.isFullscreen ? 'full-screen' : ''}`}
        v-model={[localShow.value, 'isShow']}
        v-slots={{
          header: () => (
            <div class='sideslider-header'>
              <div class={['sideslider-hd', { 'show-flip-button': props.isShowPrevNextButtons }]}>
                <span class='sideslider-title'>
                  <span class='text'>Span ID: </span>
                  <span class={['status', spanStatus.value?.icon]} />
                  <span class='name'>{props.spanDetails?.span_id || info.title}</span>
                  {/* <AiBluekingIcon
                    content={props.spanDetails?.span_id || info.title}
                    shortcutId={AI_BLUEKING_SHORTCUTS_ID.EXPLANATION}
                  /> */}
                </span>
                {props.isShowPrevNextButtons ? (
                  <>
                    <div
                      class={['arrow-wrap', { disabled: isDisabledPre.value }]}
                      v-bk-tooltips={{
                        content: isDisabledPre.value ? t('已经是第一个span') : t('上一跳'),
                      }}
                      onClick={() => {
                        if (!isDisabledPre.value) {
                          handlePrevNextClick('previous');
                        }
                      }}
                    >
                      <span class='icon-monitor icon-a-mini-arrowxiaojiantou top' />
                    </div>
                    <div
                      class={['arrow-wrap', { disabled: isDisabledNext.value }]}
                      v-bk-tooltips={{
                        content: isDisabledNext.value ? t('已经是最后一个span') : t('下一跳'),
                      }}
                      onClick={() => {
                        if (!isDisabledNext.value) {
                          handlePrevNextClick('next');
                        }
                      }}
                    >
                      <span class='icon-monitor icon-a-mini-arrowxiaojiantou' />
                    </div>
                  </>
                ) : null}
              </div>
              <div class='header-tool'>
                <div class='tool-item'>
                  <div class='tool-item-content'>
                    <Switcher
                      class='switcher'
                      v-model={showOriginalData.value}
                      size='small'
                      theme='primary'
                      onChange={handleOriginalDataChange}
                    />
                    <span>{t('原始数据')}</span>
                  </div>
                </div>
                <div class='tool-item'>
                  <div
                    class='tool-item-content'
                    onClick={() => handleFullScreen(!fullscreen.value)}
                  >
                    <i class='icon-monitor icon-fullscreen' />
                    <span>{t(fullscreen.value ? '退出全屏' : '全屏')}</span>
                  </div>
                </div>
                <div class='tool-item'>
                  <div
                    class='tool-item-content'
                    onClick={handleExportOriginData}
                  >
                    <i class='icon-monitor icon-xiazai2' />
                    <span>{t('下载')}</span>
                  </div>
                </div>
              </div>
            </div>
          ),
        }}
        transfer={(document.querySelector('.trace-list-wrapper') as HTMLDivElement) ?? true}
        zIndex={props.zIndex}
        quick-close
        show-mask
        onHidden={handleHiddenChange}
      >
        {detailsMain()}
      </Sideslider>
    );

    /* 初始化 */
    watch(
      () => props.show,
      (value: boolean) => {
        // 异步加载数据时，需要重置数据，不然会看到上一次打开的数据。
        Object.assign(info, deepClone(tempInfo));
        localShow.value = value;
        if (value) {
          // 根据 defaultExpand 参数决定是否强制展开所有项
          getSpanDetailExpandUserConfig();
          // 这里提前执行，如果是碰到异步加载，这里会报错，这里做了兼容处理。
          if (!props.isPageLoading) prepareDetails();
          if (props.isFullscreen && !document.querySelector('.bk-modal-outside')) {
            const maskEle = document.createElement('div');
            maskEle.className = 'bk-modal-outside';
            document.querySelector('.span-details-sideslider')?.appendChild(maskEle);
          }
        } else {
          spanDetailCancel?.();
          spanDetailRequestSeq += 1;
          spanDetailRequestKey = '';
          spanDetailLoading.value = false;
          hideSelectionDecoder();
          resetSpanLinksRequestState();
          isInvokeOnceFlag = true;
          activeTab.value = 'BasicInfo';
          // 关闭时可能还有页签数据在飞，不清掉会让下次打开的首个页签卡在 loading
          isTabPanelLoading.value = false;
          // countOfInfo.value = {};
          fullscreen.value = false;
          closeNestedSpanDetails();
        }
      },
      {
        immediate: true,
      }
    );

    // 上面监听 props.show 里会直接执行 prepareDetails() ，这里因为要添加loading，
    // 且需要保证之前用到该组件的地方能正常运行，这里添加兼容代码。保证使用loading与否，都可以正常显示数据。
    watch(
      () => props.isPageLoading,
      (value: boolean) => {
        if (!value) {
          if (props.show) prepareDetails();
          else getDetails();
        }
      }
    );

    watch(
      () => props.activeTab,
      val => {
        activeTab.value = val as TabName;
      }
    );

    // 每次打开详情都回到首个页签：LLM Span 优先展示观测数据，切到普通 Span 时回落，避免停留在已移除的页签上
    // 关闭时 detailSpan 不会清空，只盯首个页签名会漏掉「同一个 Span 重新打开」，因此把 show 一并纳入触发源
    watch(
      [() => props.show, () => tabList.value[0].name],
      ([show, name]) => {
        if (!show) return;
        // Tab 的面板实例在 onUpdated 才登记，同步切 active 会命中它「active 不在面板里就回退到首个面板」的兜底，
        // 被反向 tabChange 成旧首项，因此等面板列表登记完再切
        nextTick(() => {
          // 外部指定过页签（如点事件图标进来）时不接管
          if (activeTab.value === 'BasicInfo' || activeTab.value === 'LlmObservation') {
            activeTab.value = name as TabName;
          }
        });
      },
      { immediate: true }
    );

    watch(
      () => props.spanDetails,
      val => {
        // 仅当详情面板显示时才加载数据，避免隐藏状态下的无效加载
        if (val && props.show && !props.isPageLoading) {
          prepareDetails();
        }
      },
      { immediate: true, deep: true }
    );

    watch(
      () => props.show,
      async val => {
        if (val) {
          await nextTick();
          bindInfoTabSticky();
          return;
        }
        unbindInfoTabSticky?.();
        infoTabStuck.value = false;
      }
    );

    watch(activeTab, async () => {
      if (!props.show) return;
      resetInfoTabScroll();
      await nextTick();
      resetInfoTabScroll();
      syncInfoTabStuck();
    });

    onMounted(() => {
      getSpanDetailExpandUserConfig();
      if (props.show) {
        nextTick(bindInfoTabSticky);
      }
    });

    onBeforeUnmount(() => {
      spanDetailCancel?.();
      spanDetailRequestSeq += 1;
      unbindInfoTabSticky?.();
      hideSelectionDecoder();
    });

    return {
      localShow,
      info,
      detailsMain,
      renderDom,
      sceneData,
      isTabPanelLoading,
      nestedSpanDetails,
      showNestedSpanDetails,
      nestedSpanZIndex,
      handleNestedSpanShow,
      // countOfInfo,
    };
  },
  render() {
    return (
      <>
        {this.$props.withSideSlider ? this.renderDom() : this.detailsMain()}
        {this.nestedSpanDetails ? (
          <SpanDetails
            appName={this.$props.appName}
            bizId={this.$props.bizId}
            isFullscreen={this.$props.isFullscreen}
            nested
            show={this.showNestedSpanDetails}
            spanDetails={this.nestedSpanDetails}
            zIndex={this.nestedSpanZIndex}
            onShow={this.handleNestedSpanShow}
          />
        ) : null}
      </>
    );
  },
});

export default SpanDetails;
