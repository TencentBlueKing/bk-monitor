/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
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

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const target = (path) => new URL(`../src/${path}`, import.meta.url);
const { default: useListSort, isExactHiddenMatch, isExactSearchFieldMatch } = loadTypeScript(
  target('shared/composables/use-list-sort.ts'),
  { vue: Vue },
);
const { parseTimeZone, hasTimeZone, normalizeTimestampTimeZones, useLogTimeZone } = loadTypeScript(
  target('features/collection/current/components/create-operation/log-timezone.ts'),
  { vue: Vue },
);

test('master sync: exact business and space IDs precede fuzzy text, with signed IDs ranked correctly', () => {
  const syntheticId = 900097;
  const searchId = String(syntheticId);
  const list = [
    { id: 1, bk_biz_id: -syntheticId, space_id: 8, space_name: `${searchId} matching`, py_text: 'demo', space_uid: `sample__-${searchId}` },
    { id: 2, bk_biz_id: syntheticId, space_id: 9, space_name: 'demo', py_text: 'demo', space_uid: `sample__${searchId}` },
    { id: 3, bk_biz_id: 45, space_id: syntheticId, space_name: 'space', py_text: 'space', space_uid: 'custom__45' },
    { id: 4, bk_biz_id: 56, space_id: 10, space_name: searchId, py_text: 'name', space_uid: 'custom__56' },
  ];
  const hook = useListSort(list, ['space_name', 'py_text', 'space_uid'], ['bk_biz_id', 'space_id']);
  for (const [search, expected] of [
    ['', [1, 2, 3, 4]],
    [searchId, [2, 1, 3, 4]],
    [`-${searchId}`, [1, 2, 3]],
    ['demo', [2, 1]],
    [`SAMPLE__${searchId}`, [2]],
    ['space', [3]],
    ['missing', []],
    ['  ', [1, 2, 3, 4]],
  ]) {
    hook.updateSearchText(search);
    assert.deepEqual(hook.sortList.value.map((item) => item.id), expected, search);
  }
  assert.equal(isExactHiddenMatch(list[2], searchId, ['space_id']), true);
  assert.equal(isExactHiddenMatch(list[2], searchId.slice(1), ['space_id']), false);
  assert.equal(isExactSearchFieldMatch(list[3], ` ${searchId} `, ['space_name']), true);
  assert.equal(isExactSearchFieldMatch(list[0], searchId, ['space_name']), false);
});

test('master sync: timezone parsing and timestamp snapshots leave templates unchanged', () => {
  const zones = [
    { id: 0, name: 'UTC' },
    { id: 8, name: 'UTC+8' },
    { id: -3.5, name: 'UTC-3:30' },
    { id: 9, name: 'UTC+9' },
  ];
  for (const [value, expected] of [
    ['2026-11-12T10:00:00Z', { id: 0, name: 'UTC' }],
    ['2026-11-12T10:00:00+0800', { id: 8, name: 'UTC+8' }],
    ['2026-11-12T10:00:00-03:30', { id: -3.5, name: 'UTC-3:30' }],
    ['2026-11-12T10:00:00+01:00', null],
    ['bad+25:00', null],
    ['bad+08:60', null],
    ['', null],
    [null, null],
    [123, null],
  ]) {
    assert.deepEqual(parseTimeZone(value, zones), expected, String(value));
  }
  for (const [name, expected] of [
    ['ISO8601', true],
    ['rfc3339', true],
    ['YYYY-MM-DD HH:mm:ssZZ', true],
    ['epoch_second', false],
    ['YYYY-MM-DD', false],
  ]) {
    assert.equal(hasTimeZone({ id: name, name }), expected, name);
  }
  const input = [
    { is_time: true, option: { time_format: 'epoch_micros', time_zone: 8 } },
    { is_time: false, option: { time_format: 'epoch_micros', time_zone: 8 } },
    { is_time: true, option: { time_format: 'ISO8601', time_zone: 8 } },
  ];
  const before = structuredClone(input);
  assert.deepEqual(normalizeTimestampTimeZones(input), [
    { is_time: true, option: { time_format: 'epoch_micros', time_zone: 0 } },
    { is_time: false, option: { time_format: 'epoch_micros', time_zone: 8 } },
    { is_time: true, option: { time_format: 'ISO8601', time_zone: 8 } },
  ]);
  assert.deepEqual(input, before);
});

test('master sync: timezone watcher restores parsed offsets, respects templates and resets on format change', async (t) => {
  const scope = Vue.effectScope();
  t.after(() => scope.stop());
  const initial = {
    field_name: 'time',
    time_format: 'iso',
    time_zone: '',
    log_reporting_time: false,
    etl_fields: [{ field_name: 'time', value: '2026-11-12T10:00:00+08:00' }],
  };
  const form = Vue.ref(structuredClone(initial));
  const formats = Vue.ref([{ id: 'iso', name: 'ISO8601' }, { id: 'plain', name: 'YYYY-MM-DD' }]);
  const zones = Vue.ref([{ id: 0, name: 'UTC' }, { id: 8, name: 'UTC+8' }]);
  const bound = Vue.ref(false);
  const hook = scope.run(() => useLogTimeZone(form, formats, zones, bound));
  assert.equal(hook.isTimeZoneLocked.value, true);
  form.value.time_zone = 0;
  await Vue.nextTick();
  assert.equal(form.value.time_zone, 8);

  bound.value = true;
  await Vue.nextTick();
  assert.equal(hook.isTimeZoneLocked.value, false);
  form.value.time_zone = 0;
  await Vue.nextTick();
  assert.equal(form.value.time_zone, 0);
  bound.value = false;
  await Vue.nextTick();
  assert.equal(hook.isTimeZoneLocked.value, true);
  assert.equal(form.value.time_zone, 8);

  hook.changeTimeFormat('epoch_millis');
  await Vue.nextTick();
  assert.equal(form.value.time_zone, 0);
  assert.equal(hook.isTimestamp.value, true);
  assert.equal(hook.isTimeZoneLocked.value, false);
  hook.changeTimeFormat('plain');
  await Vue.nextTick();
  assert.equal(hook.isTimestamp.value, false);
  assert.deepEqual(Vue.toRaw(form.value), { ...initial, time_format: 'plain', time_zone: '' });
});

test('master sync: scenario CSS namespace and table column refresh are preserved in V3', () => {
  const panel = readFileSync(target('features/retrieval/workspace/search-bar/scene-filter/filter-panel.tsx'), 'utf8');
  assert.equal((panel.match(/\['scene-filter-field-input'/g) ?? []).length, 2);
  const fields = readFileSync(target('features/retrieval/workbench/result-comp/update/fields-setting.vue'), 'utf8');
  assert.match(fields, /updateIsSetDefaultTableColumn\(\);\s*RetrieveHelper\.fire\(RetrieveEvent\.VISIBLE_FIELD_COLUMN_LAYOUT_CHANGE\)/);
  const grok = readFileSync(target('features/grok/current/components/grok-input.tsx'), 'utf8');
  assert.match(grok, /getReferenceClientRect:/);
  assert.match(grok, /name: 'grokMaxHeight'/);
  assert.doesNotMatch(grok, /zIndex: 9999/);
});
