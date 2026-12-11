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
import { createRequire } from 'node:module';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { bus } = loadTypeScript(new URL('../src/shared/lib/bus.ts', import.meta.url));
const rootRequire = createRequire(new URL('../../web-v2/package.json', import.meta.url));
const Vue2 = rootRequire('vue');
function scenario(target) {
  target.$off();
  const trace = [];
  function listener(...args) {
    trace.push([this === target, ...args]);
  }
  target.$on(['a', 'b'], listener);
  target.$once('a', listener);
  target.$emit('a', 1);
  target.$emit('a', 2);
  target.$off('a', listener);
  target.$emit('a', 3);
  target.$emit('b', 4);
  target.$once('c', listener);
  target.$off('c', listener);
  target.$emit('c', 5);
  target.$on('d', listener);
  target.$on('d', listener);
  target.$off('d', listener);
  target.$emit('d', 6);
  target.$off();
  target.$emit('b', 7);
  return trace;
}
test('native event bus matches actual Vue2 callback context, once, arrays and removal semantics', () => {
  assert.match(Vue2.version, /^2\./);
  assert.deepEqual(scenario(bus), scenario(new Vue2()));
});
test('listeners removed during emit still follow the source snapshot semantics', () => {
  function run(target) {
    const trace = [];
    target.$off();
    function second() {
      trace.push(2);
    }
    target.$on('x', () => {
      trace.push(1);
      target.$off('x', second);
    });
    target.$on('x', second);
    target.$emit('x');
    target.$emit('x');
    return trace;
  }
  assert.deepEqual(run(bus), run(new Vue2()));
});
