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

/** 调试、历史和保存预览共用结果筛选逻辑，每次打开抽屉独立维护查询条件和展开状态。 */
export function useResults(request: ResultRequest) {
  const { t } = useI18n();
  const store = useGovernanceStore();
  const source = store.source;
  const unsupported = request.history && !source.history;
  const groups = shallowRef<MatchGroup[]>(request.initial ?? []);
  // 展开保存摘要时展示 A5 实际使用的窗口，避免相对时间随确认时长变化。
  const time = shallowRef<TimeRangeType>(request.range?.map(seconds => seconds * 1000) ?? ['now-7d', 'now']);
  const timezone = shallowRef(getDefaultTimezone());
  const mode = shallowRef<Mode>('dispatch');
  const search = shallowRef('');
  const loading = shallowRef(false);
  const error = shallowRef('');
  const timeError = shallowRef('');
  const draftErrors = shallowRef<DraftErrors>();
  const aggregate = shallowRef(!request.history);
  const expanded = shallowRef<number[]>([]);
  // 三个页签共用同一批样本。搜索先过滤明细，再分别按告警 ID 去重计数，切换页签不重新调试。
  const rowsByTab = computed(
    () => new Map(modes.map(key => [key, resultRows(groups.value, key, search.value, store)]))
  );
  const totals = computed(() => new Map(modes.map(key => [key, countAlerts(rowsByTab.value.get(key))])));
  const rows = computed(() => rowsByTab.value.get(mode.value));
  const panels = computed(() => groupMatches(groups.value, rows.value, mode.value, search.value));
  let sequence = 0;

  function focus() {
    const index = panels.value.findIndex(group => group.id === request.focus);
    expanded.value = panels.value.length ? [Math.max(0, index)] : [];
  }
  function chooseInitialTab() {
    const target = groups.value.find(group => group.id === request.focus);
    // 先找当前组有明细的处理方式，完全被压制的记录也可以查看。无样本时再按规则配置选页签。
    const candidates = target ? [target] : groups.value;
    const preferred = modes.find(key => resultRows(candidates, key).length > 0);
    mode.value = preferred ?? modes.find(key => target?.matches.some(item => !!item.rule[key])) ?? 'dispatch';
  }
  watch([panels, aggregate], focus, { immediate: true });

  async function query(value = time.value, initial = false) {
    if (unsupported) return;
    // 先递增序号，即使新的时间范围无效，也能阻止上一次请求继续更新列表。
    const seq = ++sequence;
    timeError.value = '';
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
    mode,
    search,
    totals,
    rows,
    panels,
    expanded,
    aggregate,
    loading,
    error,
    timeError,
    draftErrors,
    unsupported,
    time,
    timezone,
    query,
  };
}
