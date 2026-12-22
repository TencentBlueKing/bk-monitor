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
import { createRouter, createMemoryHistory } from 'vue-router';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { asSourceRouter, stringifyLegacyQuery } = loadTypeScript(
  new URL('../src/platform/routing/source-router.ts', import.meta.url),
);
test('source router preserves live route/query/params and native navigation', async () => {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/cluster/:id', name: 'cluster', component: {} }],
  });
  const source = asSourceRouter(router);
  assert.equal(asSourceRouter(router), source);
  await source.push({ name: 'cluster', params: { id: '5' }, query: { tab: 'public', unknown: 'keep' } });
  assert.equal(source.currentRoute.params.id, '5');
  assert.deepEqual(source.currentRoute.query, { tab: 'public', unknown: 'keep' });
  await source.replace({ name: 'cluster', params: { id: '6' }, query: { tab: 'private' } });
  assert.equal(source.currentRoute.params.id, '6');
  assert.equal(router.currentRoute.value.query.tab, 'private');
});

test('router query serialization preserves the Vue Router 3 URL contract', async () => {
  assert.equal(
    stringifyLegacyQuery({
      addition: '[]',
      pid: '["#"]',
      percent: '%2F',
      plus: 'a+b',
      text: '中文',
      empty: '',
      nil: null,
      omitted: undefined,
      repeated: ['a', '', null, undefined],
    }),
    'addition=%5B%5D&pid=%5B%22%23%22%5D&percent=%252F&plus=a%2Bb&text=%E4%B8%AD%E6%96%87&empty=&nil&repeated=a&repeated=&repeated',
  );

  const router = createRouter({
    history: createMemoryHistory(),
    routes: [{ path: '/retrieve/:id', name: 'retrieve', component: {} }],
    stringifyQuery: stringifyLegacyQuery,
  });
  await router.push({
    name: 'retrieve',
    params: { id: '900101' },
    query: { addition: '[]', pid: '["#"]', unknown: 'keep' },
  });
  assert.equal(
    router.currentRoute.value.fullPath,
    '/retrieve/900101?addition=%5B%5D&pid=%5B%22%23%22%5D&unknown=keep',
  );
});
