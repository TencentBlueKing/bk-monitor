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
import { type MaybeRef, computed, onScopeDispose, shallowRef, unref, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { EFieldType } from '../../../components/retrieval-filter/typing';
import { handleTransformToTimestamp } from '../../../components/time-range/utils';
import { useRumExploreStore } from '../../../store/modules/rum-explore';
import { RAW_FIELD_GROUP_NAME } from '../constants';
import { getViewConfig } from '../services/rum-search';

import type { IFilterField } from '../../../components/retrieval-filter/typing';
import type { IRumField, IRumFieldGroup, IRumViewConfig } from '../typings';

const EMPTY_VIEW_CONFIG: IRumViewConfig = {
  fields: [],
  groups: [],
  default_sort: [],
  display_fields: [],
  span_type_display_fields: {},
  span_type_resident_fields: {},
  resident_fields: [],
};

/**
 * 视图配置：字段全集、字段分组、默认列与默认排序。
 *
 * 分组完全由接口的 groups 驱动，前端只额外补一个「原始字段」分组，
 * 它由所有 is_real 字段聚合而成，在左侧栏里按 `.` 分层展示成树。
 */
export function useRumViewConfig(enabled: MaybeRef<boolean> = true) {
  const { t } = useI18n();
  const store = useRumExploreStore();

  const loading = shallowRef(false);
  const error = shallowRef(false);
  const viewConfig = shallowRef<IRumViewConfig>(EMPTY_VIEW_CONFIG);
  const resolvedKey = shallowRef('');
  const configKey = computed(() => JSON.stringify([store.appName, store.mode]));
  const ready = computed(() => unref(enabled) && !!store.appName && resolvedKey.value === configKey.value);
  let abortController: AbortController | null = null;

  /** 业务分组 + 末尾的「原始字段」分组 */
  const fieldGroups = computed<IRumFieldGroup[]>(() => {
    const groups = viewConfig.value.groups.filter(group => group.fields.length);
    const rawFields = viewConfig.value.fields.filter(field => field.is_real);
    if (!rawFields.length) return groups;
    return [
      ...groups,
      {
        name: RAW_FIELD_GROUP_NAME,
        alias: t('原始字段'),
        supported_span_types: [],
        fields: rawFields,
      },
    ];
  });

  /** 可检索字段 */
  const searchableFields = computed(() => viewConfig.value.fields.filter(field => field.is_searched));

  /** 检索条件区需要的字段结构 */
  const retrievalFields = computed<IFilterField[]>(() => {
    /** 全文检索固定作为首项，key 固定为 `*`，操作符用 `like`（由后端识别 `*` 后单独处理） */
    const fullTextField: IFilterField = {
      name: '*',
      alias: t('全文检索'),
      type: EFieldType.all,
      isEnableOptions: false,
      methods: [
        {
          alias: t('包含'),
          value: 'like',
        },
      ],
    };
    return [
      fullTextField,
      ...searchableFields.value.map(field => {
        const type = toFilterFieldType(field);
        return {
          name: field.name,
          alias: field.alias,
          /** 不支持聚合（is_agg=false）的字符串字段没有候选值可聚合，改用无需下拉的 tag 输入框 */
          type: !field.is_dimensions && type === EFieldType.keyword ? EFieldType.keywordInput : type,
          /** 字节量字段的单位统一归一成 B，供范围输入组件作为数值的基础单位 */
          unit: field.field_unit === 'vital' ? '' : field.field_unit === 'bytes' ? 'B' : field.field_unit,
          isEnableOptions: field.is_dimensions || field.type === 'boolean',
          methods: (field.supported_operations || []).map(operation => ({
            alias: operation.label,
            value: operation.operator,
            placeholder: operation.placeholder,
            wildcardValue: operation.wildcard_operator || '',
          })),
        };
      }),
    ];
  });

  async function fetchViewConfig() {
    abortController?.abort();
    abortController = null;
    resolvedKey.value = '';
    viewConfig.value = EMPTY_VIEW_CONFIG;
    loading.value = false;
    error.value = false;
    // 应用 / 视角已变，旧的默认排序失效，先清空避免切换瞬间用它去查新视角
    store.defaultSort = [];
    if (!unref(enabled) || !store.appName) return;
    abortController = new AbortController();
    const { signal } = abortController;
    const key = configKey.value;
    loading.value = true;
    const [startTime, endTime] = handleTransformToTimestamp(store.timeRange);
    try {
      const config = await getViewConfig(
        {
          app_name: store.appName,
          mode: store.mode,
          start_time: startTime,
          end_time: endTime,
        },
        { signal }
      );
      if (signal.aborted || key !== configKey.value) return;
      viewConfig.value = config;
      store.defaultSort = config.default_sort || [];
      resolvedKey.value = key;
    } catch {
      if (!signal.aborted) error.value = true;
    } finally {
      if (!signal.aborted) loading.value = false;
    }
  }

  // 字段配置只跟应用和视角有关，时间变化不重新拉取，避免每次改时间都把左侧栏重置
  watch(() => [unref(enabled), store.appName, store.mode], fetchViewConfig, { immediate: true });
  onScopeDispose(() => abortController?.abort());

  return {
    loading,
    error,
    ready,
    viewConfig,
    fieldGroups,
    retrievalFields,
    searchableFields,
    fetchViewConfig,
  };
}

/** 接口字段类型映射到检索条件区的输入控件类型 */
function toFilterFieldType(field: IRumField): EFieldType {
  // vital 没有固定时间单位，过滤条件继续输入原始浮点数。
  if (field.field_unit === 'vital') return EFieldType.integer;
  // 接口标注为 duration 展示类型的字段用耗时输入组件（时间戳字段不会带该类型）
  if (field.field_display_type === 'duration') return EFieldType.duration;
  // 字节量字段用字节范围输入组件
  if (field.field_unit === 'bytes') return EFieldType.bytesScope;
  switch (field.type) {
    case 'boolean':
      return EFieldType.boolean;
    case 'date':
      return EFieldType.date;
    case 'double':
    case 'integer':
    case 'long':
    case 'float':
      return EFieldType.integer;
    case 'text':
      return EFieldType.text;
    default:
      return EFieldType.keyword;
  }
}
