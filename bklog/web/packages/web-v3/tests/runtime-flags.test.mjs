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
import { test } from 'node:test';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = path => new URL(`../src/${path}`, import.meta.url);
const { isRuntimeFlag, readRuntimeFlag, parseRuntimeBoolean } = loadTypeScript(source('shared/utils/runtime-flags.ts'));

test('only registered flags normalize Dev strings and template booleans', () => {
  for (const key of ['IS_EXTERNAL', 'ENABLE_CHECK_COLLECTOR', 'ESB_DISABLED', 'SHOW_PERSONAL_SETTINGS', 'BKLOG_RUM_ENABLED']) {
    assert.equal(isRuntimeFlag(key), true);
    for (const value of [true, false]) {
      assert.equal(readRuntimeFlag(key, { [key]: value }), value);
      assert.equal(readRuntimeFlag(key, { [key]: ` ${String(value).toUpperCase()} ` }), value);
    }
    assert.equal(readRuntimeFlag(key, {}), key === 'SHOW_PERSONAL_SETTINGS');
  }
  for (const key of ['TITLE_MENU', 'FEATURE_TOGGLE', 'constructor']) assert.equal(isRuntimeFlag(key), false);
  for (const raw of [null, undefined, '', 'invalid', {}, []]) assert.equal(parseRuntimeBoolean(raw), false);
  assert.equal(readRuntimeFlag('IS_EXTERNAL', { IS_EXTERNAL: 'invalid' }), true);
  assert.equal(readRuntimeFlag('ENABLE_CHECK_COLLECTOR', { ENABLE_CHECK_COLLECTOR: 'invalid' }), false);
});

test('index selector and management redirect agree across host injection formats', t => {
  const previous = globalThis.window;
  globalThis.window = {};
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });

  const selector = loadTypeScript(source('features/retrieval/workbench/components/index-set-choice/content.tsx'), {
    vue: { ...Vue, onMounted() {} },
    'vue-router': { useRoute: () => ({ query: {} }) },
    '@/shared/composables/use-locale': () => ({ $t: key => key }),
    '../../../../../app/state/store.type.ts': { BK_LOG_STORAGE: {} },
    './use-choice': () => ({}),
    './common-list': {},
    './index-set-list': {},
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }).default;
  const [manage] = loadTypeScript(source('app/router/manage.ts'), {
    './async-view': loadTypeScript(source('app/router/async-view.ts'), { vue: Vue }),
    './use-manage-version': { useManageVersion: () => Vue.ref(true) },
    '@/shared/composables/use-locale': { t: key => key },
    '@/shared/ui/loading/route-view-skeleton': {},
  }).default();

  for (const value of [false, 'false', true, 'true']) {
    window.IS_EXTERNAL = value;
    const external = value === true || value === 'true';
    const render = selector.setup({ activeId: 'single', type: 'single', value: [] }, { emit() {}, expose() {} });
    const tabs = render().children[0].children[0].children.map(tab => tab.key);
    assert.deepEqual(tabs, external ? ['single', 'history', 'favorite'] : ['single', 'union', 'history', 'favorite']);
    const { path } = manage.redirect({ query: {} });
    assert.equal(path, external ? '/manage/log-extract-task' : '/manage/log-collection/collection-item');
  }
});
