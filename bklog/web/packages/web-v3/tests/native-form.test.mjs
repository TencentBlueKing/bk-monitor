/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parse } from '@vue/compiler-sfc';
import { Form, FormItem } from 'tdesign-vue-next';
import { createSSRApp, h } from 'vue';
import { renderToString } from 'vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const { assertValidForm } = loadTypeScript(new URL('../src/shared/ui/form/validate.ts', import.meta.url));

test('native top-aligned labels retain the right-side required mark and respect explicit opt-out', async () => {
  const page = createSSRApp({
    render: () => h(Form, { data: { name: '', notes: '' }, labelAlign: 'top', requiredMarkPosition: 'right' }, () => [
      h(FormItem, { name: 'name', label: 'Required field', requiredMark: true }, () => h('input')),
      h(FormItem, { name: 'notes', label: 'Optional field', requiredMark: false }, () => h('textarea')),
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
