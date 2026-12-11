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

/**
 * @file event bus
 * @author  <>
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { reactive } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { toWorkerMessage } = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url));
test('nested reactive search parameters remain structured-cloneable without losing data', () => {
  const conditions = reactive([{ field: 'log', operator: 'contains match phrase', value: ['INFO'] }]);
  const message = { body: { addition: conditions }, metadata: reactive({ fields: ['log'] }) };
  assert.throws(() => structuredClone(message));
  assert.deepEqual(structuredClone(toWorkerMessage(message)), {
    body: { addition: [{ field: 'log', operator: 'contains match phrase', value: ['INFO'] }] },
    metadata: { fields: ['log'] },
  });
});
test('worker conversion preserves supported types, cycles and explicit clone failures', () => {
  const original = reactive({
    date: new Date(0),
    map: new Map([['key', { value: 1 }]]),
    set: new Set(['a']),
    bytes: new Uint8Array([1, 2]),
  });
  original.self = original;
  const cloned = structuredClone(toWorkerMessage(original));
  assert.equal(cloned.self, cloned);
  assert.equal(cloned.date.getTime(), 0);
  assert.equal(cloned.map.get('key').value, 1);
  assert.deepEqual([...cloned.bytes], [1, 2]);
  assert.throws(() => structuredClone(toWorkerMessage({ invalid: () => {} })));
});
