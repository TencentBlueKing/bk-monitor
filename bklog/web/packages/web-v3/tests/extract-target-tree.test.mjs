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

import assert from 'node:assert/strict';
import test from 'node:test';
import { Tree } from 'tdesign-vue-next';
import ts from 'typescript';
import * as vue from 'vue';

import { loadTypeScript } from './helpers/load-typescript.mjs';

function detach(node) {
  if (!node.parent) return;
  const siblings = node.parent.children;
  siblings.splice(siblings.indexOf(node), 1);
  node.parent = null;
}

// Switching between search results and the empty state removes a whole Vue fragment.
const renderer = vue.createRenderer({
  createElement: () => ({ children: [] }),
  createText: () => ({}),
  createComment: () => ({}),
  parentNode: node => node.parent,
  nextSibling(node) {
    const siblings = node.parent.children;
    return siblings[siblings.indexOf(node) + 1] ?? null;
  },
  insert(node, parent, anchor) {
    detach(node);
    node.parent = parent;
    parent.children.splice(anchor ? parent.children.indexOf(anchor) : parent.children.length, 0, node);
  },
  remove: detach,
  patchProp() {},
  setText() {},
  setElementText() {},
});

async function mountTargets(t, selectedModules = [], selectedType = 'topo') {
  const node = (id, bk_inst_id, bk_obj_id, children) => {
    const name = ['a', 'b'].includes(id) ? `Pair-${id}` : id;
    return { id, name, bk_inst_name: name, bk_inst_id, bk_obj_id, children };
  };
  const data = [node('root', 1, 'biz', [
    node('group', 2, 'set', [node('a', 3, 'module'), node('b', 4, 'module')]),
    node('other', 5, 'set', [node('c', 6, 'module')]),
  ])];
  let mount;
  const component = loadTypeScript(new URL('../src/features/extraction/current/extract-config/module-select.tsx', import.meta.url), {
    vue: { ...vue, onMounted: fn => { mount = fn; } },
    'tdesign-vue-next': { Dialog: {}, Tree, Checkbox: {}, Input: {}, RadioButton: {}, RadioGroup: {} },
    'tdesign-icons-vue-next': { SearchIcon: {} },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/platform/services': { ServicesInstance: { collect: { getExtractBizTopo: async () => ({ data }) } } },
    '@/shared/composables/use-locale': { __esModule: true, default: () => ({ t: key => key }) },
    '@/shared/global/overlay/overlay-registry': {},
    '@/shared/ui/loading/list-skeleton': {},
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;

  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const events = [];
  const render = scope.run(() => component.setup({ selectedModules, selectedType }, { emit: (...args) => events.push(args) }));
  mount();
  await vue.nextTick();
  // Mount the actual tree so its checked-value policy runs before the business callback.
  const tree = vue.ref();
  const slots = () => render().props['v-slots'];
  const panel = () => slots().default().children[selectedType === 'topo' ? 0 : 1];
  const selectAll = () => panel().children[0].children[0].props;
  const search = async text => {
    slots().header().children[1].props.onChange(text);
    await vue.nextTick();
  };
  const app = renderer.createApp({
    render: () => vue.cloneVNode(panel().children.find(child => child.type === Tree), { ref: tree }),
  });
  app.mount({ children: [] });
  t.after(() => app.unmount());
  const item = key => tree.value.getItem(key);
  const visible = key => tree.value.store.getNode(key).visible;
  const toggle = async key => {
    assert.equal(item(key).disabled, false);
    tree.value.setItem(key, { checked: !item(key).checked });
    await vue.nextTick();
  };
  const confirm = () => {
    render().props.onConfirm();
    return events.find(([event]) => event === 'handleConfirm')[2].map(target => target.bk_inst_id);
  };
  return { item, visible, toggle, confirm, search, selectAll };
}

test('individually selecting every module never grants its group or the whole business', async t => {
  const { item, toggle, confirm } = await mountTargets(t);
  for (const key of ['a', 'b', 'c']) await toggle(key);
  for (const key of ['group', 'other', 'root']) assert.equal(item(key).checked, false);
  assert.deepEqual(confirm(), [3, 4, 6]);
});

test('selecting the root supersedes a selected group and submits only the root', async t => {
  const { item, toggle, confirm } = await mountTargets(t);
  await toggle('group');
  await toggle('root');
  for (const key of ['group', 'a', 'b', 'other', 'c']) {
    assert.equal(item(key).checked, true);
    assert.equal(item(key).disabled, true);
  }
  assert.deepEqual(confirm(), [1]);
});

test('clearing the root drops previous and inherited selections without rebuilding the tree', async t => {
  const { item, toggle, confirm } = await mountTargets(t, [{ bk_obj_id: 'set', bk_inst_id: 2 }]);
  const child = item('a');
  assert.equal(child.disabled, true);
  await toggle('root');
  await toggle('root');
  assert.equal(item('a'), child);
  for (const key of ['root', 'group', 'a', 'b', 'other', 'c']) {
    assert.equal(item(key).checked, false);
    assert.equal(item(key).disabled, false);
  }
  assert.deepEqual(confirm(), []);
});

test('clearing one of two explicitly selected groups preserves the other', async t => {
  const { item, toggle, confirm } = await mountTargets(t);
  await toggle('group');
  await toggle('other');
  assert.equal(item('root').checked, false);
  await toggle('group');
  assert.equal(item('a').disabled, false);
  assert.equal(item('c').disabled, true);
  assert.deepEqual(confirm(), [5]);
});

test('searching a collapsed branch preserves hidden targets and restores the original expansion', async t => {
  const { item, visible, toggle, search, confirm } = await mountTargets(t);
  await toggle('other');
  assert.equal(visible('a'), false);
  await search('  pAIR-A ');
  assert.equal(visible('group'), true);
  assert.equal(visible('a'), true);
  assert.equal(visible('b'), false);
  assert.equal(visible('other'), false);
  await toggle('a');
  await search('');
  assert.equal(visible('a'), false);
  assert.equal(item('other').checked, true);
  assert.deepEqual(confirm(), [3, 5]);
});

test('module select all only changes matches and preserves hidden selections on confirm', async t => {
  const { item, toggle, search, selectAll, confirm } = await mountTargets(t, [], 'module');
  await toggle('c');
  await search('pair');
  assert.equal(selectAll().checked, false);
  assert.equal(selectAll().indeterminate, false);
  await toggle('a');
  assert.equal(selectAll().indeterminate, true);
  selectAll().onChange(true);
  await vue.nextTick();
  assert.equal(selectAll().checked, true);
  assert.equal(item('b').checked, true);
  selectAll().onChange(false);
  await vue.nextTick();
  assert.equal(item('c').checked, true);
  await search('no-match');
  assert.equal(selectAll().disabled, true);
  assert.deepEqual(confirm(), [6]);
});
