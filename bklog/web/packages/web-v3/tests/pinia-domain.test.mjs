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
import { watch } from 'vue';
import { createPinia, disposePinia } from 'pinia';
import { native, effects } from './helpers/application-store-fixture.mjs';
test('native root owns reactive flat state, named actions and derived getters', async () => {
  const pinia = createPinia(),
    store = native.useApplicationStore(pinia),
    values = [];
  const stop = watch(
    () => store.isUnionSearch,
    (value) => values.push(value),
    { flush: 'sync' },
  );
  store.indexItem.isUnionIndex = true;
  assert.deepEqual(values, [true]);
  assert.equal(store.$state.state, undefined);
  effects.length = 0;
  const payload = { fixture: true },
    config = { fromCache: true };
  await store.userInfo(payload, config);
  assert.deepEqual(effects[0], ['userRequest', { query: payload, config }]);
  assert.equal(store.user.username, 'fixture');
  stop();
  disposePinia(pinia);
});
test('native root instances isolate state and report action failure through Pinia lifecycle', async () => {
  const pa = createPinia(),
    pb = createPinia(),
    a = native.useApplicationStore(pa),
    b = native.useApplicationStore(pb),
    events = [];
  a.updateState({ spaceUid: 'only-a' });
  assert.equal(b.spaceUid, 'bkcc__900001');
  a.$onAction(({ name, after, onError }) => {
    events.push(['before', name]);
    after(() => events.push(['after', name]));
    onError((error) => events.push(['error', name, error.message]));
  });
  // Actual root action calls the metadata service; invalid payload propagates instead of succeeding silently.
  assert.throws(() => a.updateApiError(null));
  assert.deepEqual(
    events.map((event) => event.slice(0, 2)),
    [
      ['before', 'updateApiError'],
      ['error', 'updateApiError'],
    ],
  );
  assert.deepEqual(b.apiErrorInfo, {});
  disposePinia(pa);
  disposePinia(pb);
});
