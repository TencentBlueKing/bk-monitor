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
import ts from 'typescript';
import { reactive, ref } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const Popup = { name: 'NativePopup' };
const Filter = loadTypeScript(new URL('../src/shared/ui/table/log-table-header-filter.tsx', import.meta.url), {
  'tdesign-vue-next': { Popup, Button: {}, Checkbox: {}, Input: {} },
  '@/shared/composables/use-locale': () => ({ t: key => key }),
  '@/shared/global/overlay': { useOverlayZIndex: () => ref(1) },
}, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;
const Component = loadTypeScript(new URL('../src/shared/ui/table/controlled-header-filter.ts', import.meta.url), {
  './log-table-header-filter': Filter,
}).default;

function fixture() {
  const toggles = [], selected = [], submitted = [];
  const initial = ['all'];
  const adapter = Component.setup({
    title: '标签', searchable: true, select: initial,
    selectList: [{ id: 'all', name: '全部' }, { id: 'cluster-1', name: 'synthetic-cluster-two' }],
    toggle(open) {
      toggles.push(open);
      if (!open) props.modelValue = [...initial];
    },
  }, { emit: (type, ids) => (type === 'selected' ? selected : submitted).push(ids) });
  const node = adapter();
  assert.equal(node.type, Filter);
  const props = reactive({ ...node.props, multiple: true });
  const render = Filter.setup(props, {
    expose() {},
    emit: (type, ids) => (type === 'change' ? props.onChange : props.onConfirm)(ids),
  });
  const panel = () => render().props['v-slots'].content();
  const visible = value => render().props.onVisibleChange(value);
  const search = () => panel().children[0].props;
  const options = () => panel().children[1].children[0];
  const buttons = () => panel().children[2].children;
  return { initial, props, render, visible, search, options, buttons, toggles, selected, submitted };
}

test('controlled filter accepts outside close, clears keyword and reports one close without submitting', () => {
  const { props, visible, search, render, toggles, submitted } = fixture();
  visible(true);
  search().onChange('draft');
  props.modelValue = ['cluster-1'];
  const popup = render();
  assert.equal(popup.type, Popup);
  popup.props.onVisibleChange(false);
  assert.equal(render().props.visible, false);
  assert.equal(search().value, '');
  assert.deepEqual(toggles, [true, false]);
  assert.deepEqual(props.modelValue, ['all']);
  assert.deepEqual(submitted, []);
  popup.props.onVisibleChange(false);
  assert.deepEqual(toggles, [true, false]);
});

test('popup focus inside does not reset draft; search and selected events preserve values', () => {
  const { props, initial, visible, search, options, toggles, selected } = fixture();
  visible(true);
  search().onChange('TWO');
  props.modelValue = ['cluster-1'];
  visible(true);
  assert.deepEqual(toggles, [true]);
  assert.equal(search().value, 'TWO');
  assert.deepEqual(options().map(option => option.key), ['cluster-1']);
  search().onChange(' CLUSTER-1 ');
  assert.deepEqual(options().map(option => option.key), ['cluster-1']);
  options()[0].props.onChange(false);
  assert.deepEqual(selected, [[]]);
  assert.deepEqual(initial, ['all']);
});

test('cancel closes with a copied draft and submit retains original selected payload', () => {
  assert.deepEqual(Component.emits, ['selected', 'submit']);
  const { initial, props, visible, buttons, render, toggles, submitted } = fixture();
  visible(true);
  props.modelValue = ['cluster-1'];
  buttons()[0].props.onClick();
  assert.deepEqual(props.modelValue, ['all']);
  assert.notEqual(props.modelValue, initial);
  assert.equal(render().props.visible, false);
  assert.deepEqual(submitted, []);
  visible(true);
  props.modelValue = ['cluster-1'];
  buttons()[1].props.onClick();
  assert.deepEqual(submitted, [['cluster-1']]);
  assert.deepEqual(toggles, [true, false, true, false]);
});
