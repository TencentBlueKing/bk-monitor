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
import { computed, defineComponent, shallowRef } from 'vue';
import type { PropType } from 'vue';

import { Checkbox, Radio, SearchSelect } from 'bkui-vue';
import { useI18n } from 'vue-i18n';

import { RumTimelineEllipsisEnum, RumTimelineFilterCategoryEnum, RumTimelineSortEnum } from '../../constants';

import type { RumTimelineEllipsisType, RumTimelineFilterCategoryType, RumTimelineSortType } from '../../typings';
import type { ISearchItem, ISearchValue } from 'bkui-vue/lib/search-select/utils';

import './timeline-filter-bar.scss';

/** 快捷筛选类别与文案，顺序即胶囊按钮的展示顺序 */
const CATEGORY_OPTIONS: { id: RumTimelineFilterCategoryType; label: string }[] = [
  { id: RumTimelineFilterCategoryEnum.ALL, label: window.i18n.t('全部') },
  { id: RumTimelineFilterCategoryEnum.ACTION, label: window.i18n.t('动作') },
  { id: RumTimelineFilterCategoryEnum.SLOW_NODE, label: window.i18n.t('慢节点') },
  { id: RumTimelineFilterCategoryEnum.REQUEST, label: window.i18n.t('请求') },
  { id: RumTimelineFilterCategoryEnum.ERROR, label: window.i18n.t('错误') },
  { id: RumTimelineFilterCategoryEnum.THIRD_PARTY, label: window.i18n.t('第三方资源') },
];

/**
 * 省略方式选项：图标取自 monitor-icons 的 icon-a-Property1xx 字形，渲染时按当前文字色着色。
 * 顺序即胶囊按钮的展示顺序，省略头部为设计稿默认选中项。
 */
const ELLIPSIS_OPTIONS: { icon: string; id: RumTimelineEllipsisType; label: string }[] = [
  {
    id: RumTimelineEllipsisEnum.END,
    label: window.i18n.t('省略尾部'),
    icon: 'icon-a-Property1ab',
  },
  {
    id: RumTimelineEllipsisEnum.MIDDLE,
    label: window.i18n.t('省略中间'),
    icon: 'icon-a-Property1az',
  },
  {
    id: RumTimelineEllipsisEnum.START,
    label: window.i18n.t('省略头部'),
    icon: 'icon-a-Property1yz',
  },
];

/** 排序胶囊的两个方向与图标，顺序即展示顺序 */
const SORT_OPTIONS: { icon: string; id: RumTimelineSortType; label: string }[] = [
  { id: RumTimelineSortEnum.DESC, icon: 'icon-jiangxu', label: window.i18n.t('降序') },
  { id: RumTimelineSortEnum.ASC, icon: 'icon-shengxu', label: window.i18n.t('升序') },
];

/**
 * 链路上下文 / 会话事件时间轴顶部的工具栏：排序、省略方式、折叠开关与快捷键筛选。
 * 纯展示组件，搜索与筛选状态由 useTraceContext 维护。
 */
export default defineComponent({
  name: 'TimelineFilterBar',
  props: {
    /** 检索维度：会话时间轴排序的是多个 View，链路上下文的省略方式与折叠针对事件，两种维度都需要 */
    scope: {
      type: String as PropType<'session' | 'view'>,
      required: true,
    },
    /** 时间轴总耗时，取接口 duration 格式化后的文案，为空时不展示 */
    durationText: {
      type: String,
      default: '',
    },
    /** 搜索取值（SearchSelect 模型）：Action ID 精确匹配、Span 名称模糊匹配 */
    searchValues: {
      type: Array as PropType<ISearchValue[]>,
      default: () => [],
    },
    /** 搜索框可选 Key：Action ID / Span 名称 */
    searchData: {
      type: Array as PropType<ISearchItem[]>,
      default: () => [],
    },
    /** 命中项数量，0 时不展示翻页控件 */
    matchCount: {
      type: Number,
      default: 0,
    },
    /** 当前定位到的命中序号（0 起），展示为 n / total */
    activeMatchIndex: {
      type: Number,
      default: 0,
    },
    category: {
      type: String as PropType<RumTimelineFilterCategoryType>,
      default: RumTimelineFilterCategoryEnum.ALL,
    },
    /** 排序方向：正序 / 倒序，排序结果由 useTraceContext 提供 */
    sort: {
      type: String as PropType<RumTimelineSortType>,
      default: RumTimelineSortEnum.ASC,
    },
    /** 是否合并相邻的同名同类事件 */
    collapseSameTypes: {
      type: Boolean,
      default: true,
    },
    /** 是否收起 Action 关联的子事件 */
    collapseActionChildren: {
      type: Boolean,
      default: true,
    },
    /** 「事件名称」「补充信息」列的省略位置 */
    ellipsis: {
      type: String as PropType<RumTimelineEllipsisType>,
      default: RumTimelineEllipsisEnum.START,
    },
  },
  emits: {
    'update:searchValues': (_value: ISearchValue[]) => true,
    'update:category': (_value: RumTimelineFilterCategoryType) => true,
    'update:sort': (_value: RumTimelineSortType) => true,
    'update:collapseSameTypes': (_value: boolean) => true,
    'update:collapseActionChildren': (_value: boolean) => true,
    'update:ellipsis': (_value: RumTimelineEllipsisType) => true,
    /** 根节点挂载 / 卸载：供时间轴列表测量吸顶高度，让下方吸顶元素顺延 */
    'update:filterBarRef': (_value: HTMLElement | null) => true,
    /** 翻到上一个 / 下一个命中项 */
    prevMatch: () => true,
    nextMatch: () => true,
  },
  setup(props, { emit }) {
    const { t } = useI18n();
    /** 工具栏根节点：收起 SearchSelect 面板时作为「外部」事件的目标 */
    const rootRef = shallowRef<HTMLElement | null>(null);
    /**
     * 排序排列的是多个 View，仅会话时间轴有多个 View 可排序；
     * 省略方式与折叠针对事件，会话时间轴与链路上下文都要展示。
     */
    const showSortTool = computed(() => props.scope === 'session');
    /** 标题随维度切换：会话时间轴 / 链路上下文（事件时间线） */
    const title = computed(() => (props.scope === 'session' ? t('会话事件时间轴') : t('事件时间线')));

    function renderSortTool() {
      return (
        <div class='timeline-tool'>
          <span class='timeline-tool-label'>{t('排序方式')}：</span>
          <Radio.Group
            class='timeline-tool-capsule'
            modelValue={props.sort}
            type='capsule'
            onChange={value => emit('update:sort', value as RumTimelineSortType)}
          >
            {SORT_OPTIONS.map(option => (
              <Radio.Button
                key={option.id}
                label={option.id}
              >
                <i class={`icon-monitor ${option.icon}`} />
                <span>{option.label}</span>
              </Radio.Button>
            ))}
          </Radio.Group>
        </div>
      );
    }

    function renderEllipsisTool() {
      return (
        <div class='timeline-tool'>
          <span class='timeline-tool-label'>{t('省略方式')}：</span>
          <Radio.Group
            class='timeline-tool-capsule is-icon-only'
            modelValue={props.ellipsis}
            type='capsule'
            onChange={value => emit('update:ellipsis', value as RumTimelineEllipsisType)}
          >
            {ELLIPSIS_OPTIONS.map(option => (
              <Radio.Button
                key={option.id}
                label={option.id}
              >
                <i class={`icon-monitor ${option.icon}`} />
              </Radio.Button>
            ))}
          </Radio.Group>
        </div>
      );
    }

    function renderFoldTool() {
      return (
        <div class='timeline-tool is-fold'>
          <span class='timeline-tool-label'>{t('折叠')}</span>
          <Checkbox
            modelValue={props.collapseSameTypes}
            onChange={value => emit('update:collapseSameTypes', Boolean(value))}
          >
            {t('连续同类事件')}
          </Checkbox>
          <Checkbox
            modelValue={props.collapseActionChildren}
            onChange={value => emit('update:collapseActionChildren', Boolean(value))}
          >
            {t('Action 关联事件')}
          </Checkbox>
        </div>
      );
    }

    /**
     * 收起 SearchSelect 的候选项面板：面板只由组件内部的 clickoutside（mousedown + mouseup）关闭，
     * 而翻页箭头渲染在其 append 插槽（组件容器内），真实点击会被判定为内部点击而不收起。
     * 这里向工具栏根节点补发一次合成 mousedown + mouseup，
     * 该节点在 SearchSelect 容器外，等价于点击面板外的空白区域。
     * 注意必须派发到根节点而非 document.body：本组件运行在 bk-weweb 沙箱的 shadow DOM 内，
     * SearchSelect 监听的是沙箱内的 document，主文档 body 上的事件到不了它。
     */
    function closeSearchPopover() {
      const target = rootRef.value;
      if (!target) return;
      const options = { bubbles: true, composed: true, cancelable: true } as const;
      target.dispatchEvent(new MouseEvent('mousedown', options));
      target.dispatchEvent(new MouseEvent('mouseup', options));
    }

    /**
     * 搜索框右侧内容：常驻搜索图标（对齐设计稿 Default 态）；
     * 有命中时在其左侧追加 `< n / total >` 翻页计数，搜索生效但无命中时给出「无结果」，
     * 由 useTraceContext 维护当前序号并驱动滚动定位。
     */
    function renderSearchAppend() {
      return (
        <div class='filter-search-append'>
          {props.matchCount ? (
            <div class='filter-search-nav'>
              <i
                class='icon-monitor icon-arrow-left filter-search-arrow'
                onClick={(e: Event) => {
                  e.stopPropagation();
                  closeSearchPopover();
                  emit('prevMatch');
                }}
              />
              <span class='filter-search-count'>
                {props.activeMatchIndex + 1} / {props.matchCount}
              </span>
              <i
                class='icon-monitor icon-arrow-right filter-search-arrow'
                onClick={(e: Event) => {
                  e.stopPropagation();
                  closeSearchPopover();
                  emit('nextMatch');
                }}
              />
            </div>
          ) : props.searchValues.length ? (
            <span class='filter-search-empty'>{t('无结果')}</span>
          ) : null}
          <i class='icon-monitor icon-mc-search filter-search-icon' />
        </div>
      );
    }

    return () => (
      <div
        ref={el => {
          rootRef.value = (el as HTMLElement | null) ?? null;
          emit('update:filterBarRef', rootRef.value);
        }}
        class='timeline-filter-bar'
      >
        <div class='timeline-filter-bar-header'>
          <div class='timeline-title'>{title.value}</div>
          {props.durationText ? <div class='timeline-duration'>{props.durationText}</div> : null}
          <div class='timeline-header-tools'>
            {showSortTool.value ? renderSortTool() : null}
            {renderEllipsisTool()}
            {renderFoldTool()}
          </div>
        </div>
        <div class='timeline-filter-bar-body'>
          <SearchSelect
            class='filter-search'
            clearable={true}
            data={props.searchData}
            modelValue={props.searchValues}
            placeholder={t('可以按 Key 搜索，也可以不选 Key 直接输入后 Enter 模糊匹配')}
            onUpdate:modelValue={value => emit('update:searchValues', value as ISearchValue[])}
            v-slots={{ append: renderSearchAppend }}
          />
          <Radio.Group
            class='filter-categories'
            modelValue={props.category}
            type='capsule'
            onChange={value => emit('update:category', value as RumTimelineFilterCategoryType)}
          >
            {CATEGORY_OPTIONS.map(option => (
              <Radio.Button
                key={option.id}
                label={option.id}
              >
                {option.label}
              </Radio.Button>
            ))}
          </Radio.Group>
        </div>
      </div>
    );
  },
});
