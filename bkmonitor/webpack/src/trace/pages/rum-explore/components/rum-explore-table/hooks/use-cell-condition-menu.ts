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
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
 * rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
 * permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */
import { type Ref, nextTick, onBeforeUnmount, onMounted, reactive, shallowRef } from 'vue';
import type { MaybeRef } from 'vue';

import { get } from '@vueuse/core';

import { useTablePopover } from '../../../../../hooks/use-table-popover';
import { isEllipsisActiveSingleLine } from '../../../../../utils/dom-helper';
import { ENABLED_TABLE_CONDITION_MENU_CLASS_NAME } from '../../../../trace-explore/components/trace-explore-table/constants';
import { useExploreDataCache } from '../../../../trace-explore/components/trace-explore-table/hooks/use-explore-data-cache';

import type { ActiveConditionMenuTarget } from '../../../../trace-explore/components/trace-explore-table/typing';

/**
 * CLICK 类型列的文本节点选择器。
 *
 * RUM 的 span_name 列左键已用于打开 Span 详情抽屉（与 trace 的 CLICK 列一致），不参与左键菜单，
 * 这里改用右键唤起同一个条件菜单，从而同时保留「看详情」与「加为检索条件」两种入口。
 */
const CLICK_CELL_TEXT_SELECTOR = '.explore-click-text';

export interface UseCellConditionMenuOptions {
  /** 事件委托根节点：CommonTable 组件实例（内部取 $el）或原生 DOM */
  delegationRoot: DelegationRoot;
  /** 条件菜单组件实例 ref，其 $el 作为 popover 内容 */
  menuRef: ConditionMenuRef;
  /** 表格行唯一键字段名 */
  rowKey: MaybeRef<string>;
}

/** 条件菜单组件实例 ref，其 $el 作为 popover 内容 */
type ConditionMenuRef = Ref<null | { $el: HTMLElement }>;

/** 事件委托根节点：组件实例（内部取 $el）或原生 DOM */
type DelegationRoot = MaybeRef<HTMLElement | null | { $el: HTMLElement }>;

/**
 * @description RUM 检索表格单元格「点击弹出检索条件菜单」。
 * 交互与 trace 检索保持一致：带 explore-table-condition-menu 标记的单元格左键点击弹出菜单，
 * CLICK 类型列左键被「打开 Span 详情」占用，改由右键弹出同一个菜单。
 * @param {UseCellConditionMenuOptions} options 配置
 */
export const useCellConditionMenu = ({ delegationRoot, menuRef, rowKey }: UseCellConditionMenuOptions) => {
  /** 当前激活的条件菜单目标 */
  const activeConditionMenuTarget = reactive<ActiveConditionMenuTarget>({
    rowId: '',
    colId: '',
    conditionValue: '',
  });
  /** 当前菜单对应的原生节点，用于区分同字段的不同出现位置。 */
  const menuAnchor = shallowRef<HTMLElement>();
  /** 行数据缓存：事件委托只能拿到 rowId/colId，需据此回源取单元格原始值（含 tag 的 index 取值） */
  const { cacheRows, getCellComplexValue, clearCache } = useExploreDataCache(rowKey);
  /** 右键监听所在的根 DOM，组件卸载时解绑 */
  let contextMenuRoot: HTMLElement = null;

  /**
   * @description 重置/设置条件菜单目标
   * @param {Partial<ActiveConditionMenuTarget>} item 目标信息，不传即重置
   */
  const setActiveConditionMenu = (item: Partial<ActiveConditionMenuTarget> = {}) => {
    activeConditionMenuTarget.rowId = item.rowId || '';
    activeConditionMenuTarget.colId = item.colId || '';
    activeConditionMenuTarget.conditionValue = item.conditionValue || '';
    if (!item.rowId) menuAnchor.value = undefined;
  };

  /**
   * @description 收起条件菜单：先重置菜单目标，再隐藏 popover。
   * 打开新目标前也会复用它，确保旧浮层销毁时触发的 onHide 不会覆盖新目标。
   */
  const closeMenu = () => {
    setActiveConditionMenu();
    handlePopoverHide();
  };

  /**
   * @description 解析菜单 popover 的内容与挂载目标
   * @param {HTMLElement} triggerDom 命中的单元格文本节点
   * @returns 再次点击同一单元格时返回空（表现为收起），否则返回菜单内容与挂载目标
   */
  const getContentOptions = (triggerDom: HTMLElement) => {
    const isSameTarget =
      triggerDom === menuAnchor.value &&
      triggerDom.dataset.rowId === activeConditionMenuTarget.rowId &&
      triggerDom.dataset.colId === activeConditionMenuTarget.colId;
    // 销毁旧浮层会触发关闭回调，必须在写入新目标前完成。
    closeMenu();
    if (isSameTarget) return;
    const sourceValue = getCellComplexValue(triggerDom.dataset.rowId, triggerDom.dataset.colId, {
      index: triggerDom.dataset.index ? Number(triggerDom.dataset.index) : null,
    });
    const content = menuRef.value?.$el;
    if (sourceValue === undefined || sourceValue === null || !content) return;
    menuAnchor.value = triggerDom;
    setActiveConditionMenu({
      rowId: triggerDom.dataset.rowId,
      colId: triggerDom.dataset.colId,
      conditionValue: Array.isArray(sourceValue) ? JSON.stringify(sourceValue) : String(sourceValue),
    });
    const { isEllipsisActive } = isEllipsisActiveSingleLine(triggerDom.parentElement);
    return {
      content,
      popoverTarget: isEllipsisActive ? triggerDom.parentElement : triggerDom,
    };
  };

  const { handlePopoverHide, handlePopoverShow, initListeners } = useTablePopover(
    delegationRoot as Parameters<typeof useTablePopover>[0],
    {
      trigger: { selector: `.${ENABLED_TABLE_CONDITION_MENU_CLASS_NAME}`, eventType: 'click', delay: 0 },
      getContentOptions,
      onHide: () => setActiveConditionMenu(),
      popoverOptions: {
        theme: 'light padding-0',
        placement: 'bottom',
        interactive: true,
        duration: [50, null],
      },
    }
  );

  /**
   * @description 解析事件委托根 DOM（兼容组件实例与原生 DOM）
   */
  const getRootDom = (): HTMLElement => {
    const root = get(delegationRoot) as HTMLElement | { $el?: HTMLElement };
    return (root as { $el?: HTMLElement })?.$el ?? (root as HTMLElement);
  };

  /**
   * @description CLICK 类型列右键唤起条件菜单（左键保持「打开 Span 详情」）
   * @param {MouseEvent} event 右键事件
   */
  const handleContextMenu = (event: MouseEvent) => {
    const triggerDom = (event.target as HTMLElement)?.closest?.<HTMLElement>(CLICK_CELL_TEXT_SELECTOR);
    if (!triggerDom) return;
    event.preventDefault();
    const options = getContentOptions(triggerDom);
    if (!options) return;
    handlePopoverShow(options.popoverTarget || triggerDom, options.content);
  };

  /**
   * @description CLICK 类型列左键点击时收起已打开的右键菜单。
   * 左键的 onClick 会 stopPropagation，tippy 的 click 触发器收不到事件，菜单无法自行收起，这里在捕获阶段主动收起。
   * @param {MouseEvent} event 左键事件
   */
  const handleClickCellClick = (event: MouseEvent) => {
    if (!(event.target as HTMLElement)?.closest?.(CLICK_CELL_TEXT_SELECTOR)) return;
    closeMenu();
  };

  /**
   * @description 重新绑定全部事件委托：左键菜单委托、右键菜单、左键收起三类一起重建。
   * 委托根节点会随表格 / 抽屉显隐重建，重建后必须整体重绑，否则旧节点上的右键与左键收起监听不再触发。
   */
  const rebindListeners = () => {
    initListeners();
    contextMenuRoot?.removeEventListener('contextmenu', handleContextMenu, true);
    contextMenuRoot?.removeEventListener('click', handleClickCellClick, true);
    contextMenuRoot = getRootDom();
    contextMenuRoot?.addEventListener('contextmenu', handleContextMenu, true);
    contextMenuRoot?.addEventListener('click', handleClickCellClick, true);
  };

  onMounted(() => {
    nextTick(() => {
      rebindListeners();
    });
  });

  onBeforeUnmount(() => {
    contextMenuRoot?.removeEventListener('contextmenu', handleContextMenu, true);
    contextMenuRoot?.removeEventListener('click', handleClickCellClick, true);
    contextMenuRoot = null;
  });

  return {
    /** 当前激活的条件菜单目标 */
    activeConditionMenuTarget,
    /** 供成员分析浮层复用的锚点。 */
    menuAnchor,
    /** 批量缓存行数据（数据追加时调用） */
    cacheRows,
    /** 清空行数据缓存（新查询时调用） */
    clearCache,
    /** 收起菜单并重置目标 */
    closeMenu,
    /** 收起菜单（滚动等场景） */
    hideMenu: closeMenu,
    /** 重新绑定事件委托（委托根节点会随显隐重建时调用）：左键菜单委托、右键菜单与左键收起一起重绑 */
    rebindListeners,
  };
};
