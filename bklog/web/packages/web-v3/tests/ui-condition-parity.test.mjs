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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const constants = loadTypeScript(
  new URL('../src/features/retrieval/workbench/search-bar/utils/const.common.ts', import.meta.url),
);
const inputOption = new URL(
  '../src/features/retrieval/workbench/search-bar/ui-mode/ui-input-option.vue',
  import.meta.url,
);

class Popover {
  hide() {}
  uninstallInstance() {}
  installInstance() {}
  initInistance() {}
  show() {}
  isShown() {
    return false;
  }
}
const clone = value =>
  Array.isArray(value)
    ? value.map(clone)
    : value && typeof value === 'object'
    ? Object.fromEntries(Object.entries(value).map(([key, entry]) => [key, clone(entry)]))
    : value;
const renderer = Vue.createRenderer({
  insert() {},
  remove() {},
  createElement: () => ({}),
  createText: () => ({}),
  createComment: () => ({}),
  setText() {},
  setElementText() {},
  parentNode: () => null,
  nextSibling: () => null,
  patchProp() {},
});
async function fixture(value = '', PopoverType = Popover) {
  const emits = [];
  const container = {};
  const fields = [
    {
      field_name: 'level',
      field_alias: '等级',
      field_type: 'keyword',
      field_operator: [{ operator: '=', label: '=' }],
    },
  ];
  const component = loadScriptSetup(inputOption, {
    ...constants,
    ...loadTypeScript(new URL('../src/shared/lib/field-display.ts', import.meta.url)),
    includesValue: (list, candidate) => list.includes(candidate),
    asDictionary: value => value,
    useApplicationStore: () => ({
      indexFieldInfo: { is_loading: false },
      filteredFieldList: fields,
      rawFieldList: fields,
      storage: {},
    }),
    useGlobalsStore: () => ({ $state: { fieldTypeMap: {} } }),
    useRetrieveStore: () => ({ $state: { flatIndexSetList: [] } }),
    useLocale: () => ({ t: value => value }),
    useFieldEgges: () => ({
      requestFieldEgges() {},
      isRequesting: Vue.ref(false),
      setIsRequesting() {},
      isValidateEgges: () => false,
    }),
    PopInstanceUtil: PopoverType,
    storeRuntimeCacheService: { getFieldAggsItems: () => ({}) },
    getOsCommandLabel: () => 'Cmd',
    getRegExp: (value, flags) => new RegExp(value, flags),
    getCharLength: value => value.length,
    BK_LOG_STORAGE: {},
    document: {
      body: {},
      activeElement: null,
      removeEventListener() {},
      addEventListener() {},
    },
  });
  let state;
  renderer.render(
    Vue.h(
      Vue.defineComponent({
        setup() {
          state = component.setup(
            { value, isInputFocus: false },
            { expose() {}, emit: (...args) => emits.push(clone(args)) },
          );
          return () => null;
        },
      }),
    ),
    container,
  );
  await Vue.nextTick();
  return { state, emits, stop: () => renderer.render(null, container) };
}

test('field suggestions find both the default label and raw key without changing query metadata', async t => {
  const { state, stop } = await fixture();
  t.after(stop);
  for (const keyword of ['等级', 'level']) {
    state.searchValue.value = keyword;
    const option = state.filterFieldList.value.find(item => item.field_name === 'level');
    assert.equal(option?.first_name, '等级');
    assert.equal(option.last_name, 'level');
    assert.equal(option.query_alias, undefined);
    assert.equal(option.matchType, 2);
  }
});

test('UI condition save preserves typed values and clears stale values for valueless operators', async t => {
  const { state, emits, stop } = await fixture();
  t.after(stop);
  for (const [field, type, operator, input, expected] of [
    ['level', 'keyword', '=', ['ERROR'], ['ERROR']],
    ['count', 'integer', '>', ['12'], ['12']],
    ['count', 'float', '>', ['-1.5', '0'], ['-1.5', '0']],
    ['level', 'keyword', 'exists', ['stale'], []],
    ['level', 'keyword', 'does not exists', ['stale'], []],
    ['flag', 'boolean', 'is false', ['stale'], []],
    ['flag', 'boolean', 'is true', ['stale'], []],
  ]) {
    Object.assign(state.activeFieldItem.value, {
      field_name: field,
      field_type: type,
    });
    Object.assign(state.condition.value, { operator, value: input });
    assert.equal(state.isSaveBtnActive.value, true, operator);
    state.handelSaveBtnClick();
    assert.deepEqual(emits.splice(0), [
      [
        'save',
        {
          field,
          field_type: type,
          operator,
          value: expected,
          relation: 'OR',
          isInclude: false,
          disabled: false,
          hidden_values: [],
        },
      ],
    ]);
    assert.equal(state.activeFieldItem.value.field_name, '*');
    assert.deepEqual(state.condition.value.value, []);
  }
});

test('invalid numeric tags, missing values and missing operators leave the draft unsaved', async t => {
  const { state, emits, stop } = await fixture();
  t.after(stop);
  for (const [field, type, operator, value] of [
    ['count', 'integer', '>', ['abc']],
    ['count', 'long', '>', ['12', 'abc']],
    ['level', 'keyword', '=', []],
    ['level', 'keyword', '', ['ERROR']],
  ]) {
    Object.assign(state.activeFieldItem.value, {
      field_name: field,
      field_type: type,
    });
    Object.assign(state.condition.value, { operator, value: [...value] });
    state.handelSaveBtnClick();
    assert.deepEqual(emits, []);
    assert.equal(state.activeFieldItem.value.field_name, field);
    assert.equal(state.condition.value.operator, operator);
    assert.deepEqual(state.condition.value.value, value);
  }
});

test('IP selection opens the chooser without requiring an operator or value', async t => {
  const { state, emits, stop } = await fixture();
  t.after(stop);
  state.activeFieldItem.value.field_name = '_ip-select_';
  Object.assign(state.condition.value, { operator: '', value: [] });
  assert.equal(state.isSaveBtnActive.value, true);
  state.handelSaveBtnClick();
  assert.deepEqual(emits, [['save', 'ip-select-show']]);
  assert.equal(state.activeFieldItem.value.field_name, '*');
});

test('restoring and then cancelling an edited UI condition does not mutate the incoming values', async t => {
  const value = {
    field: 'level',
    operator: '=',
    value: ['ERROR'],
    relation: 'AND',
    isInclude: false,
  };
  const { state, emits, stop } = await fixture(value);
  t.after(stop);
  state.restoreFieldAndCondition();
  assert.equal(state.activeFieldItem.value.field_name, 'level');
  assert.equal(state.activeFieldItem.value.field_type, 'keyword');
  assert.equal(state.condition.value.operator, '=');
  assert.deepEqual(state.condition.value.value, ['ERROR']);
  assert.equal(state.condition.value.relation, 'AND');
  assert.equal(state.condition.value.isInclude, false);
  state.condition.value.value.push('WARN');
  state.handleCancelBtnClick();
  assert.deepEqual(emits, [['cancel']]);
  assert.deepEqual(value.value, ['ERROR']);
  assert.equal(state.activeFieldItem.value.field_name, '*');
  assert.deepEqual(state.condition.value.value, []);
});

test('field selection bubbling keeps the loading popup open; panel whitespace still closes it', async t => {
  const hidden = [];
  const fieldRow = {};
  const input = {};
  const option = {};
  class VisiblePopover extends Popover {
    isShown() {
      return true;
    }
    hide(delay) {
      hidden.push(delay);
    }
    getTippyInstance() {
      return { popper: { contains: target => target === option } };
    }
  }
  const { state, stop } = await fixture('', VisiblePopover);
  t.after(stop);
  state.refSearchResultList.value = {
    contains: target => target === fieldRow,
  };
  state.refConditionInput.value = { contains: target => target === input };
  for (const target of [fieldRow, input, option]) {
    state.handlePanelClick({ target });
    state.handleDocumentClick({ target });
    assert.deepEqual(hidden, []);
  }
  state.handlePanelClick({ target: {} });
  assert.deepEqual(hidden, [100]);
  state.handleDocumentClick({ target: {} });
  assert.deepEqual(hidden, [100, 100]);
});
