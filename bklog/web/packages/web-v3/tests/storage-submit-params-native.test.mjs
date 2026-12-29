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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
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
import {
  resolveCleanStorageSubmitFields,
  resolveStorageSubmitNumber,
  toFiniteNumber,
} from '../src/features/collection/current/components/create-operation/storage-submit-params.ts';

test('toFiniteNumber filters empty strings, nullish values, and non-finite numbers', () => {
  assert.equal(toFiniteNumber(0), 0);
  assert.equal(toFiniteNumber('7'), 7);
  assert.equal(toFiniteNumber(' 14 '), 14);
  assert.equal(toFiniteNumber(''), undefined);
  assert.equal(toFiniteNumber('   '), undefined);
  assert.equal(toFiniteNumber(null), undefined);
  assert.equal(toFiniteNumber(undefined), undefined);
  assert.equal(toFiniteNumber('abc'), undefined);
  assert.equal(toFiniteNumber(Number.NaN), undefined);
});

test('resolveCleanStorageSubmitFields handles Doris defaults and preserves expire_days/retention', () => {
  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'doris',
      allocation_min_days: undefined,
      retention: undefined,
    }),
    { allocation_min_days: 0, retention: 7 },
  );

  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'doris',
      allocation_min_days: '',
      expire_days: 30,
    }),
    { allocation_min_days: 0, retention: 30 },
  );

  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'doris',
      allocation_min_days: 0,
      retention: 15,
      expire_days: 30,
    }),
    { allocation_min_days: 0, retention: 15 },
  );
});

test('resolveCleanStorageSubmitFields protects ES hot-warm collectors from silent reset to 0', () => {
  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'es',
      enable_hot_warm: true,
      allocation_min_days: undefined,
      retention: 30,
    }),
    { allocation_min_days: undefined, retention: 30 },
  );

  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'es',
      enable_hot_warm: true,
      allocation_min_days: 7,
      retention: 30,
    }),
    { allocation_min_days: 7, retention: 30 },
  );

  assert.deepEqual(
    resolveCleanStorageSubmitFields({
      storage_cluster_type: 'es',
      enable_hot_warm: false,
      allocation_min_days: null,
      retention: undefined,
    }),
    { allocation_min_days: 0, retention: undefined },
  );
});

test('resolveStorageSubmitNumber falls back safely without producing NaN', () => {
  assert.equal(resolveStorageSubmitNumber(undefined, 0), 0);
  assert.equal(resolveStorageSubmitNumber(null, 0), 0);
  assert.equal(resolveStorageSubmitNumber('', 0), 0);
  assert.equal(resolveStorageSubmitNumber('invalid', 7), 7);
  assert.equal(resolveStorageSubmitNumber('3', 1), 3);
  assert.equal(resolveStorageSubmitNumber(0, 7), 0);
});
