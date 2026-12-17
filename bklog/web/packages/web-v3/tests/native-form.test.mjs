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
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parse } from '@vue/compiler-sfc';
import { Form, FormItem, Tooltip } from 'tdesign-vue-next';
import { createSSRApp, h } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const { assertValidForm } = loadTypeScript(new URL('../src/shared/ui/form/validate.ts', import.meta.url));
const { LogFormItem, LogFormField } = loadTypeScript(new URL('../src/shared/ui/form/feedback.ts', import.meta.url));

test('feedback follows only the current native message, without running rules or replacing slots', () => {
  const rules = [{ validator: () => assert.fail('presentation must not run a validator') }];
  const attrs = { name: 'field', requiredMark: false, rules };
  const slots = { default: () => h('input'), help: () => 'hint' };
  const render = LogFormItem.setup({}, { attrs, slots });
  const initial = render();
  assert.equal(initial.type, FormItem);
  assert.equal(initial.props.rules, rules);
  assert.equal(initial.props.requiredMark, false);
  assert.equal(initial.children.help, slots.help);
  assert.equal(initial.props.statusIcon, undefined);
  const nodes = new Map();
  const el = { querySelector: selector => {
    assert.equal(selector, ':scope > .t-form__controls');
    return { querySelector: key => nodes.get(key) };
  } };
  nodes.set(':scope > .t-form-item-tips.t-is-error', { textContent: 'manual' });
  initial.props.onVnodeMounted({ el });
  assert.equal(render().props.statusIcon().props.message, 'manual');
  nodes.set(':scope.t-is-error > .t-input__extra', { textContent: 'required' });
  render().props.onVnodeUpdated({ el });
  const icon = render().props.statusIcon();
  assert.equal(icon.props.message, 'required');
  const tooltip = icon.type.setup(icon.props);
  assert.equal(tooltip().type, Tooltip);
  assert.equal(tooltip().props.content, 'required');
  const trigger = tooltip().children.default();
  assert.equal(trigger.props['aria-label'], 'required');
  trigger.props.onFocus();
  assert.equal(tooltip().props.visible, true);
  trigger.props.onKeydown({ key: 'Escape' });
  assert.equal(tooltip().props.visible, false);
  nodes.clear();
  render().props.onVnodeUpdated({ el });
  assert.equal(render().props.statusIcon, undefined);
});

test('independent validation uses the same tooltip without registering another native form item', () => {
  const props = { error: '' };
  const render = LogFormField.setup(props, { slots: { default: () => h('input') } });
  assert.equal(render().type, 'div');
  assert.equal(render().children[1], null);
  props.error = 'invalid';
  const icon = render().children[1];
  assert.equal(icon.type.setup(icon.props)().type, Tooltip);
  assert.equal(icon.props.message, 'invalid');
});

test('native top-aligned labels retain the right-side required mark and respect explicit opt-out', async () => {
  const page = createSSRApp({
    render: () => h(Form, { data: { name: '', notes: '' }, labelAlign: 'top', requiredMarkPosition: 'right' }, () => [
      h(LogFormItem, { name: 'name', label: 'Required field', requiredMark: true }, () => h('input')),
      h(LogFormItem, { name: 'notes', label: 'Optional field', requiredMark: false }, () => h('textarea')),
    ]),
  });
  const html = await renderToString(page);
  assert.match(html, /t-form__label--required-right t-form__label--top[^>]*><label>Required field<\/label>/);
  assert.match(html, /class="t-form__label t-form__label--top"[^>]*><label>Optional field<\/label>/);
});

test('only TDesign true advances a submit chain', async () => {
  const params = { fields: ['name'], trigger: 'change' };
  assert.equal(await assertValidForm({
    validate: async value => {
      assert.equal(value, params);
      return true;
    },
  }, params), true);

  const errors = { name: [{ result: false }] };
  await assert.rejects(assertValidForm({ validate: async () => errors }), error => error === errors);
  await assert.rejects(assertValidForm(undefined), /not mounted/);
});

test('creation form uses native data/name props and validates before creating', async () => {
  const { descriptor, errors } = parse(read('../src/features/retrieval/workbench/setting-modal/component/from-input.vue'));
  assert.deepEqual(errors, []);
  const template = descriptor.template.content;
  assert.match(template, /<t-form\s[^>]*:data="verifyData"/);
  assert.match(template, /<t-form-item\s[^>]*name="inputStr"/);
  assert.doesNotMatch(template, /<\/?bk-form\b/);

  const component = new Function(descriptor.script.content.replace('export default', 'return'))();
  const events = [];
  let valid = false;
  let cleared = false;
  const vm = {
    $refs: { checkInputForm: {
      validate: () => Promise.resolve(valid ? true : { inputStr: [{ result: false }] }),
      clearValidate: () => { cleared = true; },
    } },
    $emit: (...args) => { events.push(args); },
    verifyData: { inputStr: 'synthetic name' },
    inputStr: '',
    isShowAddInput: true,
  };
  await component.methods.handleAddNew.call(vm);
  assert.deepEqual(events, []);
  assert.equal(vm.isShowAddInput, true);

  valid = true;
  await component.methods.handleAddNew.call(vm);
  assert.deepEqual(events, [['created', 'synthetic name']]);
  assert.equal(vm.isShowAddInput, false);

  component.methods.handleShowAddInput.call(vm);
  assert.equal(cleared, true);
  assert.equal(vm.isShowAddInput, true);
});
