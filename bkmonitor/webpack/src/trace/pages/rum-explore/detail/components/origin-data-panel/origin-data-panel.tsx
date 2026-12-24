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
import { computed, defineComponent, nextTick, onBeforeUnmount, shallowRef, useTemplateRef, watch } from 'vue';
import type { PropType } from 'vue';

import { Input } from 'bkui-vue';
import { EnlargeLine } from 'bkui-vue/lib/icon';
import { useI18n } from 'vue-i18n';
import VueJsonPretty from 'vue-json-pretty';

import FieldTypeIcon from '../../../../trace-explore/components/field-type-icon';
import { useHoverInfo } from '../../composables/use-hover-info';
import HoverInfo from '../hover-info/hover-info';
import EmptyStatus, { type EmptyStatusOperationType } from '@/components/empty-status/empty-status';

import type { IRumOriginBlockVM, IRumOriginRowVM } from '../../typings';

import './origin-data-panel.scss';
import 'vue-json-pretty/lib/styles.css';

/** Key 列默认宽度占所在行宽的比例，未拖拽时生效（拖拽结果不持久化） */
const DEFAULT_KEY_WIDTH_RATIO = 0.4;
/** Key 列拖拽下限，避免拖到 0 后 Key 完全不可见 */
const MIN_KEY_WIDTH = 200;
/** 设计稿约定的 Key 列最大宽度 */
const MAX_KEY_WIDTH = 560;

/** 原始值的运行时类型映射到检索侧的字段类型，直接复用 FieldTypeIcon 的图标与配色 */
const VALUE_TYPE_TO_FIELD_TYPE: Record<IRumOriginRowVM['valueType'], string> = {
  number: 'long',
  string: 'keyword',
  boolean: 'boolean',
  object: 'object',
};

/** 值是否为 JSON 文本，是则该行支持「格式化」切换展示 */
function isJsonValue(value: string): boolean {
  try {
    return typeof JSON.parse(value) === 'object';
  } catch {
    return false;
  }
}

/** Events 折叠块标识：与 useOriginData 产出的块 key 对齐，「点击定位」据此展开并滚动到该块 */
const EVENTS_BLOCK_KEY = 'events';

/**
 * 原始数据面板：Span / Attributes / Resource / Links / Events 五个折叠块。
 * Links 按 trace_id 分组，Events 按事件名分组，Events 支持按键或值搜索过滤。
 */
export default defineComponent({
  name: 'RumOriginDataPanel',
  props: {
    blocks: {
      type: Array as PropType<IRumOriginBlockVM[]>,
      default: () => [],
    },
    /** 各折叠块独立的搜索关键字，按 block.key 索引（当前 Attributes / Events 支持） */
    keywords: {
      type: Object as PropType<Record<string, string>>,
      default: () => ({}),
    },
    /**
     * 定位信号：值每递增一次，就展开 Events 块及其全部折叠分组并滚动过去。
     * 由「堆栈信息：点击定位」触发，用递增计数而非布尔量保证连续点击都能重新定位。
     */
    locateSignal: {
      type: Number,
      default: 0,
    },
  },
  emits: {
    /** 更新某个折叠块的块内搜索关键字 */
    'update:keyword': (_blockKey: string, _value: string) => true,
    /** 点击某一行的「添加为检索条件」 */
    conditionAdd: (_key: string, _value: string) => true,
    /** 点击某一行的复制 */
    copy: (_value: string) => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    const hoverInfoRef = useTemplateRef<HTMLDivElement>('hoverInfo');
    /** 配置了通用解释的 Key 悬浮时展示 hover-info 卡片，无 hover 数据的 Key 不加事件 */
    const { hoverBindings, hoverData } = useHoverInfo();

    /** 展开的折叠块，默认展开 Attributes 与 Events 块，其余收起 */
    const expandedKeys = shallowRef<Set<string>>(new Set(['attributes', 'events']));
    /** 收起的二级分组（Links 按 trace_id、Events 按事件名），默认全部展开 */
    const collapsedGroups = shallowRef<Set<string>>(new Set());
    /** 已切换为「格式化」展示的 JSON 行，未记录的行默认以原文展示 */
    const jsonRows = shallowRef<Set<string>>(new Set());
    /** Key 列宽度：按折叠块独立记录，分隔线拖拽只影响所在折叠块，不持久化 */
    const blockWidths = shallowRef<Record<string, number>>({});
    /** 指针悬停在分隔线上的折叠块 key */
    const hoveredBlockKey = shallowRef<string | null>(null);
    /** 正在拖拽分隔线的折叠块 key，拖拽期间保持该块分隔线高亮 */
    const dragBlockKey = shallowRef<string | null>(null);
    /** 当前高亮的折叠块：hover 分隔线或拖拽该块时块内所有行分隔线同步变蓝 */
    const activeDividerBlockKey = computed(() => dragBlockKey.value ?? hoveredBlockKey.value);
    let dragStartX = 0;
    let dragStartWidth = 0;

    /** Key 列宽度：按所在折叠块取内存记录，未拖拽过时返回 null 交由样式回退默认比例 */
    const blockWidthOf = (blockKey: string) => blockWidths.value[blockKey] ?? null;

    /** Key 列样式：拖拽过则用像素宽度，否则默认占所在行 40% 并收敛到拖拽区间，避免宽屏下默认宽超过上限后首次拖拽跳变 */
    const blockKeyStyleOf = (blockKey: string) => {
      const width = blockWidthOf(blockKey);
      return {
        width:
          width == null
            ? `clamp(${MIN_KEY_WIDTH}px, ${DEFAULT_KEY_WIDTH_RATIO * 100}%, ${MAX_KEY_WIDTH}px)`
            : `${width}px`,
      };
    };

    /** 拖拽分隔线调整所在折叠块 Key 列宽：限制在 [MIN_KEY_WIDTH, MAX_KEY_WIDTH] 区间内 */
    function handleDividerDrag(event: MouseEvent) {
      const blockKey = dragBlockKey.value;
      if (!blockKey) return;
      const width = dragStartWidth + event.clientX - dragStartX;
      blockWidths.value = {
        ...blockWidths.value,
        [blockKey]: Math.min(MAX_KEY_WIDTH, Math.max(MIN_KEY_WIDTH, width)),
      };
    }

    function stopDividerDrag() {
      document.removeEventListener('mousemove', handleDividerDrag);
      document.removeEventListener('mouseup', stopDividerDrag);
      document.body.style.userSelect = '';
      dragBlockKey.value = null;
    }

    /** 按下分隔线进入拖拽：拖拽期间禁用文本选中，松开或组件卸载时统一解绑 */
    function startDividerDrag(event: MouseEvent, blockKey: string) {
      event.preventDefault();
      // 未拖拽过时记录值为 null，此时取 Key 列实际渲染宽度作为拖拽起点，保证从当前比例平滑过渡
      const recordedWidth = blockWidthOf(blockKey);
      const keyEl = (event.currentTarget as HTMLElement).previousElementSibling as HTMLElement | null;
      dragStartX = event.clientX;
      dragStartWidth = recordedWidth ?? keyEl?.getBoundingClientRect().width ?? 0;
      dragBlockKey.value = blockKey;
      document.body.style.userSelect = 'none';
      document.addEventListener('mousemove', handleDividerDrag);
      document.addEventListener('mouseup', stopDividerDrag);
    }

    onBeforeUnmount(stopDividerDrag);

    /** 展开/收起整个折叠块，整条块头均可点击（cursor: pointer 见 scss） */
    function toggleBlock(key: string) {
      const next = new Set(expandedKeys.value);
      next.has(key) ? next.delete(key) : next.add(key);
      expandedKeys.value = next;
      if (!next.has(key)) {
        if (hoveredBlockKey.value === key) hoveredBlockKey.value = null;
        if (dragBlockKey.value === key) dragBlockKey.value = null;
      }
    }

    /** 展开/收起块内的二级分组（Links / Events） */
    function toggleGroup(key: string) {
      const next = new Set(collapsedGroups.value);
      next.has(key) ? next.delete(key) : next.add(key);
      collapsedGroups.value = next;
    }

    /** 搜索无匹配空状态：点击「清空筛选条件」时仅清空当前折叠块关键字 */
    function handleEmptyOperation(blockKey: string, type: EmptyStatusOperationType) {
      if (type !== 'clear-filter') return;
      emit('update:keyword', blockKey, '');
    }

    /** 切换单行 JSON 值的「格式化 / 原文」展示 */
    function toggleFormat(rowId: string) {
      const next = new Set(jsonRows.value);
      next.has(rowId) ? next.delete(rowId) : next.add(rowId);
      jsonRows.value = next;
    }

    /** 面板根节点，供「点击定位」在展开后查询 Events 块并滚动 */
    const panelRef = shallowRef<HTMLElement | null>(null);

    /**
     * 定位信号变化：展开 Events 块与其全部折叠分组，待渲染完成后滚动到 Events 块。
     * 展开后块体才渲染出来，故下一帧再查询目标元素。
     */
    watch(
      () => props.locateSignal,
      signal => {
        if (!signal) return;
        const eventsBlock = props.blocks.find(block => block.key === EVENTS_BLOCK_KEY);
        if (!eventsBlock) return;
        expandedKeys.value = new Set(expandedKeys.value).add(EVENTS_BLOCK_KEY);
        collapsedGroups.value = new Set();
        nextTick(() => {
          const target = panelRef.value?.querySelector<HTMLElement>(`[data-origin-block="${EVENTS_BLOCK_KEY}"]`);
          target?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        });
      }
    );

    /**
     * 渲染一行键值
     * @param index 行在所属块/分组内的序号，用于斑马纹，并参与行内状态 id 的构成
     * @param idPrefix 行内状态（格式化开关）的命名空间：普通块用 block.key、分组内用 groupKey，
     *                 避免不同块中同名 key 的行互相串状态
     * @param blockKey 行所属折叠块 key，用于分隔线 hover / 拖拽高亮归属当前块
     */
    function renderRow(row: IRumOriginRowVM, index: number, idPrefix: string, blockKey: string) {
      const rowId = `${idPrefix}_${row.key}_${index}`;
      const isJson = isJsonValue(row.value);
      const showJson = jsonRows.value.has(rowId);
      /** Key 展示「中文别名 + (原始字段名)」，无别名时只展示字段名 */
      const keyContent = row.alias ? (
        <>
          <span class='key-alias'>{row.alias}</span>
          <span class='key-name'>{`(${row.key})`}</span>
        </>
      ) : (
        <span class='key-name'>{row.key}</span>
      );
      return (
        <div
          key={rowId}
          class={{ 'origin-row': true, 'is-odd': index % 2 === 0 }}
        >
          <div
            class='row-key'
            style={blockKeyStyleOf(blockKey)}
          >
            {row.valueType === 'boolean' ? (
              /* 布尔类型按设计稿改紫色配色：局部覆盖，不改动共享 FieldTypeIcon */
              <i
                class='icon-monitor icon-buer origin-boolean-icon'
                v-bk-tooltips={{ content: t('布尔'), placement: 'bottom' }}
              />
            ) : (
              /* 行高 20px、类型图标 14px，下沉 3px 使图标与右侧文本首行视觉居中 */
              <FieldTypeIcon
                style='margin-top: 3px;'
                tooltipPlacement='bottom'
                type={VALUE_TYPE_TO_FIELD_TYPE[row.valueType]}
              />
            )}
            {row.hover ? (
              <span
                class='key-text has-hover'
                {...hoverBindings(hoverInfoRef.value, row.hover)}
              >
                {keyContent}
              </span>
            ) : (
              <span
                class='key-text'
                v-overflow-tips={{ placement: 'bottom' }}
              >
                {keyContent}
              </span>
            )}
          </div>
          {/* 分隔线：仅 hover 分隔线或拖拽当前折叠块时整列变蓝，可拖拽调整所在折叠块 Key 列宽 */}
          <span
            class='row-divider'
            onMouseenter={() => {
              hoveredBlockKey.value = blockKey;
            }}
            onMouseleave={() => {
              if (hoveredBlockKey.value === blockKey) hoveredBlockKey.value = null;
            }}
            onMousedown={event => startDividerDrag(event, blockKey)}
          />
          {/* 值优先展示按字段元信息格式化后的 displayValue（枚举别名 / 单位换算 / 时间），检索条件回传与复制仍用 row.value 的原始值 */}
          <div class='row-value'>
            <div class='row-operator'>
              {isJson ? (
                <i
                  class='icon-monitor icon-code'
                  v-bk-tooltips={{ content: t('格式化'), placement: 'bottom' }}
                  onClick={() => toggleFormat(rowId)}
                />
              ) : null}
              {/* 回传 originKey：嵌套块里 row.key 只是末级字段名，检索条件需要完整路径 */}
              <EnlargeLine
                class='icon-add-query'
                v-bk-tooltips={{ content: t('检索'), placement: 'bottom' }}
                onClick={() => emit('conditionAdd', row.originKey, row.value)}
              />
              <i
                class='icon-monitor icon-mc-copy'
                v-bk-tooltips={{ content: t('复制'), placement: 'bottom' }}
                onClick={() => emit('copy', row.value)}
              />
            </div>
            <div class='value-text'>
              {isJson && showJson ? <VueJsonPretty data={JSON.parse(row.value)} /> : row.displayValue || '--'}
            </div>
          </div>
        </div>
      );
    }

    /** 渲染一个折叠块：块头（标题 / 摘要 / 搜索框）+ 展开后的键值行或二级分组 */
    function renderBlock(block: IRumOriginBlockVM) {
      const expanded = expandedKeys.value.has(block.key);
      const keyword = (props.keywords[block.key] ?? '').trim();
      /** 搜索态下所有行都被过滤时展示空状态，避免只剩块头 */
      const hasVisibleRows = !!block.rows?.length || !!block.groups?.some(group => group.rows.length);
      return (
        <div
          key={block.key}
          class={{
            'origin-block': true,
            'is-expanded': expanded,
            'is-divider-active': activeDividerBlockKey.value === block.key,
          }}
          data-origin-block={block.key}
        >
          <div
            class='block-head'
            onClick={() => toggleBlock(block.key)}
          >
            <span class='block-title'>
              <i class={`title-arrow icon-monitor ${expanded ? 'icon-mc-arrow-down' : 'icon-mc-arrow-right'}`} />
              {block.title}
            </span>
            {expanded ? null : (
              <span
                class='block-summary'
                title={block.summary}
              >
                {block.summary}
              </span>
            )}
            {expanded && block.searchable ? (
              // 块头整行可点击收起，这里包一层拦截冒泡，避免在搜索框内点击/清空时误收起整个块
              <span
                class='block-search'
                onClick={e => {
                  e.stopPropagation();
                }}
              >
                <Input
                  modelValue={props.keywords[block.key] ?? ''}
                  placeholder={t('搜索')}
                  type='search'
                  size='small'
                  behavior='simplicity'
                  clearable
                  showClearOnlyHover={false}
                  onUpdate:modelValue={(value: string) => emit('update:keyword', block.key, value)}
                />
              </span>
            ) : null}
          </div>
          {expanded ? (
            <div class='block-body'>
              {keyword && !hasVisibleRows ? (
                <EmptyStatus
                  class='origin-empty'
                  type='search-empty'
                  onOperation={(type: EmptyStatusOperationType) => handleEmptyOperation(block.key, type)}
                />
              ) : (
                <>
                  {block.rows?.map((row, index) => renderRow(row, index, block.key, block.key))}
                  {block.groups?.map(group => {
                    const groupKey = `${block.key}_${group.name}`;
                    const collapsed = collapsedGroups.value.has(groupKey);
                    return (
                      <div
                        key={groupKey}
                        class='origin-group'
                      >
                        <div
                          class='group-head'
                          onClick={() => toggleGroup(groupKey)}
                        >
                          <i class={['group-arrow', 'icon-monitor', collapsed ? 'icon-arrow-right' : 'icon-arrow-down']} />
                          {group.name}
                        </div>
                        {collapsed ? null : group.rows.map((row, index) => renderRow(row, index, groupKey, block.key))}
                      </div>
                    );
                  })}
                </>
              )}
            </div>
          ) : null}
        </div>
      );
    }

    return () => (
      <div
        ref={panelRef}
        class='rum-origin-data-panel'
      >
        {props.blocks.map(renderBlock)}

        <div style='display: none'>
          <div ref='hoverInfo'>
            <HoverInfo data={hoverData.value} />
          </div>
        </div>
      </div>
    );
  },
});
