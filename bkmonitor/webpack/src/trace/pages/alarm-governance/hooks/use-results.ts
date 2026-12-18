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
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue';

import { useI18n } from 'vue-i18n';

import { errorText, readFieldErrors } from '../services/source';
import { useGovernanceStore } from '../store/governance';
import { countAlerts, groupMatches, resultRows } from '../utils/matches';
import { modes } from '../utils/rules';
import { type TimeRangeType, handleTransformToTimestamp } from '@/components/time-range/utils';
import { getDefaultTimezone } from '@/i18n/dayjs';

import type { MatchGroup, Mode, TimeWindow } from '../typings';
import type { DraftErrors } from '../utils/rules';
import type { ResultRequest } from './use-workflow';

/**
 * 管理结果抽屉的查询、筛选与展开状态
 * @description 调试、历史与保存预览共用同一套结果筛选逻辑，每次打开抽屉独立维护查询条件和展开状态；
 * 结果按页签与搜索条件派生，历史入口缺少数据源能力时直接展示未接入状态
 * @param {ResultRequest} request - 结果请求参数，包含草稿、初始样本、时间窗口与聚焦组
 * @returns 结果页状态引用、派生数据与查询方法
 */
export function useResults(request: ResultRequest) {
  const { t } = useI18n();
  const store = useGovernanceStore();
  /** 当前空间绑定的数据源引用 */
  const source = store.source;
  /** 历史入口是否缺少数据源能力：仅历史请求且数据源未实现 history 时为真 */
  const unsupported = request.history && !source.history;
  /** 当前展示的按组归集命中样本 */
  const groups = shallowRef<MatchGroup[]>(request.initial ?? []);
  /** 查询时间范围；预览窗口为秒级时间戳并转为毫秒，缺省最近 7 天；展开保存摘要时固定为 A5 预览实际使用的窗口，避免相对时间随确认时长变化 */
  const time = shallowRef<TimeRangeType>(request.range?.map(seconds => seconds * 1000) ?? ['now-7d', 'now']);
  /** 时间展示所用时区 */
  const timezone = shallowRef(getDefaultTimezone());
  /** 当前选中的处理方式页签 */
  const mode = shallowRef<Mode>('dispatch');
  /** 结果搜索关键字 */
  const search = shallowRef('');
  /** 查询加载状态 */
  const loading = shallowRef(false);
  /** 查询错误信息 */
  const error = shallowRef('');
  /** 时间范围校验提示 */
  const timeError = shallowRef('');
  /** 草稿相关的字段级错误 */
  const draftErrors = shallowRef<DraftErrors>();
  /** 是否按组聚合展示；历史查询默认关闭 */
  const aggregate = shallowRef(!request.history);
  /** 当前展开的分组标识列表 */
  const expanded = shallowRef<number[]>([]);
  // 三个页签共用同一批样本。搜索先过滤明细，再分别按告警 ID 去重计数，切换页签不重新调试。
  /** 各页签对应的结果行集合 */
  const rowsByTab = computed(
    () => new Map(modes.map(key => [key, resultRows(groups.value, key, search.value, store)]))
  );
  /** 各页签去重后的告警计数 */
  const totals = computed(() => new Map(modes.map(key => [key, countAlerts(rowsByTab.value.get(key))])));
  /** 当前页签的结果行 */
  const rows = computed(() => rowsByTab.value.get(mode.value));
  /** 当前筛选条件下按组聚合的展示面板 */
  const panels = computed(() => groupMatches(groups.value, rows.value, mode.value, search.value));
  /** 查询序号，用于丢弃乱序返回的旧结果 */
  let sequence = 0;

  /**
   * 聚焦展开指定的结果分组
   * @description 找不到目标分组时默认展开第一项，无结果时清空展开状态
   */
  function focus() {
    const index = panels.value.findIndex(group => group.id === request.focus);
    expanded.value = panels.value.length ? [Math.max(0, index)] : [];
  }
  /**
   * 选择首次展示的处理方式页签
   * @description 优先选择当前组存在结果明细的处理方式，无样本时按规则配置中启用的方式回退，最后兜底 dispatch
   */
  function chooseInitialTab() {
    const target = groups.value.find(group => group.id === request.focus);
    // 先找当前组有明细的处理方式，完全被压制的记录也可以查看。无样本时再按规则配置选页签。
    const candidates = target ? [target] : groups.value;
    const preferred = modes.find(key => resultRows(candidates, key).length > 0);
    mode.value = preferred ?? modes.find(key => target?.matches.some(item => !!item.rule[key])) ?? 'dispatch';
  }
  watch([panels, aggregate], focus, { immediate: true });

  /**
   * 按时间范围查询命中结果
   * @description 历史未接入时直接返回；校验并转换时间范围，无效时仅提示并保留上一次有效结果；
   * 以请求序号淘汰乱序返回，失败时清空结果并解析字段级错误与错误信息
   * @param {TimeRangeType} [value] - 时间范围，默认取当前选择值
   * @param {boolean} [initial] - 是否为首次查询，首次成功后选择初始页签
   */
  async function query(value = time.value, initial = false) {
    if (unsupported) return;
    // 先递增序号，即使新的时间范围无效，也能阻止上一次请求继续更新列表。
    /** 本次查询序号，用于丢弃乱序返回的旧结果 */
    const seq = ++sequence;
    timeError.value = '';
    /** 转换后的调试时间窗口 */
    let range: TimeWindow;
    try {
      if (value?.length === 2) range = handleTransformToTimestamp(value);
    } catch {
      // 无法解析的时间与起止顺序错误都在时间控件上提示，保留上一次有效查询。
    }
    if (range?.length !== 2 || !range.every(Number.isFinite) || range[0] >= range[1]) {
      timeError.value = t('请选择有效的时间范围');
      loading.value = false;
      return;
    }
    error.value = '';
    draftErrors.value = undefined;
    loading.value = true;
    try {
      time.value = [...value];
      const result = await (request.history ? source.history(range) : source.debug(range, request.draft));
      if (seq !== sequence) return;
      groups.value = result;
      if (initial) chooseInitialTab();
    } catch (e) {
      if (seq === sequence) {
        groups.value = [];
        if (request.draft && !request.initial) draftErrors.value = readFieldErrors(e, request.draft);
        error.value = errorText(e, request.history ? t('历史命中查询失败') : t('调试失败，请重试'), request.draft, t);
      }
    } finally {
      if (seq === sequence) loading.value = false;
    }
  }
  if (request.initial) chooseInitialTab();
  else void query(time.value, true);
  onBeforeUnmount(() => {
    sequence++;
  });

  return {
    /** 当前选中的处理方式页签 */
    mode,
    /** 结果搜索关键字 */
    search,
    /** 各页签去重后的告警计数 */
    totals,
    /** 当前页签的结果行 */
    rows,
    /** 当前筛选条件下按组聚合的展示面板 */
    panels,
    /** 当前展开的分组标识列表 */
    expanded,
    /** 是否按组聚合展示 */
    aggregate,
    /** 查询加载状态 */
    loading,
    /** 查询错误信息 */
    error,
    /** 时间范围校验提示 */
    timeError,
    /** 草稿相关的字段级错误 */
    draftErrors,
    /** 历史查询所需能力是否未接入 */
    unsupported,
    /** 查询时间范围 */
    time,
    /** 时间展示所用时区 */
    timezone,
    /** 按时间范围查询命中结果 */
    query,
  };
}
