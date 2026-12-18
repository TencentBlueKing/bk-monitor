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

import { copyText as copyToClipboard } from 'monitor-common/utils/utils';
import { Message } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import CollapseArrayCell from '../../../components/rum-explore-table/components/collapse-array-cell/collapse-array-cell';
import { SELECTOR_PANEL_THEME, SelectorPanel } from '../../../components/supplement-panel/selector-panel';
import { EMPTY_TEXT } from '../../registry/card-registry';

import type { IRumKeyInfoRowVM } from '../../typings';

import './key-info-list.scss';

/**
 * 关键信息横向键值行：label：value 平铺，值与值间隔固定，支持等宽字体与复制。
 * 传入 keyInfoRowsPerColumn 时按每列固定行数分列（Action 的「操作信息」），
 * 传入 stacked 时每行独占一行纵向堆叠（Error 的「异常信息」），
 * 独占整行的字段（操作元素选择器）落到网格下方，悬浮展开完整 Selector 面板。
 */
export default defineComponent({
  name: 'RumKeyInfoList',
  props: {
    rows: {
      type: Array as PropType<IRumKeyInfoRowVM[]>,
      default: () => [],
    },
    /** 每列排布的行数，缺省时按整行平铺换行 */
    rowsPerColumn: {
      type: Number,
      default: 0,
    },
    /** 每行独占一行纵向堆叠展示（Error 的「异常信息」） */
    stacked: {
      type: Boolean,
      default: false,
    },
  },
  setup(props) {
    const { t } = useI18n();

    /** 供模板读取的行集合：分列时先排网格行，独占整行的行落到下方 */
    const gridRows = computed(() => (props.rowsPerColumn ? props.rows.filter(row => !row.fullWidth) : props.rows));
    const fullWidthRows = computed(() => (props.rowsPerColumn ? props.rows.filter(row => row.fullWidth) : []));

    /**
     * 纵向堆叠时的分带：相邻且 band 标识相同的行合并成一条横向带，未标识的行各自独占一行。
     * 非堆叠模式（平铺换行）下每行独立成组，行为与既有一致。
     */
    const stackedGroups = computed<IRumKeyInfoRowVM[][]>(() => {
      const groups: IRumKeyInfoRowVM[][] = [];
      for (const row of props.rows) {
        const lastGroup = groups[groups.length - 1];
        if (props.stacked && row.band && lastGroup?.length && lastGroup[0].band === row.band) {
          lastGroup.push(row);
        } else {
          groups.push([row]);
        }
      }
      return groups;
    });

    /** 复制取值：失败时提示错误，成功提示「复制成功」 */
    function handleCopy(value: string) {
      let success = true;
      copyToClipboard(value, msg => {
        Message({ message: msg, theme: 'error' });
        success = false;
      });
      success && Message({ theme: 'success', message: t('复制成功') });
    }

    /** 选择器按顶层 > 切分并包裹尖括号，段内空格（如 ::shadow）保持原样，避免破坏选择器语义 */
    const segmentValues = (selector: string) =>
      selector
        .split('>')
        .map(value => value.trim())
        .filter(Boolean)
        .map(value => `<${value}>`);

    /** 生成选择器悬浮面板内容：复用链路上下文同款 Selector 面板，每次取内容都重新渲染 */
    function renderSelectorPanel(panel: NonNullable<IRumKeyInfoRowVM['panel']>) {
      const container = document.createElement('div');
      /** 全局 JSX.Element 与 RootRenderFunction 的 VNode 在 key 定义上不一致，这里收窄为 VNode */
      render(
        (
          <SelectorPanel
            path={panel.path}
            selector={panel.selector}
          />
        ) as unknown as VNode,
        container
      );
      return container;
    }

    /** 行取值：选择器走分段折叠 + 悬浮面板，其余按文本（可选等宽）展示 */
    function renderValue(row: IRumKeyInfoRowVM) {
      const panel = row.panel;
      if (panel) {
        return (
          <span
            class='key-info-selector'
            v-tippy={{
              appendTo: () => document.body,
              arrow: false,
              content: () => renderSelectorPanel(panel),
              delay: 300,
              interactive: true,
              maxWidth: 'none',
              offset: [0, 4],
              placement: 'bottom-start',
              theme: SELECTOR_PANEL_THEME,
            }}
          >
            <CollapseArrayCell
              v-slots={{ collapseTag: (count: number) => <>+{count}</> }}
              ellipsisClass=''
              // 折叠标识的提示由外层 Selector 面板接管，避免同时弹出两个悬浮层
              ellipsisTippyOptions={{ trigger: 'manual' }}
              minVisibleCount={1}
              separator=''
              values={segmentValues(panel.selector)}
              clickable
            />
          </span>
        );
      }
      return (
        <span
          class={[
            'key-info-value',
            {
              'is-mono': row.mono,
              'is-link': row.link,
              'is-strong': row.strong,
              'is-muted': row.muted,
              'is-emphasize': row.emphasize,
            },
          ]}
          v-overflow-tips={{ placement: 'bottom' }}
          onClick={row.onClick}
        >
          {row.value || EMPTY_TEXT}
        </span>
      );
    }

    const renderItem = (row: IRumKeyInfoRowVM) => (
      <div
        key={row.key}
        class={['key-info-item', { 'is-full': row.fullWidth }]}
      >
        <span class='key-info-label'>{row.label}</span>
        {renderValue(row)}
        {row.copy && row.value ? (
          <i
            class='icon-monitor icon-mc-copy key-info-copy'
            v-bk-tooltips={{ content: t('复制') }}
            onClick={() => handleCopy(row.value)}
          />
        ) : null}
        {row.action ? (
          <button
            class='key-info-action'
            type='button'
            onClick={row.action.onClick}
          >
            {row.action.label}
          </button>
        ) : null}
      </div>
    );

    return () =>
      props.rows.length ? (
        <div
          style={{ '--key-info-rows-per-column': String(props.rowsPerColumn || 1) }}
          class={['rum-key-info-list', { 'is-columns': !!props.rowsPerColumn, 'is-stacked': props.stacked }]}
        >
          {props.rowsPerColumn ? (
            <div class='key-info-grid'>{gridRows.value.map(renderItem)}</div>
          ) : (
            stackedGroups.value.map(group =>
              group.length > 1 ? (
                <div
                  key={group[0].key}
                  class='key-info-band'
                >
                  {group.map(renderItem)}
                </div>
              ) : (
                renderItem(group[0])
              )
            )
          )}
          {fullWidthRows.value.map(renderItem)}
        </div>
      ) : null;
  },
});
