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
import { createPinia, disposePinia } from 'pinia';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { native, effects, useRetrieve, useCollect, useGlobals } from './helpers/application-store-fixture.mjs';
const contracts = loadTypeScript(new URL('../src/app/state/domains/native-state-contracts.ts', import.meta.url));
const { createMonitorStoreCompatibility } = loadTypeScript(
  new URL('../src/app/state/monitor-store-compatibility.ts', import.meta.url),
  { './domains/native-state-contracts': contracts },
);
function fixture() {
  const pinia = createPinia(),
    stores = {
      application: native.useApplicationStore(pinia),
      retrieve: useRetrieve(pinia),
      collect: useCollect(pinia),
      globals: useGlobals(pinia),
    };
  return { pinia, stores, runtime: createMonitorStoreCompatibility(pinia, stores) };
}
test('published Monitor boundary shares actual native flat root/module state and replacement', () => {
  const { runtime, stores, pinia } = fixture();
  assert.equal(runtime.state.retrieve, stores.retrieve.$state);
  runtime.commit('collect/setCurCollect', { id: 7 });
  assert.equal(stores.collect.curCollect.id, 7);
  stores.collect.updateCurCollect({ name: 'native' });
  assert.equal(runtime.getters['collect/curCollect'].name, 'native');
  runtime.state.retrieve = { flatIndexSetList: ['second'], catchFieldCustomConfig: { sortList: [] }, sceneConfigs: [] };
  assert.deepEqual(stores.retrieve.flatIndexSetList, ['second']);
  runtime.state.spaceUid = 'changed';
  assert.equal(stores.application.spaceUid, 'changed');
  assert.equal(stores.application.$state.state, undefined);
  assert.ok(Object.keys(runtime.state).includes('retrieve'));
  assert.ok(Object.keys(runtime.state).includes('collect'));
  assert.equal(runtime.domains.application.state, stores.application.$state);
  disposePinia(pinia);
});
test('Monitor dispatch retains object payload/config identity, nested query order and unsubscribe', async () => {
  const { runtime, stores, pinia } = fixture(),
    events = [];
  effects.length = 0;
  const unsubscribe = runtime.subscribeAction(({ type }) => events.push(type));
  const payload = { items: ['scene'] },
    config = { cancelPrevious: true };
  assert.deepEqual(await runtime.dispatch('retrieve/requestSceneConfigs', payload, config), ['scene']);
  assert.deepEqual(events, ['retrieve/requestSceneConfigs', 'userInfo']);
  assert.deepEqual(effects[0], ['userRequest', { query: payload, config }]);
  const object = { type: 'userInfo', fixture: true };
  await runtime.dispatch(object, undefined, config);
  assert.equal(effects.filter(([name]) => name === 'userRequest')[1][1].query, object);
  unsubscribe();
  await stores.application.userInfo({});
  assert.deepEqual(events, ['retrieve/requestSceneConfigs', 'userInfo', 'userInfo']);
  assert.equal(runtime.dispatch('notARealQuery'), undefined);
  disposePinia(pinia);
});
