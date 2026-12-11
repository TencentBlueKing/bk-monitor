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

import { nativeStateFixture } from './helpers/native-state-fixture.mjs';
import { createServiceFixture } from './helpers/service-fixture.mjs';

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { computed, defineComponent, nextTick, ref, watch, effectScope } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { toWorkerMessage } = loadTypeScript(new URL('../src/shared/lib/worker-message.ts', import.meta.url));
const require = createRequire(import.meta.url);
const parser = require('@babel/parser');
const { transformSync } = require('esbuild');
const sourceFile = new URL('../../web-v2/src/components/monitor-echarts/components/grade-option.tsx', import.meta.url);
const nativeFile = new URL('../src/features/charts/components/grade-option.tsx', import.meta.url);
function fixture(file, valid = true) {
  const calls = [];
  const commits = [];
  const messages = [];
  const events = [];
  let exposed;
  const store = {
    state: {
      indexId: '900103',
      indexItem: { ids: ['900103', '900104'], isUnionIndex: true },
      indexSetQueryResult: { row_query_key: 'q', cached_count: 0 },
    },
    getters: { rawFieldList: [] },
    commit: (...args) => commits.push(args),
  };
  const bindings = {
    computed,
    defineComponent,
    nextTick,
    ref,
    watch,
    toWorkerMessage,
    GradeFieldValueType: { VALUE: 'value', REGEXP: 'regexp' },
    useApplicationStore: () => nativeStateFixture(store),
    useStore: () => store,
    useLocale: () => ({ $t: text => text }),
    retrieveRowCacheService: { getRowsByQuery: async () => [] },
    bkMessage(options) { messages.push(options.message); },
    MessagePlugin: Object.assign(() => {}, {error: options => messages.push(options.content)}),
    $http: {
      request: async (...args) => {
        calls.push(JSON.parse(JSON.stringify(args)));
        return { result: false, message: 'test' };
      },
    },
  };
  bindings.ServicesInstance = createServiceFixture(bindings.$http.request);
  let code = readFileSync(file, 'utf8');
  const ast = parser.parse(code, { sourceType: 'module', plugins: ['typescript', 'jsx'] });
  const imports = ast.program.body.filter(node => node.type === 'ImportDeclaration');
  for (const declaration of imports)
    for (const spec of declaration.specifiers)
      if (!(spec.local.name in bindings)) bindings[spec.local.name] = spec.local.name;
  for (const declaration of imports.reverse()) code = code.slice(0, declaration.start) + code.slice(declaration.end);
  if (code.includes('const bkMessage')) delete bindings.bkMessage;
  code = code.replace('export default', 'const __component =');
  const h = (type, props, ...children) => ({ type, props: props || {}, children: children.flat(Infinity) });
  code = transformSync(code, { loader: 'tsx', jsxFactory: '__testH', target: 'es2022' }).code;
  const component = new Function(...Object.keys(bindings), '__testH', `${code}\nreturn __component;`)(
    ...Object.values(bindings),
    h,
  );
  const scope = effectScope();
  const render = scope.run(() =>
    component.setup(
      {},
      {
        emit: (...args) => events.push(args),
        expose: value => {
          exposed = value;
        },
      },
    ),
  );
  const tree = render();
  function find(node, predicate) {
    if (!node || typeof node !== 'object') return;
    if (predicate(node)) return node;
    for (const child of node.children || []) {
      const found = find(child, predicate);
      if (found) return found;
    }
  }
  const form = find(tree, node => node.type === 'bk-form' || node.type === 'Form');
  form.props.ref.value = { validate: async () => valid, clearError() {}, clearValidate() {} };
  const buttons = [];
  function collect(node) {
    if (!node || typeof node !== 'object') return;
    if (node.type === 'bk-button' || node.type === 'Button') buttons.push(node);
    for (const child of node.children || []) collect(child);
  }
  collect(tree);
  return {
    calls,
    messages,
    commits,
    events,
    exposed,
    submit: async () => {
      await buttons[0].props.onClick({ type: 'click' });
      for (let index = 0; index < 8; index++) await Promise.resolve();
    },
    cancel: () => buttons[1].props.onClick({ type: 'click' }),
    stop: () => scope.stop(),
  };
}
test('native grade settings retain the complete V2 union configuration request', async () => {
  const source = fixture(sourceFile);
  const target = fixture(nativeFile);
  try {
    await source.submit();
    await target.submit();
    assert.deepEqual(target.calls, source.calls);
    assert.deepEqual(target.messages, source.messages);
    assert.deepEqual(target.messages, ['test']);
    assert.equal(target.calls[0][0], 'retrieve/setIndexSetCustomConfig');
    assert.equal(target.calls[0][1].data.index_set_config.grade_options.settings.length, 7);
  } finally {
    source.stop();
    target.stop();
  }
});
test('native grade settings do not save when TDesign resolves an error list', async () => {
  const target = fixture(nativeFile, { field: [{ result: false }] });
  try {
    await target.submit();
    assert.deepEqual(target.calls, []);
  } finally {
    target.stop();
  }
});
test('native grade cancel resets the same defaults and emits the source cancellation payload', async () => {
  const source = fixture(sourceFile);
  const target = fixture(nativeFile);
  try {
    await source.cancel();
    await target.cancel();
    assert.deepEqual(JSON.parse(JSON.stringify(target.events)), JSON.parse(JSON.stringify(source.events)));
    assert.equal(target.events[0][0], 'change');
    assert.equal(target.events[0][1].isSave, false);
  } finally {
    source.stop();
    target.stop();
  }
});
