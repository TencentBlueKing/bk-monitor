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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { bus } = loadTypeScript(new URL('../src/shared/lib/bus.ts', import.meta.url));

test('event bus binds callback context and supports arrays, once and single-listener removal', () => {
  bus.$off();
  const trace = [];
  function listener(...args) {
    trace.push([this === bus, ...args]);
  }
  bus.$on(['a', 'b'], listener);
  bus.$once('a', listener);
  bus.$emit('a', 1);
  bus.$emit('a', 2);
  bus.$off('a', listener);
  bus.$emit('a', 3);
  bus.$emit('b', 4);
  bus.$once('c', listener);
  bus.$off('c', listener);
  bus.$emit('c', 5);
  bus.$on('d', listener);
  bus.$on('d', listener);
  bus.$off('d', listener);
  bus.$emit('d', 6);
  bus.$off();
  bus.$emit('b', 7);
  assert.deepEqual(trace, [
    [true, 1],
    [true, 1],
    [true, 2],
    [true, 4],
    [true, 6],
  ]);
});

test('listeners removed during emit still run in the current snapshot but not the next', (t) => {
  bus.$off();
  t.after(() => bus.$off());
  const trace = [];
  function second() {
    trace.push(2);
  }
  bus.$on('x', () => {
    trace.push(1);
    bus.$off('x', second);
  });
  bus.$on('x', second);
  bus.$emit('x');
  assert.deepEqual(trace, [1, 2]);
  bus.$emit('x');
  assert.deepEqual(trace, [1, 2, 1]);
});
