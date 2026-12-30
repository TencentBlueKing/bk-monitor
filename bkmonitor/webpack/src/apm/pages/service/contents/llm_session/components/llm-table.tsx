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
import { Component, Prop } from 'vue-property-decorator';
import { Component as tsc } from 'vue-tsx-support';

import { copyText } from 'monitor-common/utils/utils';
import TableSkeleton from 'monitor-pc/components/skeleton/table-skeleton';

import { EMPTY_TEXT } from '../constants';

import type { IIoSummaryCell, ILlmColumn, ITokensCell, LlmRow, LlmStatus } from '../typings';

import './llm-table.scss';

interface ILlmTableEvents {
  onScrollEnd: () => void;
  onSessionIdClick: (row: LlmRow) => void;
  onSortChange: (payload: { order: string; prop: string }) => void;
  onTraceCountClick: (sessionId: string) => void;
  onTraceIdClick: (traceId: string) => void;
}

interface ILlmTableProps {
  columns: ILlmColumn[];
  data: LlmRow[];
  loading?: boolean;
  maxHeight?: number | string;
  scrollLoading?: boolean;
}

/** 会话视角与 Trace 视角共用表格，按列定义的 cellType 渲染单元格。 */
@Component
export default class LlmTable extends tsc<ILlmTableProps, ILlmTableEvents> {
  @Prop({ default: () => [], type: Array }) columns: ILlmColumn[];
  @Prop({ default: () => [], type: Array }) data: LlmRow[];
  @Prop({ default: false, type: Boolean }) loading: boolean;
  @Prop({ default: false, type: Boolean }) scrollLoading: boolean;
  @Prop({ type: [Number, String] }) maxHeight: number | string;

  handleScrollEnd() {
    this.$emit('scrollEnd');
  }

  handleSortChange(payload: { order: string; prop: string }) {
    this.$emit('sortChange', payload);
  }

  handleIdClick(column: ILlmColumn, row: LlmRow) {
    if (column.id === 'sessionId') {
      this.$emit('sessionIdClick', row);
    } else if ('traceId' in row) {
      this.$emit('traceIdClick', row.traceId);
    }
  }

  clipTooltipContent(value: string) {
    if (!value) return EMPTY_TEXT;
    if (value.length <= 200) return value;
    return `${value.substring(0, 200)}...`;
  }

  handleCopyIoText(event: Event, text: string) {
    event.preventDefault();
    event.stopPropagation();
    if (!text) return;
    copyText(text, msg => {
      this.$bkMessage({
        message: msg,
        theme: 'error',
      });
    });
    this.$bkMessage({
      message: this.$t('复制成功'),
      theme: 'success',
    });
  }

  /** 单元格分发。取值字段与列 id 一致，值均已在数据转换阶段格式化完成 */
  renderCell(column: ILlmColumn, row: LlmRow) {
    const value = row[column.id];
    switch (column.cellType) {
      case 'link': {
        if (!value || value === EMPTY_TEXT) return <span class='llm-table-text'>{EMPTY_TEXT}</span>;
        return (
          <bk-button
            class='llm-table-id-link'
            theme='primary'
            text
            onClick={() => this.handleIdClick(column, row)}
          >
            <span
              class='llm-table-text'
              v-bk-overflow-tips={{ content: value || EMPTY_TEXT }}
            >
              {value || EMPTY_TEXT}
            </span>
          </bk-button>
        );
      }
      case 'countLink':
        return (
          <bk-button
            class='llm-table-link llm-table-text'
            disabled={!row.sessionId || row.sessionId === EMPTY_TEXT}
            theme='primary'
            title={this.$tc('查看关联 Trace')}
            text
            onClick={() => this.$emit('traceCountClick', row.sessionId)}
          >
            {value || EMPTY_TEXT}
          </bk-button>
        );
      case 'duration':
        return <span class='llm-table-text'>{value || EMPTY_TEXT}</span>;
      case 'tokens':
      case 'tokensBadge':
        return this.renderTokensBadge(value as ITokensCell);
      case 'status':
        return this.renderStatus(value as '' | LlmStatus);
      case 'ioSummary':
        return this.renderIoSummary(value as IIoSummaryCell);
      default:
        return (
          <span
            class='llm-table-text'
            v-bk-overflow-tips={{ content: this.clipTooltipContent(value as string) }}
          >
            {value || EMPTY_TEXT}
          </span>
        );
    }
  }

  /** 输入 / 输出摘要：两侧各自缩略，中间箭头分隔；悬停弹出完整内容，超出 5 行滚动，可复制 */
  renderIoSummary(ioSummary: IIoSummaryCell) {
    const input = ioSummary?.input || EMPTY_TEXT;
    const output = ioSummary?.output || EMPTY_TEXT;
    return (
      <bk-popover
        width={597}
        class='llm-table-io-popover-trigger'
        tippy-options={{
          animateFill: false,
          animation: false,
          arrow: false,
          delay: [500, 0],
          hideOnClick: false,
          interactive: true,
        }}
        max-width={597}
        placement='top'
        theme='light padding-0 llm-table-io'
        transfer
      >
        <div class='llm-table-io-summary'>
          <span class='io-text'>{input}</span>
          <i class='icon-monitor icon-next-one io-arrow' />
          <span class='io-text'>{output}</span>
        </div>
        <div
          class='llm-table-io-popover'
          slot='content'
        >
          {this.renderIoPopoverSection(this.$t('输入') as string, input)}
          {this.renderIoPopoverSection(this.$t('输出') as string, output)}
        </div>
      </bk-popover>
    );
  }

  /** 弹层内的输入 / 输出分区：标题 + 最多 5 行正文 + 复制 */
  renderIoPopoverSection(title: string, content: string) {
    return (
      <div class='io-popover-section'>
        <div class='io-popover-title'>{title}</div>
        <div class='io-popover-box'>
          <div class='io-popover-text'>{content}</div>
          <i
            class='icon-monitor icon-mc-copy io-popover-copy'
            onClick={(event: Event) => this.handleCopyIoText(event, content)}
          />
        </div>
      </div>
    );
  }

  /** 状态：圆点 + 文案。success 成功 / error 失败，非法值回退占位 */
  renderStatus(status: '' | LlmStatus) {
    if (status !== 'success' && status !== 'error') {
      return <span class='llm-table-text'>{EMPTY_TEXT}</span>;
    }
    return (
      <span class='llm-table-status'>
        <span class={['llm-table-status-dot', `is-${status}`]} />
        <span>{status === 'success' ? this.$t('成功') : this.$t('失败')}</span>
      </span>
    );
  }

  /** Tokens 徽标：左侧为总量，右侧标签内分别是输入与输出 */
  renderTokensBadge(tokens: ITokensCell) {
    return (
      <div class='llm-table-tokens-badge'>
        <span class='tokens-total'>{tokens.totalText}</span>
        <span class='tokens-tag'>
          <i class='icon-monitor icon-mc-ai-input tokens-tag-icon' />
          <span class='tokens-tag-value'>{tokens.inputText}</span>
          <span class='tokens-tag-divider' />
          <i class='icon-monitor icon-mc-ai-output tokens-tag-icon is-output' />
          <span class='tokens-tag-value is-output'>{tokens.outputText}</span>
        </span>
      </div>
    );
  }

  renderColumn(column: ILlmColumn) {
    return (
      <bk-table-column
        key={column.id}
        width={column.width}
        label={column.label}
        minWidth={column.minWidth}
        prop={column.sortField}
        scopedSlots={{ default: ({ row }) => this.renderCell(column, row as LlmRow) }}
        sortable={column.sortField ? 'custom' : false}
      />
    );
  }

  render() {
    return (
      <div class='llm-table'>
        {this.loading ? (
          <TableSkeleton
            class='llm-table-skeleton'
            type={2}
          />
        ) : (
          <bk-table
            scroll-loading={{
              isLoading: this.scrollLoading,
              size: 'mini',
              theme: 'info',
              icon: 'circle-2-1',
              placement: 'right',
            }}
            data={this.data}
            max-height={this.maxHeight}
            outer-border={false}
            row-key='key'
            on-scroll-end={this.handleScrollEnd}
            on-sort-change={this.handleSortChange}
          >
            {this.$slots.empty && <div slot='empty'>{this.$slots.empty}</div>}
            {this.columns.map(column => this.renderColumn(column))}
          </bk-table>
        )}
      </div>
    );
  }
}
