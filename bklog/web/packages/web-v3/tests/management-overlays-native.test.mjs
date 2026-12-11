import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const load = path => loadTypeScript(new URL(`../src/shared/ui/${path}.ts`, import.meta.url), { vue });
const { isDialogConfirming, runDialogConfirmation } = load('dialog/run-dialog-confirmation');
const { tablePagination, updateTablePage, tableFilterOptions, tableFilterValues, tableSortValue } = load('table/table-state');

test('native dialog confirmation suppresses duplicates and permits retries after validation', async () => {
  let attempts = 0;
  let visible = true;
  let rejectValidation;
  const action = () => {
    attempts++;
    if (attempts === 1) return new Promise((_, reject) => { rejectValidation = reject; });
    visible = false;
  };
  const confirming = vue.computed(() => isDialogConfirming(action));
  assert.equal(confirming.value, false);
  const pending = runDialogConfirmation(action);
  assert.equal(confirming.value, true);
  await runDialogConfirmation(action);
  assert.equal(attempts, 1);
  rejectValidation({ name: ['Required'] });
  await pending;
  assert.equal(visible, true);
  assert.equal(confirming.value, false);
  await runDialogConfirmation(action);
  assert.equal(attempts, 2);
  assert.equal(visible, false);
  assert.equal(confirming.value, false);
});

test('cluster rule dialog reads and writes parent visibility for both confirmation and dismissal', () => {
  const file = new URL('../src/features/retrieval/workbench/search-result-panel/log-clustering/components/finger-tools/cluster-rule-dialog.tsx', import.meta.url);
  const tree = ts.createSourceFile(file.pathname, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const declaration = tree.statements.find(ts.isClassDeclaration);
  const methods = declaration.members.filter(item => ['isShowRuleDialog', 'confirmRuleSubmit'].includes(item.name?.getText(tree)));
  const code = ts.transpileModule(`class DialogState { ${methods.map(method => method.getText(tree)).join('\n')} }`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const state = new (new Function(`${code}\nreturn DialogState;`)())();
  const events = [];
  state.$emit = (event, visible) => {
    events.push([event, visible]);
    state.modelValue = visible;
  };
  state.modelValue = true;
  assert.equal(state.isShowRuleDialog, true);
  state.isShowRuleDialog = false;
  assert.equal(state.isShowRuleDialog, false);
  state.modelValue = true;
  state.confirmRuleSubmit();
  assert.deepEqual(events, [['update:modelValue', false], ['update:modelValue', false]]);
});

test('sample textarea keeps its fixed height and an explicit refresh action', () => {
  const fieldPage = readFileSync(new URL('../src/features/collection/access/step-field.vue', import.meta.url), 'utf8');
  assert.match(fieldPage, /<t-textarea v-model="logOriginal" :autosize="\{ minRows: 3, maxRows: 3 \}"/);
  assert.match(fieldPage, /<t-button\b[^>]*class="log-textarea-refresh"[^>]*@click="refreshClick"/);
});

test('native table state keeps server totals, page handler order and filter payloads', () => {
  const page = { current: 2, limit: 10, count: 30, limitList: [10, 20] };
  assert.deepEqual(tablePagination(page), { current: 2, pageSize: 10, total: 30, pageSizeOptions: [10, 20] });
  assert.equal(tablePagination({ ...page, count: 0 }), undefined);
  const events = [];
  updateTablePage(page, { current: 1, pageSize: 20 }, current => events.push(['page', current]), size => events.push(['size', size]));
  updateTablePage(page, { current: 3, pageSize: 10 }, current => events.push(['page', current]), size => events.push(['size', size]));
  assert.deepEqual(events, [['size', 20], ['page', 1], ['page', 3]]);
  const single = tableFilterOptions([{ text: 'Ready', value: 'ready' }], false);
  assert.equal(single.type, 'single');
  assert.deepEqual(single.list, [{ label: 'Ready', value: 'ready' }]);
  assert.deepEqual(tableFilterValues({ state: 'ready', enabled: false, count: 0, owner: '' }),
    { state: ['ready'], enabled: [false], count: [0], owner: [] });
  assert.deepEqual(tableSortValue({ sortBy: 'state', descending: false }), { prop: 'state', order: 'ascending' });
  assert.deepEqual(tableSortValue(undefined), { prop: undefined, order: null });
});
