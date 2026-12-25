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
import { defineComponent, useTemplateRef } from 'vue';
import type { PropType } from 'vue';

import { Message } from 'bkui-vue';
import { copyText } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';

import RumEllipsisText from '../../../components/ellipsis-text';
import { RUM_VIEW_LOADING_TYPE_ICONS } from '../../../constants';
import { useHoverInfo } from '../../composables/use-hover-info';
import HoverInfo from '../hover-info/hover-info';

import type { IRumTimelineViewVM, RumTimelineEllipsisType } from '../../typings';

import './timeline-view-header.scss';

/** View 状态标签：is_active 为 true 活跃、false 关闭；口径与页面详情一致 */
const VIEW_STATUS_META: Record<'active' | 'closed', { className: string; label: string }> = {
  active: { className: 'is-active', label: '活跃' },
  closed: { className: 'is-closed', label: '关闭' },
};

/**
 * View 卡片头部：时间轴时间、展开状态、路由标题、状态与属性 Tag、事件 / 异常数、
 * 页面地址与 Web Vitals 指标。点击整行展开 / 收起卡片。
 */
export default defineComponent({
  name: 'TimelineViewHeader',
  props: {
    data: {
      type: Object as PropType<IRumTimelineViewVM>,
      required: true,
    },
    spanType: {
      type: String,
    },
    /** 文本省略方式，与时间轴工具栏的「省略方式」保持一致 */
    ellipsis: {
      type: String as PropType<RumTimelineEllipsisType>,
    },
    /** 整张卡片是否展开：控制展开箭头方向，点击头部切换 */
    expanded: {
      type: Boolean,
      default: true,
    },
  },
  emits: {
    /** 点击头部，切换整张卡片的展开 / 折叠 */
    toggle: () => true,
    /** 点击「View 详情」，打开该 View 的详情抽屉 */
    viewClick: (_view: IRumTimelineViewVM) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    const hoverInfoRef = useTemplateRef<HTMLDivElement>('hoverInfo');
    /** hover 指标时展示 hover-info 卡片，无 hover 数据的元素不加事件 */
    const { hoverBindings, hoverData } = useHoverInfo();

    /** 复制 View 的页面地址，不触发展开 / 收起 */
    function handleCopy(event: MouseEvent) {
      event.stopPropagation();
      const url = props.data.url || props.data.urlText;
      if (!url) return;
      let failed = false;
      copyText(url, msg => {
        failed = true;
        Message({ message: msg, theme: 'error' });
      });
      if (!failed) Message({ theme: 'success', message: t('复制成功') });
    }

    /** 圆形提示图标：打开 View 详情，不触发展开 / 收起 */
    function handleViewDetail(event: MouseEvent) {
      event.stopPropagation();
      emit('viewClick', props.data);
    }

    return () => {
      const { data } = props;
      /** is_active 缺失或为 null 时生命周期未知，不展示状态标签 */
      const statusMeta =
        data.isActive === true ? VIEW_STATUS_META.active : data.isActive === false ? VIEW_STATUS_META.closed : null;
      const countTip = t('该 View 含有 {0} 个事件，其中有 {1} 个异常', [data.eventCount, data.errorCount]);

      return (
        <div
          class={[
            'timeline-view-header',
            'is-collapsible',
            { 'is-current': data.isCurrent, 'is-expanded': props.expanded },
          ]}
          onClick={() => emit('toggle')}
        >
          {/* 列宽与事件行共用一套网格：时间 / 名称（含时间轴）/ 折叠列 / 补充信息区，保证计数与复制图标左右对齐 */}
          <div class='view-main'>
            <span class='view-time'>{data.timeText}</span>
            <span class='view-axis'>
              <i class='axis-line' />
              <i class={['icon-monitor', 'icon-mc-arrow-down', 'axis-arrow', { expand: props.expanded }]} />
              <i class='axis-line' />
            </span>
            <i class='icon-monitor icon-View view-type-icon' />
            <span class='view-tags'>
              <RumEllipsisText
                class='view-title'
                mode={props.ellipsis}
                text={data.title}
                v-overflow-tips={{ placement: 'bottom' }}
              />
              {data.isCurrent ? <span class='current-span-tag'>{t('当前 Span')}</span> : null}
              {statusMeta ? (
                <span class={['view-status', statusMeta.className]}>
                  <i class='status-dot' />
                  {t(statusMeta.label)}
                </span>
              ) : null}
              {data.loadingType ? (
                <span class='view-tag'>
                  <i class={['icon-monitor', RUM_VIEW_LOADING_TYPE_ICONS[data.loadingTypeValue] ?? 'icon-View']} />
                  {data.loadingType}
                </span>
              ) : null}
              {data.loadingText ? (
                <span class='view-tag'>
                  <i class='icon-monitor icon-jishiqi' />
                  {t('加载 {0}', [data.loadingText])}
                </span>
              ) : null}
              {data.viewportText ? (
                <span class='view-tag'>
                  <i class='icon-monitor icon-chuangkou' />
                  {data.viewportText}
                </span>
              ) : null}
            </span>
          </div>
          <span
            class='view-counts'
            v-bk-tooltips={{ content: countTip, placement: 'bottom' }}
          >
            <span class='count-tag is-event'>
              <i class='icon-monitor icon-sub' />
              {data.eventCount}
            </span>
            {data.errorCount > 0 ? (
              <span class='count-tag is-error'>
                <i class='count-error-icon'>!</i>
                {data.errorCount}
              </span>
            ) : null}
          </span>
          <div class='view-right'>
            {data.urlText || data.url ? (
              <div class='view-url'>
                <i
                  class='icon-monitor icon-mc-copy view-url-icon'
                  v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
                  onClick={handleCopy}
                />
                {props.spanType !== 'view' ? (
                  <i
                    class='icon-monitor icon-fenxiang view-url-icon'
                    v-bk-tooltips={{ content: t('View 详情'), placement: 'bottom' }}
                    onClick={handleViewDetail}
                  />
                ) : null}
                <RumEllipsisText
                  class='url-text'
                  mode={props.ellipsis}
                  text={data.urlText || data.url}
                  v-overflow-tips={{
                    content: data.url || data.urlText,
                    placement: 'bottom',
                  }}
                />
              </div>
            ) : null}
            <div class='view-metrics'>
              {data.vitalMetrics.map((vital, index) => [
                index > 0 ? (
                  <i
                    key={`divider-${vital.key}`}
                    class='metric-divider'
                  />
                ) : null,
                <span
                  key={vital.key}
                  style={{ '--metric-color': vital.color }}
                  class={['vital-metric', { 'has-hover': !!vital.hover }]}
                  {...hoverBindings(hoverInfoRef.value, vital.hover)}
                >
                  <span class='vital-label'>{vital.label}</span>
                  <span class='vital-value'>{vital.valueText}</span>
                </span>,
              ])}
            </div>
          </div>
          <div style='display: none'>
            <div ref='hoverInfo'>
              <HoverInfo data={hoverData.value} />
            </div>
          </div>
        </div>
      );
    };
  },
});
