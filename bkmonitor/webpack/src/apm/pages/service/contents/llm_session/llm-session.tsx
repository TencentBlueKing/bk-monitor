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
import { Component, Inject, InjectReactive, Ref, Watch } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import axios from 'axios';
import EmptyStatus from 'monitor-pc/components/empty-status/empty-status';
import { handleTransformToTimestamp } from 'monitor-pc/components/time-range/utils';
import ApmTraceSlider from 'monitor-ui/chart-plugins/plugins/apm-trace-slider';
import { debounce } from 'throttle-debounce';

import LlmSessionSlider from './components/llm-session-slider';
import LlmTable from './components/llm-table';
import { LLM_SESSION_TAB_QUERY_KEY, PAGE_LIMIT } from './constants';
import { getSessionColumns, getTraceColumns } from './utils/columns';
import { fetchLlmTraceList } from './utils/query';
import { toSessionRow, toTraceRow } from './utils/transform';

import type { ILlmSessionDetail, ILlmTraceItem, LlmRow, LlmViewMode } from './typings';
import type { TimeRangeType } from 'monitor-pc/components/time-range/time-range';
import type { IViewOptions } from 'monitor-ui/chart-plugins/typings';

import './llm-session.scss';

interface IViewModeItem {
  icon: string;
  id: LlmViewMode;
  name: string;
}

/** 从当前 URL 读取视角。class 字段初始化时 $route 可能尚未注入，因此同时看 search 与 hash */
function getViewModeFromLocation(): LlmViewMode {
  const hash = window.location.hash || '';
  const hashQuery = hash.includes('?') ? hash.slice(hash.indexOf('?')) : '';
  const tab =
    new URLSearchParams(window.location.search).get(LLM_SESSION_TAB_QUERY_KEY) ||
    new URLSearchParams(hashQuery).get(LLM_SESSION_TAB_QUERY_KEY);
  return tab === 'trace' ? 'trace' : 'session';
}

/**
 * APM 服务 - LLM 会话。
 *
 * 两个视角共用 list_traces 接口，分别按会话 ID 和 Trace ID 分组。
 */
@Component
export default class LlmSession extends tsc<object> {
  @InjectReactive('viewOptions') readonly viewOptions: IViewOptions;
  @InjectReactive('timeRange') readonly timeRange: TimeRangeType;
  @InjectReactive('timezone') readonly timezone: string;
  /** 自动刷新间隔 */
  @InjectReactive('refreshInterval') refreshInterval: number;
  /** 手动刷新 */
  @InjectReactive('refreshImmediate') refreshImmediate: number;
  @InjectReactive('bkBizId') readonly bkBizId: number | string;
  /** CommonPage 自定义 query，切换视角时走这条通道以免被整份重写冲掉 */
  @Inject('handleCustomRouteQueryChange') handleCustomRouteQueryChange: (
    customRouteQuery: Record<string, number | string>
  ) => void;

  @Ref('tableWrap') tableWrapRef: HTMLDivElement;

  viewMode: LlmViewMode = getViewModeFromLocation();
  keyword = '';
  handleKeywordChange = debounce(300, () => this.reload());
  /** 远程排序参数：升序为字段名，降序加 - 前缀 */
  sort = '';

  rows: LlmRow[] = [];
  loading = false;
  scrollLoading = false;
  /** 上一页返回数不足一页，说明已无更多数据 */
  noMoreData = false;

  tableMaxHeight = 0;
  sessionDetail: ILlmSessionDetail | null = null;
  /** 打开 Trace 详情侧滑 */
  slideDetail: null | { appName: string; bizId?: number; traceId: string } = null;

  /** 请求序号，只接受最新一次请求的响应，避免快速切换视角时旧响应覆盖新数据 */
  requestSeq = 0;
  cancelTokenSource = null;
  resizeObserver: ResizeObserver = null;
  /** 自动刷新定时器 */
  refreshIntervalInstance: number = null;

  viewModeList: IViewModeItem[] = [
    { id: 'session', name: `Session ${window.i18n.tc('视角')}`, icon: 'icon-Session' },
    { id: 'trace', name: `Trace ${window.i18n.tc('视角')}`, icon: 'icon-Tracing' },
  ];

  get appName() {
    return this.viewOptions?.filters?.app_name ?? '';
  }

  get serviceName() {
    return this.viewOptions?.filters?.service_name ?? '';
  }

  get bizId() {
    return Number(this.bkBizId || this.$store.getters.bizId);
  }

  @Watch('bizId')
  @Watch('appName')
  @Watch('serviceName')
  closeSessionDetail() {
    if (!this.sessionDetail) return;
    this.sessionDetail = null;
    this.slideDetail = null;
  }

  get isSessionMode() {
    return this.viewMode === 'session';
  }

  get columns() {
    return this.isSessionMode ? getSessionColumns() : getTraceColumns();
  }

  get searchPlaceholder() {
    return this.$tc('搜索 会话 ID、Trace ID、用户 ID、消息关键字');
  }

  /** 请求依赖的上下文，聚合成单一 key 以避免多个 watch 造成重复请求 */
  get requestKey() {
    return [this.appName, this.serviceName, this.timeRange?.join('|'), this.timezone, this.refreshImmediate].join('__');
  }

  @Watch('requestKey', { immediate: true })
  handleRequestKeyChange() {
    if (!this.appName) return;
    this.reload();
  }

  /** 自动刷新间隔 */
  @Watch('refreshInterval')
  handleRefreshIntervalChange(v: number) {
    if (this.refreshIntervalInstance) {
      window.clearInterval(this.refreshIntervalInstance);
    }
    if (v == null || v <= 0) return;
    this.refreshIntervalInstance = window.setInterval(() => {
      this.reload();
    }, v);
  }

  /** 手动刷新 */
  @Watch('refreshImmediate')
  handleRefreshImmediateChange() {
    this.reload();
  }

  @Watch('viewMode', { immediate: true })
  handleViewModeValueChange(v: LlmViewMode, oldV?: LlmViewMode) {
    this.syncViewModeToQuery(v, oldV === undefined);
  }

  /**
   * 视角写入当前 query。
   * 首屏 CommonPage 尚未 init，只能 merge 当前 query，避免整份重写冲掉 from/to。
   * 之后走 handleCustomRouteQueryChange，让 CommonPage 记住该自定义参数。
   */
  syncViewModeToQuery(mode: LlmViewMode, isInit = false) {
    if (this.$route.query[LLM_SESSION_TAB_QUERY_KEY] === mode) return;
    if (!isInit && this.handleCustomRouteQueryChange) {
      this.handleCustomRouteQueryChange({ [LLM_SESSION_TAB_QUERY_KEY]: mode });
      return;
    }
    this.$router.replace({
      query: {
        ...this.$route.query,
        [LLM_SESSION_TAB_QUERY_KEY]: mode,
      },
    });
  }

  mounted() {
    this.observeTableHeight();
  }

  beforeDestroy() {
    this.handleKeywordChange.cancel();
    this.resizeObserver?.disconnect();
    this.cancelTokenSource?.cancel?.();
    if (this.refreshIntervalInstance) {
      window.clearInterval(this.refreshIntervalInstance);
    }
  }

  /** 表格需要确定高度才能触发滚动到底事件，这里跟随容器尺寸变化更新 */
  observeTableHeight() {
    if (!this.tableWrapRef) return;
    this.resizeObserver = new ResizeObserver(entries => {
      this.tableMaxHeight = entries[0]?.contentRect?.height ?? 0;
    });
    this.resizeObserver.observe(this.tableWrapRef);
  }

  /**
   * 拉取一页数据
   * @returns 本次响应已过期时返回 null，调用方不应更新状态
   */
  async request(offset: number): Promise<ILlmTraceItem[] | null> {
    this.cancelTokenSource?.cancel?.();
    this.cancelTokenSource = axios.CancelToken.source();
    const seq = ++this.requestSeq;
    const items = await fetchLlmTraceList(
      {
        appName: this.appName,
        serviceName: this.serviceName,
        ...this.getTimestamps(),
        viewMode: this.viewMode,
        keyword: this.keyword,
        sort: this.sort,
        offset,
      },
      this.cancelTokenSource.token
    );
    if (seq !== this.requestSeq) return null;
    this.noMoreData = items.length < PAGE_LIMIT;
    return items;
  }

  getTimestamps() {
    const [startTime, endTime] = handleTransformToTimestamp(this.timeRange);
    return { startTime, endTime };
  }

  toRows(items: ILlmTraceItem[]): LlmRow[] {
    return this.isSessionMode ? items.map(toSessionRow) : items.map(toTraceRow);
  }

  /** 条件变化后从头加载。会打断在途的滚动加载，因此一并复位其加载态 */
  async reload() {
    this.loading = true;
    this.scrollLoading = false;
    this.noMoreData = false;
    const items = await this.request(0);
    // 响应已过期说明有更新的请求在途，加载态交由后者收尾
    if (!items) return;
    this.rows = this.toRows(items);
    this.loading = false;
  }

  /** 滚动到底部加载下一页，offset 即已加载的分组数 */
  async handleScrollEnd() {
    if (this.loading || this.scrollLoading || this.noMoreData) return;
    this.scrollLoading = true;
    const items = await this.request(this.rows.length);
    if (!items) return;
    if (items.length) this.rows = [...this.rows, ...this.toRows(items)];
    this.scrollLoading = false;
  }

  handleViewModeChange(mode: LlmViewMode) {
    if (this.viewMode === mode) return;
    // 切换视角会立即查询，取消输入框尚未触发的那次搜索。
    this.handleKeywordChange.cancel({ upcomingOnly: true });
    this.viewMode = mode;
    // 两个视角的列与排序键不同，切换时重置排序
    this.sort = '';
    this.reload();
  }

  handleTraceCountClick(sessionId: string) {
    this.keyword = sessionId;
    this.handleViewModeChange('trace');
  }

  handleSortChange({ prop, order }: { order: string; prop: string }) {
    if (order === 'ascending') {
      this.sort = prop;
    } else if (order === 'descending') {
      this.sort = `-${prop}`;
    } else {
      this.sort = '';
    }
    this.reload();
  }

  handleClearSearch() {
    this.keyword = '';
    this.reload();
  }

  handleSessionIdClick(row: LlmRow) {
    if (!this.appName || !this.bizId || !row.sessionId) return;
    this.sessionDetail = {
      appName: this.appName,
      bizId: this.bizId,
      sessionId: row.sessionId,
      // Trace 行的状态只表示单轮执行，不能当作整个会话的状态。
      status: this.isSessionMode ? row.status : '',
    };
  }

  handleTraceIdClick(traceId: string) {
    if (!traceId || !this.appName) return;
    this.slideDetail = {
      appName: this.appName,
      bizId: this.bizId,
      traceId,
    };
  }

  handleSliderClose() {
    this.slideDetail = null;
  }

  renderViewModeTab() {
    return (
      <div class='llm-session-view-mode'>
        {this.viewModeList.map(item => (
          <div
            key={item.id}
            class={['view-mode-item', { 'is-active': this.viewMode === item.id }]}
            onClick={() => this.handleViewModeChange(item.id)}
          >
            <i class={['icon-monitor', item.icon]} />
            <span>{item.name}</span>
          </div>
        ))}
      </div>
    );
  }

  render() {
    return (
      <div class='llm-session'>
        <div class='llm-session-header'>
          {this.renderViewModeTab()}
          <bk-input
            class='llm-session-search'
            v-model={this.keyword}
            placeholder={this.searchPlaceholder}
            right-icon='bk-icon icon-search'
            clearable
            onChange={this.handleKeywordChange}
          />
        </div>
        <div
          ref='tableWrap'
          class='llm-session-table-wrap'
        >
          <LlmTable
            key={this.viewMode}
            columns={this.columns}
            data={this.rows}
            loading={this.loading}
            maxHeight={this.tableMaxHeight || undefined}
            scrollLoading={this.scrollLoading}
            onScrollEnd={this.handleScrollEnd}
            onSessionIdClick={this.handleSessionIdClick}
            onSortChange={this.handleSortChange}
            onTraceCountClick={this.handleTraceCountClick}
            onTraceIdClick={this.handleTraceIdClick}
          >
            <EmptyStatus
              slot='empty'
              type={this.keyword ? 'search-empty' : 'empty'}
              onOperation={this.handleClearSearch}
            />
          </LlmTable>
        </div>
        <LlmSessionSlider
          detail={this.sessionDetail}
          onClose={this.closeSessionDetail}
          onTraceIdClick={this.handleTraceIdClick}
        />
        <ApmTraceSlider
          slideDetail={this.slideDetail}
          onSliderClose={this.handleSliderClose}
        />
      </div>
    );
  }
}
