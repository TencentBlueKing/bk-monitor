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
  type Ref,
  computed,
  defineComponent,
  inject,
  nextTick,
  onBeforeUnmount,
  onMounted,
  reactive,
  shallowRef,
  watch,
} from 'vue';

import { bkTooltips, Button, Collapse, Dropdown, Exception, Loading, Message, Sideslider } from 'bkui-vue';
import { getPanelDetail, incidentDiagnosis } from 'monitor-api/modules/incident';
import { useI18n } from 'vue-i18n';
import VueJsonPretty from 'vue-json-pretty';
import { useRoute } from 'vue-router';

import MarkdownViewer from '../../../components/markdown-editor/viewer';
import { EVENTS_TYPE_MAP } from '../constant';
import { checkOverflow } from '../utils';
import { useDrawerDetail } from './composables/use-drawer-detail';
import { renderDrawerDetail } from './drawer-detail';
import { replaceEntityInText } from './entity-replace';
import { createShootingModule } from './shooting-module';

import type { IncidentDetailData } from '../failure-topo/types';
import type {
  IAlertData,
  IContentList,
  IEventsAnalysis,
  IEventsContentsData,
  IExtractedInfoList,
  IInteraction,
  IListItem,
  ISummaryList,
  OverflowPopType,
} from '../types';

import './trouble-shooting.scss';

export default defineComponent({
  name: 'TroubleShooting',
  directives: {
    bkTooltips,
  },
  props: {
    panelConfig: {
      type: Object,
      default: () => ({}),
    },
  },
  emits: ['alertList'],
  setup(props, { emit }) {
    const { t } = useI18n();
    const route = useRoute();
    const isAllCollapsed = shallowRef(true);
    const contentList: IContentList = reactive({});
    // 总结信息汇总
    const summaryList: ISummaryList = reactive({});
    // 实体信息映射 - 按 sub_panel 存储 extracted_info
    const extractedInfoList: IExtractedInfoList = reactive({});
    // 各模块 display 层的交互配置，例如告警异常维度“查看全部”
    const displayInteractionList = reactive<Record<string, IInteraction | undefined>>({});
    // 事件分析数据整理
    const eventsData = shallowRef<IEventsAnalysis[]>([]);
    const loadingList = reactive({
      summary: false,
      suggestion: false,
      alerts_analysis: false,
      events_analysis: false,
      logs_analysis: false,
      trace_analysis: false,
    });
    // 子面板请求失败态，与后端 sub_panels.status === 'failed' 分开处理
    const errorList = reactive<Record<string, boolean>>({});
    const pendingDiagnosisKeys = new Set<string>();
    // 请求进行中若状态或业务范围变化，结束后补发一次最新请求
    const pendingRefetchKeys = new Set<string>();
    let isDiagnosisUnmounted = false;
    const DIAGNOSIS_DISPLAY_KEYS = [
      'summary',
      'suggestion',
      'alerts_analysis',
      'events_analysis',
      'logs_analysis',
      'trace_analysis',
    ];
    // 当前展开的各模块Collapse索引
    const activeIndex = reactive<{
      dimensional: number[];
      event: number[];
      eventChild: Record<string, number[]>;
      log: number[];
      trace: number[];
    }>({
      dimensional: [0],
      event: [0],
      eventChild: {},
      log: [0],
      trace: [0],
    });
    const bkzIds = inject<Ref<string[]>>('bkzIds');
    const incidentDetail = inject<Ref<IncidentDetailData>>('incidentDetail');
    const incidentDetailData: Ref<IncidentDetailData> = computed(() => {
      return incidentDetail.value;
    });
    // 是否展示详情侧边栏
    const showSideSlider = shallowRef(false);
    // 当前选中的card
    const curSliderId = shallowRef('');
    // 是否展示 JSON 详情侧滑
    const showJsonSideslider = shallowRef(false);
    // 当前查看的完整 JSON 数据
    const currentJsonData = shallowRef<any>(null);
    // 当前查看的完整 JSON 数据索引
    const currentJsonDataIndex = shallowRef<number>(null);
    // JSON 查看器渲染标记，用于强制重新渲染重置折叠状态
    const jsonViewerRendered = shallowRef(true);
    // 是否展示全部子事件侧滑
    const showAllEventsSideslider = shallowRef(false);
    // 当前查看全部子事件的父级事件数据
    const currentAllEventsItem = shallowRef<IEventsAnalysis | null>(null);

    const MODULE_LIST = [
      {
        name: t('处置建议'),
        key: 'suggestion',
        icon: 'icon-chulijilu',
        id: 'panel-suggestion',
      },
      {
        name: t('告警异常维度分析'),
        key: 'alerts_analysis',
        icon: 'icon-dimension-line',
        id: 'panel-alerts_analysis',
      },
      {
        name: t('事件分析'),
        key: 'events_analysis',
        icon: 'icon-shijianjiansuo',
        id: 'panel-events_analysis',
      },
      {
        name: t('日志分析'),
        key: 'logs_analysis',
        icon: 'icon-a-logrizhi',
        id: 'panel-logs_analysis',
      },
      {
        name: t('Trace 分析'),
        key: 'trace_analysis',
        icon: 'icon-Tracing',
        id: 'panel-trace_analysis',
      },
    ];

    const AI_CONFIG = [
      {
        name: t('故障总结'),
        key: 'summary',
        id: 'panel-summary',
      },
    ];
    // 主内容区的弹窗状态管理
    const popoverState = reactive({
      // 当前显示的弹窗信息
      currentPopover: null as null | { index: number; type: OverflowPopType },
      // 所有项的溢出状态缓存，Record<string, boolean>
      overflowMap: {},
    });
    // 独立查看侧边栏的弹窗状态管理
    const sliderPopoverState = reactive({
      currentPopover: null as null | { index: number; type: OverflowPopType },
      overflowMap: {},
    });
    // 全部子事件侧边栏使用独立状态，避免与独立查看侧边栏的弹窗索引冲突
    const allEventsPopoverState = reactive({
      currentPopover: null as null | { index: number; type: OverflowPopType },
      overflowMap: {},
    });

    // 打开其他侧滑或页面前，统一清理各内容区域中的弹窗
    const closeAnalysisPopovers = () => {
      popoverState.currentPopover = null;
      sliderPopoverState.currentPopover = null;
      allEventsPopoverState.currentPopover = null;
    };

    const subPanels = computed(() => props.panelConfig.sub_panels || {});
    const showList = computed(() => MODULE_LIST.filter(item => subPanels.value?.[item.key]?.enabled));

    // 跳转到告警tab
    const goAlertList = (list: IAlertData[]) => {
      emit('alertList', list);
    };

    // 创建弹窗处理函数工厂
    const createPopoverHandlers = (state: typeof popoverState) => {
      // 处理鼠标进入事件
      const handleMouseEnter = async (event: MouseEvent, index: number, type: OverflowPopType) => {
        if (!event.target) return;
        const target = event.currentTarget as HTMLElement;
        const popoverKey = `${type}_${index}`;

        // 检查是否已缓存溢出状态，如果没有则计算并缓存
        if (state.overflowMap[popoverKey] === undefined) {
          state.overflowMap[popoverKey] = checkOverflow(target);
        }
        // 只有文本溢出时才显示弹窗
        if (state.overflowMap[popoverKey]) {
          state.currentPopover = { type, index };
        }
      };

      // 手动关闭弹窗
      const handlePopoverClose = (item: { isShow: boolean }) => {
        // 只有点击弹窗外区域时才关闭弹窗
        if (!item.isShow) return;

        state.currentPopover = null;
      };

      // 响应窗口变化重新计算文本是否溢出
      const handleResize = () => {
        // 重新计算所有已缓存项的溢出状态
        for (const key of Object.keys(state.overflowMap)) {
          const [type, indexStr] = key.split('_');
          const index = Number(indexStr);
          const selectorMap = {
            demo_log: `.log-tips__demo_log[data-index="${index}"]`,
            log_pattern: `.log-tips__pattern[data-index="${index}"]`,
            trace_pattern: `.trace-tips__pattern[data-index="${index}"]`,
          };

          const selector = selectorMap[type];
          if (selector) {
            const el = document.querySelector(selector);
            if (el) {
              state.overflowMap[key] = checkOverflow(el as HTMLElement);
            }
          }
        }
      };

      return {
        handleMouseEnter,
        handlePopoverClose,
        handleResize,
      };
    };

    // 主内容区弹窗处理
    const mainPopoverHandlers = createPopoverHandlers(popoverState);
    // 独立查看侧边栏弹窗处理
    const sliderPopoverHandlers = createPopoverHandlers(sliderPopoverState);
    // 全部子事件侧边栏弹窗处理
    const allEventsPopoverHandlers = createPopoverHandlers(allEventsPopoverState);

    // 响应窗口变化重新计算文本是否溢出（只主内容区需要）
    const handleResize = () => {
      mainPopoverHandlers.handleResize();
    };

    onMounted(() => {
      window.addEventListener('resize', handleResize);
    });

    onBeforeUnmount(() => {
      isDiagnosisUnmounted = true;
      pendingRefetchKeys.clear();
      window.removeEventListener('resize', handleResize);
    });

    const renderEmpty = (data: { message?: string }, onRetry?: () => void) => (
      <Exception
        class='exception-wrap-item'
        description={data.message || (onRetry ? t('数据加载失败，请重试') : '')}
        scene='part'
        title={t('查询异常')}
        type='500'
      >
        {onRetry && (
          <Button
            theme='primary'
            text
            onClick={onRetry}
          >
            {t('重试')}
          </Button>
        )}
      </Exception>
    );

    const renderRequestError = (key: string) => renderEmpty({}, () => retryDiagnosisPanel(key));

    const checkInteractionAvailability = async (
      interaction: IInteraction,
      availabilityRef?: IInteraction['detail_ref']
    ) => {
      const detailRef = availabilityRef;
      const bkBizId = Number(bkzIds.value[0]);
      const incidentId = Number(incidentDetailData.value?.incident_id);
      const queryTaskId = route.query.incident_task_id;
      const queryTask = Array.isArray(queryTaskId) ? queryTaskId[0] : queryTaskId;
      const incidentTaskId = detailRef?.incident_task_id ?? queryTask ?? incidentDetailData.value?.extra_info?.task_id;
      if (!detailRef || !bkBizId || !incidentId || !incidentTaskId) {
        Message({ message: t('缺少数据可用性校验信息，无法跳转'), theme: 'warning' });
        return false;
      }

      try {
        const response = await getPanelDetail(
          {
            bk_biz_id: bkBizId,
            incident_id: incidentId,
            incident_task_id: Number(incidentTaskId),
            drawer_type: interaction.drawer_type,
            detail_ref: detailRef,
          },
          { needMessage: false, needRes: true }
        );
        if (response?.result !== true) {
          throw new Error(response?.message || t('数据可用性校验失败'));
        }
        const payload = response?.data?.payload || response?.data || response?.payload || {};
        const availability = payload.availability;
        if (availability?.can_navigate !== true) {
          Message({
            message: availability?.message || interaction.error?.message || t('当前数据不可用，无法跳转'),
            theme: 'warning',
          });
          return false;
        }
        return true;
      } catch (error) {
        const errorInfo = (error && typeof error === 'object' ? error : {}) as {
          data?: { error_details?: string; message?: string };
          message?: string;
        };
        Message({
          message:
            errorInfo.message ||
            errorInfo.data?.message ||
            errorInfo.data?.error_details ||
            t('数据可用性校验失败，已禁止跳转'),
          theme: 'error',
        });
        return false;
      }
    };

    const getIncidentDiagnosis = (key: string) => {
      if (isDiagnosisUnmounted) return;
      if (pendingDiagnosisKeys.has(key)) {
        pendingRefetchKeys.add(key);
        return;
      }
      pendingDiagnosisKeys.add(key);
      loadingList[key] = true;
      errorList[key] = false;
      incidentDiagnosis({
        bk_biz_ids: bkzIds.value,
        id: route.params.id,
        sub_panel: key,
      })
        .then(res => {
          // 卸载或已排队补发时丢弃过期结果，避免中间态覆盖终态
          if (isDiagnosisUnmounted || pendingRefetchKeys.has(key)) return;
          if (key === 'events_analysis') {
            eventsData.value = Object.keys(res.contents).length
              ? (Object.entries(res.contents)
                  .map(([key, value]) => {
                    const fields = res.display?.fields[key] || {};
                    const labelConfig = res.display?.labels_mapping[key] || {};
                    const title = labelConfig.label || '';
                    return {
                      type: key,
                      title,
                      top: labelConfig.top || 0,
                      unit: labelConfig.unit || '',
                      total: res.display?.statistics[key]?.total || 0,
                      contents: (value as any as IEventsContentsData[]).slice(0, 3), // 只展示前3条
                      allContents: value,
                      fields,
                      interaction: labelConfig.interaction,
                      availability_ref: labelConfig.availability_ref,
                      isGeneral: !(key in EVENTS_TYPE_MAP),
                    };
                  })
                  .filter(Boolean) as IEventsAnalysis[])
              : [];

            // 事件分析模块第二层Collapse默认展开第一条
            const newIndex: Record<string, number[]> = {};
            for (const [index, item] of eventsData.value.entries()) {
              if (item.contents?.length) {
                newIndex[index] = [0];
              }
            }
            activeIndex.eventChild = newIndex;
          } else if (key === 'trace_analysis') {
            contentList[key] = res.contents.trace_messages_analysis || [];
          } else {
            contentList[key] = res.contents || '';
          }
          summaryList[key] = res.individual_summary || '';
          extractedInfoList[key] = res.extracted_info || undefined;
          displayInteractionList[key] = res.display?.interaction;
          const { sub_panels } = props.panelConfig;
          loadingList[key] = sub_panels?.[key]?.status === 'running';
          errorList[key] = false;
        })
        .catch(() => {
          if (isDiagnosisUnmounted || pendingRefetchKeys.has(key)) return;
          // 请求失败保留已有内容，由错误态接管展示，避免面板被静默清空
          errorList[key] = true;
          loadingList[key] = false;
        })
        .finally(() => {
          pendingDiagnosisKeys.delete(key);
          if (isDiagnosisUnmounted) {
            pendingRefetchKeys.delete(key);
            return;
          }
          if (pendingRefetchKeys.delete(key)) {
            getIncidentDiagnosis(key);
          }
        });
    };

    const retryDiagnosisPanel = (key: string) => {
      errorList[key] = false;
      getIncidentDiagnosis(key);
    };

    // 获取tab的展示内容：只请求页面实际渲染且 enabled 的子面板
    const getTabContent = () => {
      if (isDiagnosisUnmounted) return;
      const { status, sub_panels } = props.panelConfig;
      const panels = sub_panels || {};
      let keys = DIAGNOSIS_DISPLAY_KEYS.filter(key => panels[key]?.enabled);
      if (status === 'running') {
        keys = keys.filter(key => panels[key]?.status === 'running');
      }
      for (const key of keys) {
        getIncidentDiagnosis(key);
      }
    };

    watch(
      () => bkzIds.value,
      val => {
        val.length > 0 && getTabContent();
      }
    );
    watch(
      () => props.panelConfig,
      () => {
        bkzIds.value.length > 0 && getTabContent();
      },
      { deep: true, immediate: true }
    );

    const handleToPanel = (key: string) => {
      const id = `panel-${key}`;
      setTimeout(() => {
        const el = document.getElementById(id);
        if (el) {
          el.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      });
    };

    const toggleSlider = (id: string) => {
      curSliderId.value = id;
      showSideSlider.value = true;
    };

    // 查看完整 JSON 数据
    const onViewFullJson = (data: any, dataIndex: number) => {
      closeAnalysisPopovers();
      currentJsonData.value = data;
      currentJsonDataIndex.value = dataIndex;
      // 先销毁再重建 JSON 查看器，以重置折叠状态
      jsonViewerRendered.value = false;
      nextTick(() => {
        jsonViewerRendered.value = true;
        showJsonSideslider.value = true;
      });
    };

    // 查看全部子事件
    const onViewAllEvents = (item: IEventsAnalysis) => {
      closeAnalysisPopovers();
      currentAllEventsItem.value = item;
      showAllEventsSideslider.value = true;
    };

    /**
     * 多层 Sideslider 遮罩策略：
     * bkui-vue Modal 使用全局 mask 栈，打开新层会把上一层 mask 的 opacity 置 0；
     * 同一 mask 再次作为顶层打开时不会恢复为 1，表现为遮罩丢失。
     * 因此只让「当前最底层」侧滑持有遮罩，上层侧滑不再参与组件库 mask 栈。
     *
     * 完整层级（zIndex 从低到高）：
     *   L0 独立查看模块    2500  showMask=true（始终作为底层候选）
     *   L1 全部子事件      2600  showMask=!L0
     *   L2 JSON 查看       2700  showMask=!L0&&!L1
     *   L3 日志/事件表格   2800  showMask=!L0&&!L1（日志与事件互斥；
     *                              JSON 仅由事件分析模块的「查看完整 JSON」触发，
     *                              打开日志/事件侧滑后模块内容被覆盖，不会叠加 JSON）
     */
    const allEventsSliderShowMask = computed(() => !showSideSlider.value);
    const jsonSliderShowMask = computed(() => !showSideSlider.value && !showAllEventsSideslider.value);
    const logSliderShowMask = computed(() => !showSideSlider.value && !showAllEventsSideslider.value);
    const eventTableSliderShowMask = computed(() => !showSideSlider.value && !showAllEventsSideslider.value);

    /**
     * 日志 / 事件表格侧滑的状态与逻辑抽至 composables/use-tableDrawer-detail。
     * mask computed 依赖主文件的 showSideSlider / showAllEventsSideslider，故留在此处定义后传入；
     * 主文件 beforeCloseModuleSlider / beforeCloseAllEventsSlider 通过返回的
     * showLogSideslider / showEventTableSideslider 访问 tableDrawer 显隐状态，实现多层 mask 联动。
     */
    const tableDrawer = useDrawerDetail({
      logSliderShowMask,
      eventTableSliderShowMask,
    });

    /**
     * 下层侧滑的 beforeClose：遮罩点击 / ESC 会落到下层 mask 上，
     * 此时应先关闭更上层，而不是把底层一起关掉。
     * 检查顺序从最顶层开始（L3 日志/事件 → L2 JSON → L1 全部子事件）。
     */
    const beforeCloseModuleSlider = () => {
      if (tableDrawer.showLogSideslider.value) {
        tableDrawer.closeLogTableSlider();
        return false;
      }
      if (tableDrawer.showEventTableSideslider.value) {
        tableDrawer.closeEventTableSlider();
        return false;
      }
      if (showJsonSideslider.value) {
        showJsonSideslider.value = false;
        return false;
      }
      if (showAllEventsSideslider.value) {
        showAllEventsSideslider.value = false;
        return false;
      }
      return true;
    };
    const beforeCloseAllEventsSlider = () => {
      if (tableDrawer.showLogSideslider.value) {
        tableDrawer.closeLogTableSlider();
        return false;
      }
      if (tableDrawer.showEventTableSideslider.value) {
        tableDrawer.closeEventTableSlider();
        return false;
      }
      if (showJsonSideslider.value) {
        showJsonSideslider.value = false;
        return false;
      }
      return true;
    };

    return {
      t,
      bkzIds,
      incidentDetailData,
      isAllCollapsed,
      contentList,
      eventsData,
      displayInteractionList,
      summaryList,
      extractedInfoList,
      loadingList,
      errorList,
      showList,
      subPanels,
      AI_CONFIG,
      renderEmpty,
      renderRequestError,
      retryDiagnosisPanel,
      checkInteractionAvailability,
      handleToPanel,
      toggleSlider,
      curSliderId,
      showSideSlider,
      showJsonSideslider,
      currentJsonData,
      currentJsonDataIndex,
      jsonViewerRendered,
      onViewFullJson,
      showAllEventsSideslider,
      currentAllEventsItem,
      onViewAllEvents,
      // drawer：onOpenDrawer（shootingModule config）、getRenderContext（render 调用）。
      // beforeClose 已在 setup 内通过 tableDrawer 引用直接访问，无需经 this。
      ...tableDrawer,
      popoverState,
      sliderPopoverState,
      allEventsPopoverState,
      closeAnalysisPopovers,
      activeIndex,
      goAlertList,
      handleMouseEnter: mainPopoverHandlers.handleMouseEnter,
      handlePopoverClose: mainPopoverHandlers.handlePopoverClose,
      handleSliderMouseEnter: sliderPopoverHandlers.handleMouseEnter,
      handleSliderPopoverClose: sliderPopoverHandlers.handlePopoverClose,
      handleAllEventsMouseEnter: allEventsPopoverHandlers.handleMouseEnter,
      handleAllEventsPopoverClose: allEventsPopoverHandlers.handlePopoverClose,
      allEventsSliderShowMask,
      jsonSliderShowMask,
      logSliderShowMask,
      eventTableSliderShowMask,
      beforeCloseModuleSlider,
      beforeCloseAllEventsSlider,
    };
  },
  render() {
    // 公共的故障诊断模块配置
    const getShootingModuleConfig = (type: 'allEvents' | 'main' | 'slider') => {
      const popoverConfig = {
        main: {
          popoverState: this.popoverState,
          handleMouseEnter: this.handleMouseEnter,
          handlePopoverClose: this.handlePopoverClose,
        },
        slider: {
          popoverState: this.sliderPopoverState,
          handleMouseEnter: this.handleSliderMouseEnter,
          handlePopoverClose: this.handleSliderPopoverClose,
        },
        allEvents: {
          popoverState: this.allEventsPopoverState,
          handleMouseEnter: this.handleAllEventsMouseEnter,
          handlePopoverClose: this.handleAllEventsPopoverClose,
        },
      }[type];

      return {
        bkzIds: this.bkzIds,
        incidentDetailData: this.incidentDetailData,
        contentList: this.contentList,
        eventsData: this.eventsData,
        displayInteractionList: this.displayInteractionList,
        summaryList: this.summaryList,
        extractedInfoList: this.extractedInfoList,
        activeIndex: this.activeIndex,
        ...popoverConfig,
        goAlertList: this.goAlertList,
        onViewAllEvents: this.onViewAllEvents,
        onViewFullJson: this.onViewFullJson,
        onOpenDrawer: this.onOpenDrawer,
        checkInteractionAvailability: this.checkInteractionAvailability,
        closeAnalysisPopovers: this.closeAnalysisPopovers,
      };
    };

    // 缓存主内容区、独立查看侧边栏和全部子事件侧边栏的 shooting modules
    const mainShootingModule = createShootingModule(getShootingModuleConfig('main'), this.t);
    const sliderShootingModule = createShootingModule(getShootingModuleConfig('slider'), this.t);
    const allEventsShootingModule = createShootingModule(getShootingModuleConfig('allEvents'), this.t);

    // 统一的title slot渲染
    const titleSlot = (item: IListItem, panelId: string) => (
      <div
        id={`panel-${item.key}`}
        class='failure-item-title'
      >
        {this.subPanels[item.key]?.status !== 'failed' && (
          <i
            class='icon-monitor icon-chakan1 independent-view-icon cursor-link'
            v-bk-tooltips={{
              content: this.t('独立查看'),
              extCls: 'failure-topo-dark-tooltip',
            }}
            onClick={() => {
              this.toggleSlider(panelId);
            }}
          />
        )}
        <i class={`icon-monitor ${item.icon} title-icon-circle`} />
        <span class='field-name'>{item.name}</span>
      </div>
    );

    // 统一的content slot渲染
    const contentSlot = (item: IListItem, shootingModule: any) => {
      if (this.subPanels[item.key]?.status === 'failed') {
        return this.renderEmpty(this.subPanels[item.key]);
      }
      if (this.errorList[item.key]) {
        return this.renderRequestError(item.key);
      }

      return (
        <Loading
          class={{ 'ai-card-loading': this.loadingList[item.key] }}
          loading={this.loadingList[item.key]}
        >
          {!this.loadingList[item.key] && shootingModule?.slots?.[item.key]?.()}
        </Loading>
      );
    };

    // AI卡片渲染逻辑
    const renderAICard = () => {
      if (this.subPanels.summary.status === 'failed') {
        return this.renderEmpty(this.subPanels.summary);
      }
      if (this.errorList.summary) {
        return this.renderRequestError('summary');
      }
      return (
        !this.loadingList.summary && (
          <MarkdownViewer
            class='markdown-viewer-has-link'
            value={replaceEntityInText(this.contentList?.summary, this.extractedInfoList?.summary)}
          />
        )
      );
    };

    return (
      <>
        <div class='failure-trouble-shooting'>
          <div class='trouble-shooting-header'>
            <Dropdown
              v-slots={{
                default: () => (
                  <span
                    class='collapse-handle-btn'
                    v-bk-tooltips={{
                      content: this.t('快速定位'),
                      placements: ['top'],
                    }}
                  >
                    <i class='icon-monitor icon-a-Contentmulu' />
                  </span>
                ),
                content: () => {
                  return (
                    <Dropdown.DropdownMenu>
                      {[...this.AI_CONFIG, ...this.showList].map(item => (
                        <Dropdown.DropdownItem
                          key={item.key}
                          extCls='text-active'
                          onClick={() => this.handleToPanel(item.key)}
                        >
                          {item.name}
                        </Dropdown.DropdownItem>
                      ))}
                    </Dropdown.DropdownMenu>
                  );
                },
              }}
              popoverOptions={{
                extCls: 'collapse-handle-popover',
                clickContentAutoHide: true,
              }}
              placement='bottom-end'
              trigger='click'
            />
          </div>
          <div class='trouble-shooting-main'>
            {/* AI故障总结卡片 */}
            {this.subPanels.summary?.enabled && (
              <div
                id='panel-summary'
                class='ai-card'
              >
                <div class='ai-card-title'>
                  <span class='ai-card-title-icon' />
                  {this.t('故障总结')}
                  <i
                    class='icon-monitor icon-chakan1 independent-view-icon cursor-link'
                    v-bk-tooltips={{
                      content: this.t('独立查看'),
                      extCls: 'failure-topo-dark-tooltip',
                    }}
                    onClick={() => {
                      this.toggleSlider('panel-summary');
                    }}
                  />
                </div>
                <Loading
                  class={{ 'ai-card-loading': this.loadingList.summary }}
                  color={'#f3f6ff'}
                  loading={this.loadingList.summary}
                >
                  <div class='ai-card-main'>
                    {renderAICard()}
                    {this.subPanels.summary.status !== 'failed' && !this.errorList.summary && (
                      <span class='ai-bot-bg' />
                    )}
                  </div>
                </Loading>
              </div>
            )}
            {/* 其他各模块卡片 */}
            {this.showList.length > 0 &&
              this.showList.map(item => {
                return (
                  <div
                    id={item.id}
                    key={item.id}
                    class='failure-item-wrapper'
                  >
                    {titleSlot(item, item.id)}
                    <div class='failure-item-content'>{contentSlot(item, mainShootingModule)}</div>
                  </div>
                );
              })}
          </div>
        </div>

        {/* 独立查看模块侧滑：始终持有遮罩（它只会作为最底层打开） */}
        <Sideslider
          width={640}
          extCls={'trouble-shooting-slider'}
          beforeClose={this.beforeCloseModuleSlider}
          isShow={this.showSideSlider}
          quickClose={true}
          showMask={true}
          zIndex={2500}
          onClosed={() => {
            this.showSideSlider = false;
          }}
        >
          {{
            header: () =>
              this.curSliderId === 'panel-summary'
                ? this.AI_CONFIG[0].name
                : this.showList.find(item => item.id === this.curSliderId).name,
            default: () => (
              <div class='trouble-shooting-main trouble-shooting-slider-main'>
                {this.curSliderId === 'panel-summary'
                  ? renderAICard()
                  : this.showList
                      .filter(item => item.id === this.curSliderId)
                      .map(item => (
                        <div
                          key={item.id}
                          class='failure-item-wrapper'
                        >
                          <div class='failure-item-content'>{contentSlot(item, sliderShootingModule)}</div>
                        </div>
                      ))}
              </div>
            ),
          }}
        </Sideslider>

        {/* 全部子事件侧滑：仅在从主内容打开时展示遮罩，叠加在独立查看之上时复用下层遮罩 */}
        <Sideslider
          width={640}
          extCls={'trouble-shooting-slider all-events-slider'}
          beforeClose={this.beforeCloseAllEventsSlider}
          isShow={this.showAllEventsSideslider}
          quickClose={true}
          showMask={this.allEventsSliderShowMask}
          zIndex={2600}
          onClosed={() => {
            this.showAllEventsSideslider = false;
            this.allEventsPopoverState.currentPopover = null;
          }}
        >
          {{
            header: () => (
              <div class='all-events-slider-header'>
                <span class='mr-2'>{this.currentAllEventsItem.title}</span>
                <span>
                  <i18n-t keypath='（共 {0} 个{1}）'>
                    <span>{this.currentAllEventsItem.total}</span>
                    <span>{this.currentAllEventsItem.unit}</span>
                  </i18n-t>
                </span>
              </div>
            ),
            default: () => {
              const item = this.currentAllEventsItem;
              if (!item) return null;
              // 确保当前项的展开状态已初始化（复用主内容区的逻辑）
              const itemIndex = item.$index ?? 0;
              if (this.activeIndex.eventChild[itemIndex] === undefined) {
                this.activeIndex.eventChild[itemIndex] = (item.allContents || []).map((_, i) => i);
              }
              return (
                <div class='all-events-slider-content'>
                  <Collapse
                    class='event-collapse inner-collapse'
                    v-model={this.activeIndex.eventChild[itemIndex]}
                    v-slots={{
                      default: subContent => allEventsShootingModule.eventTitle(item, subContent),
                      content: subContent => allEventsShootingModule.eventChildContent(item, subContent),
                    }}
                    header-icon='right-shape'
                    list={item.allContents || []}
                  />
                </div>
              );
            },
          }}
        </Sideslider>

        {/* JSON 完整数据侧滑：叠加打开时不创建新遮罩，避免组件库 mask 栈把 opacity 置 0 */}
        <Sideslider
          width={640}
          extCls={'trouble-shooting-slider json-viewer-slider'}
          isShow={this.showJsonSideslider}
          quickClose={true}
          showMask={this.jsonSliderShowMask}
          zIndex={2700}
          onClosed={() => {
            this.showJsonSideslider = false;
          }}
        >
          {{
            header: () => (
              <div class='json-viewer-slider-header'>
                <span class='title-left'>{this.t('查看完整事件')}</span>
                <span class='divider'>|</span>
                <span class='title-right'> {`${this.t('示例事件')} ${this.currentJsonDataIndex + 1}`}</span>
              </div>
            ),
            default: () => (
              <div class='json-viewer-slider-content'>
                {this.jsonViewerRendered && (
                  <VueJsonPretty
                    collapsedOnClickBrackets={false}
                    data={this.currentJsonData || {}}
                    deep={5}
                    showIcon={true}
                    showKeyValueSpace={true}
                    showLine={false}
                    showLineNumber={true}
                    theme='dark'
                  />
                )}
              </div>
            ),
          }}
        </Sideslider>

        {/* 日志/事件表格侧滑 */}
        {renderDrawerDetail(this.getRenderContext())}
      </>
    );
  },
});
