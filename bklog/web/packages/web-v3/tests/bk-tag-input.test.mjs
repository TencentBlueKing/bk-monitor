/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import assert from 'node:assert/strict';
import path from 'node:path';
import test from 'node:test';

import { loadTypeScript } from './helpers/load-typescript.mjs';

const helpersPath = path.resolve(import.meta.dirname, '../src/shared/ui/bk-tag-input/helpers.ts');
const { computeCollapsedVisibleCount } = loadTypeScript(
  new URL('../src/shared/ui/tag-collapse/visible-count.ts', import.meta.url),
);
const {
  filterTagOptions,
  normalizeTagOptions,
  parsePastedTags,
  resolveTagAddition,
} = loadTypeScript(helpersPath);

test('normalizeTagOptions deduplicates and supports both primitives and object records', () => {
  const options = normalizeTagOptions([
    'ERROR',
    { id: 'WARN', name: 'Warning Level', desc: 'warn' },
    { id: 'ERROR', name: 'Duplicate Error' },
    null,
    undefined,
  ]);

  assert.deepEqual(
    options.map(item => ({ id: item.id, name: item.name })),
    [
      { id: 'ERROR', name: 'ERROR' },
      { id: 'WARN', name: 'Warning Level' },
    ],
  );
});

test('filterTagOptions excludes selected tags and matches keyword case-insensitively', () => {
  const options = normalizeTagOptions([
    { id: 'ERROR', name: 'ERROR' },
    { id: 'WARN', name: 'WARN' },
    { id: 'INFO', name: 'INFO' },
    { id: 'HAPP', name: 'HAPP' },
    { id: 'IO', name: 'IO' },
    { id: 'XO', name: 'XO' },
    { id: 'POP', name: 'POP' },
  ]);

  const unselected = filterTagOptions({
    options,
    selected: ['ERROR', 'WARN'],
    keyword: '',
  });
  assert.deepEqual(
    unselected.map(item => item.id),
    ['INFO', 'HAPP', 'IO', 'XO', 'POP'],
  );

  const matched = filterTagOptions({
    options,
    selected: ['ERROR'],
    keyword: 'o',
  });
  assert.deepEqual(
    matched.map(item => item.id),
    ['INFO', 'IO', 'XO', 'POP'],
  );
});

test('computeCollapsedVisibleCount fits maximum leading tags plus +N badge without overflow', () => {
  // All tags fit -> return 0 (no collapse)
  assert.equal(
    computeCollapsedVisibleCount({
      tagWidths: [50, 50, 40],
      availableWidth: 200,
      gap: 4,
      moreBadgeWidth: 34,
    }),
    0,
  );

  // 7 tags: 50+4+48+4+42+4+46+4+28 = 230; +4+34 = 268 <= 280 -> 5 visible, +2 collapsed
  assert.equal(
    computeCollapsedVisibleCount({
      tagWidths: [50, 48, 42, 46, 28, 32, 36],
      availableWidth: 280,
      gap: 4,
      moreBadgeWidth: 34,
    }),
    5,
  );

  // Very tight container still keeps at least 1 visible tag
  assert.equal(
    computeCollapsedVisibleCount({
      tagWidths: [120, 80, 80],
      availableWidth: 100,
      gap: 4,
      moreBadgeWidth: 34,
    }),
    1,
  );
});

test('resolveTagAddition respects allowCreate, deduplication, and max limit', () => {
  const options = normalizeTagOptions(['ERROR', 'WARN']);

  assert.deepEqual(
    resolveTagAddition({
      currentTags: ['ERROR'],
      candidate: 'CUSTOM',
      allowCreate: true,
      options,
    }),
    ['ERROR', 'CUSTOM'],
  );

  assert.equal(
    resolveTagAddition({
      currentTags: ['ERROR'],
      candidate: 'ERROR',
      allowCreate: true,
      options,
    }),
    null,
  );

  assert.equal(
    resolveTagAddition({
      currentTags: ['ERROR'],
      candidate: 'CUSTOM',
      allowCreate: false,
      options,
    }),
    null,
  );

  assert.deepEqual(
    resolveTagAddition({
      currentTags: ['ERROR'],
      candidate: 'warn',
      allowCreate: false,
      options,
    }),
    ['ERROR', 'WARN'],
  );

  assert.equal(
    resolveTagAddition({
      currentTags: ['ERROR', 'WARN'],
      candidate: 'INFO',
      allowCreate: true,
      options,
      max: 2,
    }),
    null,
  );
});

test('parsePastedTags splits by separator or pasteFn while deduplicating and honoring max', () => {
  assert.deepEqual(
    parsePastedTags({
      currentTags: ['alice'],
      pasteValue: 'alice; bob; charlie; dave',
      separator: ';',
      max: 3,
    }),
    ['alice', 'bob', 'charlie'],
  );

  assert.deepEqual(
    parsePastedTags({
      currentTags: ['a'],
      pasteValue: 'a\nb\nc',
      separator: '\\n',
    }),
    ['a', 'b', 'c'],
  );

  assert.deepEqual(
    parsePastedTags({
      currentTags: ['x'],
      pasteValue: 'raw',
      pasteFn: () => ['y', 'x', 'z'],
    }),
    ['x', 'y', 'z'],
  );
});
