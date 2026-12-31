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
import { computed, shallowRef, watch } from 'vue';

import type { IDimension } from '../../typings';

/** 已选列表槽位：item 为 null 表示该项已移除，但保留原位置占位 */
export interface DimensionSlot {
  item: IDimension | null;
  key: string;
}

interface UseDimensionTransferOptions {
  /** 全部可选维度 */
  fields: () => IDimension[];
  /** 弹窗是否展示 */
  show: () => boolean;
  /** 当前已选维度 key 列表 */
  value: () => string[];
}

/**
 * 选择维度信息弹窗的穿梭框状态与交互逻辑
 * - 待选列表 = fields 中不在已选 key 列表中的维度
 * - 已选列表 = fields 中命中已选 key 列表的维度，按 value 顺序回显
 * - 从已选列表移除某一项时，在原位置保留空占位槽位；重新添加同一项时回填原位置
 */
export function useDimensionTransfer(options: UseDimensionTransferOptions) {
  /** 待选维度列表 */
  const pendingFields = shallowRef<IDimension[]>([]);
  /** 已选维度槽位（含移除后保留的空占位） */
  const selectedSlots = shallowRef<DimensionSlot[]>([]);
  /** 待选列表搜索关键字 */
  const pendingKeyword = shallowRef('');
  /** 已选列表搜索关键字 */
  const selectedKeyword = shallowRef('');

  /** 当前实际已选维度（不含空占位） */
  const selectedFields = computed<IDimension[]>(() =>
    selectedSlots.value.reduce<IDimension[]>((fields, slot) => {
      if (slot.item) fields.push(slot.item);
      return fields;
    }, [])
  );

  /** 过滤后的待选列表 */
  const filteredPendingFields = computed(() => filterDimensionFields(pendingKeyword.value, pendingFields.value));
  /** 过滤后的已选槽位（搜索时隐藏空占位） */
  const filteredSelectedSlots = computed<DimensionSlot[]>(() => {
    const keyword = selectedKeyword.value.trim();
    if (!keyword) return selectedSlots.value;
    return selectedSlots.value.filter(slot => slot.item && filterDimensionFields(keyword, [slot.item]).length > 0);
  });

  /** 按当前已选维度重新计算待选列表 */
  function rebuildPendingFields() {
    const selectedKeys = new Set(selectedFields.value.map(item => normalizeKey(item.key)));
    pendingFields.value = getUniqueFields(options.fields() || []).filter(item => !selectedKeys.has(normalizeKey(item.key)));
  }

  /** 按 props.fields + props.value 重建待选/已选列表 */
  function rebuildFromProps() {
    const fields = getUniqueFields(options.fields() || []);
    const selectedKeys = Array.isArray(options.value()) ? options.value() : [];
    const fieldMap = new Map<string, IDimension>();
    for (const item of fields) {
      const key = normalizeKey(item.key);
      if (!fieldMap.has(key)) {
        fieldMap.set(key, item);
      }
    }

    const slots: DimensionSlot[] = [];
    const selectedKeySet = new Set<string>();
    for (const rawKey of selectedKeys) {
      const key = normalizeKey(rawKey);
      if (!key || selectedKeySet.has(key)) continue;
      const item = fieldMap.get(key);
      if (!item) continue;
      slots.push({ key, item: cloneDimension(item) });
      selectedKeySet.add(key);
    }

    selectedSlots.value = slots;
    pendingFields.value = fields.filter(item => !selectedKeySet.has(normalizeKey(item.key)));
  }

  /** fields 更新时：保留槽位顺序，用最新 fields 刷新项并剔除不存在的 key */
  function refreshFromFields() {
    const fields = getUniqueFields(options.fields() || []);
    const fieldMap = new Map<string, IDimension>();
    for (const item of fields) {
      const key = normalizeKey(item.key);
      if (!fieldMap.has(key)) {
        fieldMap.set(key, item);
      }
    }

    const nextSlots: DimensionSlot[] = [];
    const selectedKeySet = new Set<string>();
    for (const slot of selectedSlots.value) {
      const key = normalizeKey(slot.key);
      if (!key || selectedKeySet.has(key)) continue;
      const latestItem = fieldMap.get(key);
      if (slot.item) {
        if (!latestItem) continue;
        nextSlots.push({ key, item: cloneDimension(latestItem) });
        selectedKeySet.add(key);
      } else {
        // 空占位仅在维度仍存在时保留
        if (!latestItem) continue;
        nextSlots.push({ key, item: null });
      }
    }

    selectedSlots.value = nextSlots;
    pendingFields.value = fields.filter(item => !selectedKeySet.has(normalizeKey(item.key)));
  }

  watch(
    () => options.show(),
    show => {
      if (!show) return;
      pendingKeyword.value = '';
      selectedKeyword.value = '';
      rebuildFromProps();
    },
    { immediate: true }
  );

  watch(
    () => options.fields(),
    () => {
      if (options.show()) {
        refreshFromFields();
      }
    }
  );

  /** 更新待选列表搜索关键字 */
  function handlePendingSearchInput(value: unknown) {
    pendingKeyword.value = value === null || value === undefined ? '' : String(value);
  }

  /** 更新已选列表搜索关键字 */
  function handleSelectedSearchInput(value: unknown) {
    selectedKeyword.value = value === null || value === undefined ? '' : String(value);
  }

  /** 点击待选项：移入已选列表；若存在同 key 空占位则回填原位置 */
  function handleAdd(item: IDimension) {
    if (!item) return;
    const key = normalizeKey(item.key);
    if (!key || selectedFields.value.some(selected => normalizeKey(selected.key) === key)) return;
    const placeholderIndex = selectedSlots.value.findIndex(
      slot => !slot.item && normalizeKey(slot.key) === key
    );
    if (placeholderIndex >= 0) {
      const nextSlots = selectedSlots.value.slice();
      nextSlots[placeholderIndex] = { key, item: cloneDimension(item) };
      selectedSlots.value = nextSlots;
    } else {
      selectedSlots.value = [...selectedSlots.value, { key, item: cloneDimension(item) }];
    }
    rebuildPendingFields();
  }

  /** 点击已选项：移回待选列表，并在原位置保留空占位 */
  function handleRemove(item: IDimension) {
    if (!item) return;
    const key = normalizeKey(item.key);
    if (!key) return;
    let found = false;
    const nextSlots = selectedSlots.value.map(slot => {
      if (slot.item && normalizeKey(slot.key) === key) {
        found = true;
        return { key: slot.key, item: null };
      }
      return slot;
    });
    if (!found) return;
    selectedSlots.value = nextSlots;
    rebuildPendingFields();
  }

  /** 全部添加：保留当前已选顺序与占位，补齐其余待选项 */
  function handleAddAll() {
    const fields = getUniqueFields(options.fields() || []);
    const fieldMap = new Map(fields.map(item => [normalizeKey(item.key), item]));
    const nextSlots: DimensionSlot[] = [];
    const addedKeys = new Set<string>();
    for (const slot of selectedSlots.value) {
      const key = normalizeKey(slot.key);
      if (!key || addedKeys.has(key)) continue;
      const field = fieldMap.get(key);
      if (!field) continue;
      nextSlots.push({ key, item: cloneDimension(field) });
      addedKeys.add(key);
    }
    for (const field of fields) {
      const key = normalizeKey(field.key);
      if (!key || addedKeys.has(key)) continue;
      nextSlots.push({ key, item: cloneDimension(field) });
      addedKeys.add(key);
    }
    selectedSlots.value = nextSlots;
    pendingFields.value = [];
  }

  /** 全部移除：已选列表清空，去重后的全部维度回到待选列表 */
  function handleRemoveAll() {
    selectedSlots.value = [];
    pendingFields.value = getUniqueFields(options.fields() || []).map(cloneDimension);
  }

  return {
    pendingFields,
    selectedSlots,
    selectedFields,
    filteredPendingFields,
    filteredSelectedSlots,
    pendingKeyword,
    selectedKeyword,
    handlePendingSearchInput,
    handleSelectedSearchInput,
    handleAdd,
    handleRemove,
    handleAddAll,
    handleRemoveAll,
  };
}

/** 拷贝维度项，避免组件内临时操作影响父级数据 */
function cloneDimension(item: IDimension): IDimension {
  return { ...item };
}

/** 按关键字过滤维度 */
function filterDimensionFields(keyword: string, fields: IDimension[]): IDimension[] {
  const searchText = (keyword || '').trim().toLocaleLowerCase();
  if (!searchText) return fields;
  return fields.filter(item => {
    const { display_key: displayKey, key, display_value: displayValue, value } = item;
    return (
      normalizeKey(displayKey).toLocaleLowerCase().includes(searchText) ||
      normalizeKey(key).toLocaleLowerCase().includes(searchText) ||
      normalizeKey(displayValue).toLocaleLowerCase().includes(searchText) ||
      normalizeKey(value).toLocaleLowerCase().includes(searchText)
    );
  });
}

/** 过滤空 key 并按首次出现顺序去重 */
function getUniqueFields(fields: IDimension[]): IDimension[] {
  const fieldMap = new Map<string, IDimension>();
  for (const item of fields) {
    const key = normalizeKey(item?.key);
    if (!key || fieldMap.has(key)) continue;
    fieldMap.set(key, item);
  }
  return Array.from(fieldMap.values());
}

/** 统一维度 key 字符串比较 */
function normalizeKey(key: unknown): string {
  return key === null || key === undefined ? '' : String(key);
}
