/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import { createRenderer, h } from 'vue';
const source = ts.createSourceFile('start.js', readFileSync(new URL('../src/app/bootstrap/start.js', import.meta.url), 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.JS);
const declaration = source.statements.flatMap(node => ts.isVariableStatement(node) ? [...node.declarationList.declarations] : []).find(node => node.name.getText(source) === 'mountApplication');
const load = window => new Function('window', `return (${declaration.initializer.getText(source)})`)(window);
test('application bootstrap publishes the mounted Vue3 proxy with installed message services', () => {
  const window = { mainComponent: { $t: key => key } }, calls = [];
  const renderer = createRenderer({ insert() {}, remove() {}, createElement: () => ({}), createText: () => ({}), createComment: () => ({}), setText() {}, setElementText() {}, parentNode: () => null, nextSibling: () => null, patchProp() {} });
  const app = renderer.createApp({ render: () => h('div') });
  app.config.globalProperties.$bkMessage = options => calls.push(options);
  const proxy = load(window)(app, {});
  assert.equal(window.mainComponent, proxy);
  window.mainComponent.$bkMessage({ message: '保存成功', theme: 'success' });
  assert.deepEqual(calls, [{ message: '保存成功', theme: 'success' }]);
  app.unmount();
});
test('failed mounting does not replace the bootstrap translation facade', () => {
  const window = { mainComponent: { $t: key => key } }, facade = window.mainComponent;
  assert.throws(() => load(window)({ mount() { throw Error('mount failed'); } }, '#app'), /mount failed/);
  assert.equal(window.mainComponent, facade);
});
