/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { baselineUrl } from '../tools/source-baseline.mjs';
const constants = loadTypeScript(
  new URL('../src/features/retrieval/workbench/search-bar/utils/const.common.ts', import.meta.url),
  {},
);
const current = new URL('../src/features/retrieval/workbench/search-bar/ui-mode/ui-input-option.vue', import.meta.url);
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
async function fixture(file, value = '', options = {}) {
  const emits = [];
  const container = {};
  const fields = [
    {
      field_name: 'level',
      field_alias: 'Level',
      field_type: 'keyword',
      field_operator: [{ operator: '=', label: '=' }],
    },
  ];
  const store = {
    state: {
      indexFieldInfo: { is_loading: false },
      globals: { fieldTypeMap: {} },
      storage: {},
      retrieve: { flatIndexSetList: [] },
    },
    getters: { filteredFieldList: fields, rawFieldList: fields },
  };
  const component = loadScriptSetup(file, {
    ...constants,
    includesValue: (list, candidate) => list.includes(candidate),
    asDictionary: value => value,
    useStore: () => store,
    useLocale: () => ({ t: value => value }),
    useFieldEgges: () => ({
      requestFieldEgges() {},
      isRequesting: Vue.ref(false),
      setIsRequesting() {},
      isValidateEgges: () => false,
    }),
    PopInstanceUtil: options.Popover ?? Popover,
    storeRuntimeCacheService: { getFieldAggsItems: () => ({}) },
    getOsCommandLabel: () => 'Cmd',
    getRegExp: (value, flags) => new RegExp(value, flags),
    getCharLength: value => value.length,
    BK_LOG_STORAGE: {},
    document: { body: {}, activeElement: null, removeEventListener() {}, addEventListener() {} },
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
const cases = [
  { field: 'level', type: 'keyword', operator: '=', value: ['ERROR'], allowed: true },
  { field: 'count', type: 'integer', operator: '>', value: ['12'], allowed: true },
  { field: 'count', type: 'integer', operator: '>', value: ['abc'], allowed: false },
  { field: 'level', type: 'keyword', operator: '=', value: [], allowed: false },
  { field: 'level', type: 'keyword', operator: 'exists', value: ['stale'], allowed: true, savedValue: [] },
  { field: 'flag', type: 'boolean', operator: 'is false', value: ['stale'], allowed: true, savedValue: [] },
  { field: 'level', type: 'keyword', operator: '', value: ['ERROR'], allowed: false },
  { field: '_ip-select_', type: null, operator: '', value: [], allowed: true, ip: true },
];
test('UI condition submit preserves V2 values, numeric validation, valueless operators and IP chooser event', async () => {
  for (const sample of cases) {
    const results = [];
    for (const file of [baselineUrl('views/retrieve-v2/search-bar/ui-mode/ui-input-option.vue'), current]) {
      const { state, emits, stop } = await fixture(file);
      try {
        Object.assign(state.activeFieldItem.value, { field_name: sample.field, field_type: sample.type });
        Object.assign(state.condition.value, { operator: sample.operator, value: [...sample.value] });
        state.handelSaveBtnClick();
        assert.equal(emits.length, sample.allowed ? 1 : 0, JSON.stringify(sample));
        if (sample.allowed) {
          assert.equal(emits[0][0], 'save');
          if (sample.ip) assert.equal(emits[0][1], 'ip-select-show');
          else {
            assert.equal(emits[0][1].field, sample.field);
            assert.deepEqual(emits[0][1].value, sample.savedValue ?? sample.value);
          }
        }
        results.push(emits);
      } finally {
        stop();
      }
    }
    assert.deepEqual(results[1], results[0]);
  }
});
test('UI conditions retain restoration and cancel behavior from V2', async () => {
  for (const file of [baselineUrl('views/retrieve-v2/search-bar/ui-mode/ui-input-option.vue'), current]) {
    const value = { field: 'level', operator: '=', value: ['ERROR'], relation: 'AND', isInclude: false };
    const { state, emits, stop } = await fixture(file, value);
    try {
      state.restoreFieldAndCondition();
      assert.equal(state.activeFieldItem.value.field_name, 'level');
      assert.deepEqual(state.condition.value.value, ['ERROR']);
      assert.equal(state.condition.value.relation, 'AND');
      state.handleCancelBtnClick();
      assert.deepEqual(emits, [['cancel']]);
      assert.deepEqual(value.value, ['ERROR'], 'cancel does not mutate the incoming condition');
    } finally {
      stop();
    }
  }
});


test('field selection bubbling keeps the loading popup open; panel whitespace still closes it', async () => {
  const hidden = [];
  class VisiblePopover extends Popover {
    isShown() { return true; }
    hide(delay) { hidden.push(delay); }
  }
  const { state, stop } = await fixture(current, '', { Popover: VisiblePopover });
  try {
    const fieldRow = {}, blankPanel = {};
    state.refSearchResultList.value = { contains: target => target === fieldRow };
    state.handlePanelClick({ target: fieldRow });
    assert.deepEqual(hidden, []);
    state.handleDocumentClick({ target: fieldRow });
    assert.deepEqual(hidden, []);
    state.handlePanelClick({ target: blankPanel });
    assert.deepEqual(hidden, [100]);
  } finally { stop(); }
});
