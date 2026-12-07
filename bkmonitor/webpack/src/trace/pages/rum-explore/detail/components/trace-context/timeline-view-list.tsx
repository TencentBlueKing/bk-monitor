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
import { computed, defineComponent, shallowRef, watch } from 'vue';
import type { PropType } from 'vue';

import { Exception } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import TimelineViewHidden from './timeline-view-hidden';
import TraceContextPanel from './trace-context-panel';

import type { IRumTraceInfo } from '../../../typings';
import type {
  IRumTimelineCardItemVM,
  IRumTimelineCardVM,
  IRumTimelineSpanVM,
  IRumTimelineViewVM,
} from '../../typings';

import './timeline-view-list.scss';

/**
 * 时间轴列表：View 卡片纵向排列。
 * 会话时间轴与会话内 View 的链路上下文共用，差异只在传入的卡片与文案。
 */
export default defineComponent({
  name: 'TimelineViewList',
  props: {
    /** 排序后的展示列表：View 卡片或折叠中间 View 的隐藏卡片 */
    cardItems: {
      type: Array as PropType<IRumTimelineCardItemVM[]>,
      default: () => [],
    },
    loading: {
      type: Boolean,
      default: false,
    },
    /** 接口失败 */
    error: {
      type: Boolean,
      default: false,
    },
    /** 筛选生效时卡片默认展开，保证命中项可见 */
    hasFilter: {
      type: Boolean,
      default: false,
    },
    /** 当前详情的 span 类型，透传给卡片头部判断是否展示「View 详情」 */
    spanType: {
      type: String,
    },
  },
  emits: {
    expandHidden: () => true,
    toggleNode: (_spanId: string) => true,
    spanClick: (_span: IRumTimelineSpanVM) => true,
    traceClick: (_trace: IRumTraceInfo) => true,
    viewClick: (_view: IRumTimelineViewVM) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 手风琴展开的 View：一次只展开一张卡片，空串表示全部折叠 */
    const expandedKey = shallowRef('');

    /** 当前 View 卡片的标识序列：内容（Span、关联 Trace）变化时保持稳定，仅切换视图集时才变 */
    const viewKeys = computed(() =>
      props.cardItems.map(item => (item.kind === 'hidden' ? 'hidden' : item.card.key)).join('|')
    );

    /**
     * View 集变化时重选默认展开项：优先当前详情所在 View，其次首张卡片，
     * 保证至少有一张卡片可见内容；仅关联 Trace 等卡片内数据变化时不重置，避免覆盖用户手动的展开 / 折叠。
     */
    watch(
      viewKeys,
      () => {
        const cards = props.cardItems.filter(
          (item): item is { card: IRumTimelineCardVM; kind: 'card' } => item.kind === 'card'
        );
        if (!cards.length) {
          expandedKey.value = '';
          return;
        }
        const current = cards.find(item => item.card.view.isCurrent);
        expandedKey.value = (current ?? cards[0]).card.key;
      },
      { immediate: true }
    );

    /** 点击卡片头部：展开该卡片并收起其它卡片，再次点击同一张则整体折叠 */
    const handleToggle = (key: string) => {
      expandedKey.value = expandedKey.value === key ? '' : key;
    };

    function renderEmpty() {
      if (props.loading) {
        return (
          <TraceContextPanel
            error={false}
            items={[]}
            spanType={props.spanType}
            view={null}
            loading
          />
        );
      }
      if (props.error) {
        return (
          <Exception
            class='detail-empty'
            description={t('查询链路上下文失败，请稍后重试')}
            scene='part'
            type='500'
          />
        );
      }
      return (
        <Exception
          class='detail-empty'
          description={props.hasFilter ? t('无匹配的 Span') : t('暂无时间轴数据')}
          scene='part'
          type='empty'
        />
      );
    }

    return () => {
      if (!props.cardItems.length) return renderEmpty();
      return (
        <div class='rum-timeline'>
          {props.cardItems.map(item =>
            item.kind === 'hidden' ? (
              <TimelineViewHidden
                key='hidden'
                count={item.count}
                onExpand={() => emit('expandHidden')}
              />
            ) : (
              <TraceContextPanel
                key={item.card.key}
                error={props.error}
                expanded={expandedKey.value === item.card.key}
                items={item.card.items}
                loading={props.loading}
                spanType={props.spanType}
                view={item.card.view}
                onSpanClick={span => emit('spanClick', span)}
                onToggleExpand={() => handleToggle(item.card.key)}
                onToggleNode={spanId => emit('toggleNode', spanId)}
                onTraceClick={trace => emit('traceClick', trace)}
                onViewClick={view => emit('viewClick', view)}
              />
            )
          )}
        </div>
      );
    };
  },
});
