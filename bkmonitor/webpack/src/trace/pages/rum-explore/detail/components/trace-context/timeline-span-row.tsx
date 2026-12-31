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
import { type VNode, computed, defineComponent, render } from 'vue';
import type { PropType } from 'vue';

import { Message } from 'bkui-vue';
import { copyText as copyToClipboard } from 'monitor-common/utils/utils';
import { useI18n } from 'vue-i18n';

import RumEllipsisText from '../../../components/ellipsis-text';
import { SCRIPT_PANEL_THEME, ScriptListPanel } from '../../../components/supplement-panel/script-list-panel';
import { SELECTOR_PANEL_THEME, SelectorPanel } from '../../../components/supplement-panel/selector-panel';
import { RumTimelineEllipsisEnum } from '../../constants';

import type { IRumTraceInfo } from '../../../typings';
import type {
  IRumTimelineFoldTag,
  IRumTimelineSpanVM,
  IRumTimelineSupplementPanel,
  IRumTimelineSupplementSegment,
  RumTimelineEllipsisType,
} from '../../typings';

import './timeline-span-row.scss';

/** 链路上下文里的一行 Span：时间、缩进引导线与图标、事件名称、灰色徽章、折叠 Tag、补充信息、资源大小、耗时 */
export default defineComponent({
  name: 'TimelineSpanRow',
  props: {
    data: {
      type: Object as PropType<IRumTimelineSpanVM>,
      required: true,
    },
    /** 「事件名称」「补充信息」列文本超出的省略位置 */
    ellipsis: {
      type: String as PropType<RumTimelineEllipsisType>,
      default: RumTimelineEllipsisEnum.START,
    },
    /** 是否展示当前定位标识：点击「定位当前」后才展示，默认不显示 */
    locateActive: {
      type: Boolean,
      default: false,
    },
    /** 当前定位到的搜索命中项：命中行中该行额外加橙色描边（其余命中行为浅橙底） */
    activeMatchSpanId: {
      type: String,
      default: '',
    },
  },
  emits: {
    fold: (_spanId: string, _kind: 'children' | 'same') => true,
    spanClick: (_span: IRumTimelineSpanVM) => true,
    traceClick: (_trace: IRumTraceInfo) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();

    /** 行首展开箭头只服务于「Action 关联子事件」折叠组；无该折叠组（无子事件 / 未开启折叠）时不渲染 */
    const childrenFold = computed(() => props.data.folds.find(fold => fold.kind === 'children'));

    /** 整行点击打开该 Span 详情；当前 Span 的详情就在本抽屉里，不再重复打开 */
    function handleRowClick() {
      if (!props.data.isCurrent) emit('spanClick', props.data);
    }

    /** 行首展开箭头：展开 / 收起 Action 关联子事件，与「折叠」列的 Tag 共用同一折叠组 */
    function handleToggleFold(event: MouseEvent) {
      event.stopPropagation();
      if (childrenFold.value) emit('fold', props.data.spanId, 'children');
    }

    /**
     * 缩进引导线：每行在自身层级占一列竖线（同层竖线对齐成连续轴线），
     * 子事件再向前逐层补线形成缩进；有子事件时箭头居中压在本层竖线上并断开该线。
     */
    function renderTreeGutter() {
      return Array.from({ length: props.data.depth + 1 }, (_, level) => {
        const withCaret = level === props.data.depth && !!childrenFold.value;
        return (
          // biome-ignore lint/suspicious/noArrayIndexKey: 引导线按层级生成的静态装饰，不增删、不重排。
          <span
            key={`guide-${level}`}
            class={['row-guide', { 'has-caret': withCaret }]}
          >
            {withCaret ? (
              <i
                class={[
                  'icon-monitor icon-mc-triangle-down row-caret',
                  { 'is-expanded': childrenFold.value?.expanded },
                ]}
                onClick={handleToggleFold}
              />
            ) : null}
          </span>
        );
      });
    }

    /** 补充信息段的可复制纯文本（标签与正文以单空格拼接，多段以 | 分隔） */
    function getSupplementText() {
      return props.data.supplement
        .map(segment => (segment.label ? `${segment.label} ${segment.text}` : segment.text))
        .join(' | ');
    }

    function handleCopy(event: MouseEvent) {
      event.stopPropagation();
      const text = getSupplementText();
      if (!text) return;
      const success = copyToClipboard(text, msg => Message({ message: msg, theme: 'error' }));
      if (success) Message({ message: t('复制成功'), theme: 'success' });
    }

    function renderChips() {
      return props.data.chips.map(chip => (
        <span
          key={`chip-${chip.tone}-${chip.label}`}
          class={['event-chip', `is-${chip.tone}`]}
        >
          {chip.label}
        </span>
      ));
    }

    /** 折叠 Tag 收起态图标：子事件组用子分支图标，同类事件组用加号 */
    function getFoldIcon(fold: IRumTimelineFoldTag) {
      return fold.kind === 'children' ? 'icon-sub' : 'icon-plus-line';
    }

    /** 折叠 Tag 的 hover 提示：收起态提示展开后的内容，展开态提示收起 */
    function getFoldTip(fold: IRumTimelineFoldTag) {
      if (fold.expanded) return t('点击收起');
      if (fold.kind === 'children') {
        const related =
          fold.errorCount > 0
            ? t('该 Action 关联 {count} 个事件，其中 {error} 条异常事件', {
                count: fold.count,
                error: fold.errorCount,
              })
            : t('该 Action 关联 {count} 个事件', { count: fold.count });
        return `${t('点击展开')}：\n${related}（${t('按 action.id 关联，不代表因果关系')}）`;
      }
      const related =
        fold.errorCount > 0
          ? t('另外 {count} 条同类事件，其中 {error} 条错误', { count: fold.count, error: fold.errorCount })
          : t('另外 {count} 条同类事件', { count: fold.count });
      return `${t('点击展开')}：\n${related}`;
    }

    function renderFolds() {
      return props.data.folds.map(fold => (
        <span
          key={`fold-${fold.kind}`}
          class={[
            'event-fold-tag',
            `is-${fold.kind}`,
            { 'is-expanded': fold.expanded, 'has-error': fold.errorCount > 0 },
          ]}
          v-tippy={{
            content: getFoldTip(fold),
            theme: 'dark text-wrap max-width-40vw timeline-fold-tip',
            delay: 200,
          }}
          onClick={(event: MouseEvent) => {
            event.stopPropagation();
            emit('fold', fold.groupSpanId ?? props.data.spanId, fold.kind);
          }}
        >
          {/* 主段：图标 + 折叠数量；与可选错误段拼成一个圆角胶囊 */}
          <span class='fold-main'>
            {fold.expanded ? (
              <i class='icon-monitor icon-collapse' />
            ) : (
              <i class={['icon-monitor', getFoldIcon(fold)]} />
            )}
            {fold.expanded ? null : <span class='fold-count'>{fold.count}</span>}
          </span>
          {fold.errorCount > 0 ? (
            <span class='fold-error'>
              <span>!</span>
              {fold.errorCount}
            </span>
          ) : null}
        </span>
      ));
    }

    /** 悬浮交互段的面板渲染：Selector 面板与脚本列表面板各自挂对应主题 */
    function renderPanel(panel: IRumTimelineSupplementPanel) {
      const container = document.createElement('div');
      // 全局 JSX.Element 与 RootRenderFunction 的 VNode 在 key 定义上不一致，这里收窄为 VNode。
      const content =
        panel.kind === 'selector' ? (
          <SelectorPanel
            path={panel.path}
            selector={panel.selector}
          />
        ) : (
          <ScriptListPanel scripts={panel.scripts} />
        );
      render(content as unknown as VNode, container);
      return container;
    }

    /** 补充信息的一段：label 与正文合并为一段文本；带 panel 时悬浮展开对应面板 */
    function renderSupplementSegment(segment: IRumTimelineSupplementSegment, index: number) {
      const panel = segment.panel;
      const text = segment.label ? `${segment.label} ${segment.text}` : segment.text;
      if (!panel) {
        return (
          <span
            key={`segment-${index}`}
            class='supplement-segment'
          >
            <RumEllipsisText
              class='supplement-value'
              v-overflow-tips={{ placement: 'bottom' }}
              mode={props.ellipsis}
              text={text}
            />
          </span>
        );
      }
      return (
        <span
          key={`segment-${index}`}
          class='supplement-segment is-interactive'
          v-tippy={{
            appendTo: () => document.body,
            arrow: false,
            content: () => renderPanel(panel),
            delay: 300,
            interactive: true,
            maxWidth: 'none',
            offset: [0, 4],
            placement: 'bottom-start',
            theme: panel.kind === 'selector' ? SELECTOR_PANEL_THEME : SCRIPT_PANEL_THEME,
          }}
          onClick={(event: MouseEvent) => event.stopPropagation()}
        >
          {/* 完整内容由悬浮面板承载，不再叠加溢出提示，省略方式仍跟随顶部切换 */}
          <RumEllipsisText
            class='supplement-value'
            mode={props.ellipsis}
            text={text}
          />
        </span>
      );
    }

    function renderSupplement() {
      const segments = props.data.supplement;
      if (!segments.length) return null;
      return (
        <>
          <i
            class='icon-monitor icon-mc-copy supplement-copy'
            v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
            onClick={handleCopy}
          />
          {/* 单一纯文本段保留省略与溢出提示，交互段与多段完整展示（悬浮面板承载完整内容） */}
          {segments.length === 1 && !segments[0].panel ? (
            <RumEllipsisText
              class='supplement-text'
              v-overflow-tips={{ placement: 'bottom' }}
              mode={props.ellipsis}
              text={getSupplementText()}
            />
          ) : (
            <span class='supplement-segments'>
              {segments.map((segment, index) => [
                index > 0 ? (
                  <span
                    key={`divider-${index}`}
                    class='supplement-divider'
                  >
                    |
                  </span>
                ) : null,
                renderSupplementSegment(segment, index),
              ])}
            </span>
          )}
        </>
      );
    }

    return () => {
      const { data } = props;
      const trace = data.trace;
      return (
        <div
          class={{
            'timeline-span-row': true,
            'is-current': data.isCurrent,
            'is-clickable': !data.isCurrent,
            'is-error': data.error,
            'is-located': data.isCurrent && props.locateActive,
            'is-match': data.isMatch,
            'is-match-active': data.isMatch && data.spanId === props.activeMatchSpanId,
          }}
          data-span-id={data.spanId}
          data-trace-id={data.traceId || undefined}
          onClick={handleRowClick}
        >
          {/* 当前行：点击「定位当前」后才展示的蓝色定位标识，旗标伸出表格左缘（由卡片允许溢出承载） */}
          {data.isCurrent && props.locateActive ? (
            <span class='current-flag'>
              {t('当前')}
              <span class='current-flag-dot' />
            </span>
          ) : null}
          <span class='col-time'>{data.timeText}</span>
          <div
            class='col-name'
            data-ellipsis-container
          >
            {renderTreeGutter()}
            {data.icon ? (
              <img
                class='row-icon'
                alt=''
                src={data.icon}
              />
            ) : null}
            <RumEllipsisText
              class={['row-title', { 'is-fixed': !!data.titleTarget }]}
              v-overflow-tips={{ placement: 'bottom' }}
              mode={props.ellipsis}
              text={data.title}
            />
            {/* click 类型 Action 的操作元素紧跟名称后单独展示：尖括号固定展示，仅内容随省略方式联动 */}
            {data.titleTarget ? (
              <span class='row-title-target'>
                <span class='target-bracket is-left'>&lt;</span>
                <RumEllipsisText
                  class='target-text'
                  v-overflow-tips={{ placement: 'bottom' }}
                  mode={props.ellipsis}
                  text={data.titleTarget}
                />
                <span class='target-bracket is-right'>&gt;</span>
              </span>
            ) : null}
            {renderChips()}
            {trace ? (
              <span
                class='row-trace'
                onClick={(event: MouseEvent) => {
                  event.stopPropagation();
                  emit('traceClick', trace);
                }}
              >
                Trace
                <i class='icon-monitor icon-Jump' />
              </span>
            ) : null}
          </div>
          <div class='col-fold'>{renderFolds()}</div>
          <div class='col-supplement'>{renderSupplement()}</div>
          <span class='col-size'>{data.sizeText}</span>
          <span class='col-duration'>{data.durationText}</span>
        </div>
      );
    };
  },
});
