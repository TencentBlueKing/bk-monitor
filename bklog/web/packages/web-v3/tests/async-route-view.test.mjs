/* Copyright (C) 2021 THL A29 Limited, a Tencent company.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS), MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { createSSRApp, h, ref } from 'vue';
import { renderToString } from '@vue/server-renderer';
import ts from 'typescript';
const require = createRequire(import.meta.url);
const source = readFileSync(new URL('../src/app/router/async-view.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } });
const api = {};
new Function('require', 'exports', outputText)(require, api);
for (const enabled of [false, true]) {
  test(`version hook resolves only selected async loader: ${enabled}`, async () => {
    const called = [];
    const view = api.createVersionedAsyncView(() => ref(enabled),
      async () => { called.push('current'); return { render: () => h('main', 'current') }; },
      async () => { called.push('previous'); return { render: () => h('main', 'previous') }; });
    const expected = enabled ? 'current' : 'previous';
    assert.equal(await renderToString(createSSRApp(view)), `<main>${expected}</main>`);
    assert.deepEqual(called, [expected]);
  });
  test(`management hook preserves showSubNav flag: ${enabled}`, async () => {
    const view = api.createManageAsyncView(() => ref(enabled), async () => ({
      props: ['showSubNav'], render() { return h('aside', String(this.showSubNav)); },
    }));
    assert.equal(await renderToString(createSSRApp(view)), `<aside>${!enabled}</aside>`);
  });
  test(`version hook accepts loadingComponent option without invoking unselected loader: ${enabled}`, async () => {
    const called = [];
    const Loading = { render: () => h('div', { 'data-testid': 'route-loading' }, 'loading') };
    const view = api.createVersionedAsyncView(
      () => ref(enabled),
      async () => { called.push('current'); return { render: () => h('main', 'current') }; },
      async () => { called.push('previous'); return { render: () => h('main', 'previous') }; },
      { loadingComponent: Loading, delay: 0 },
    );
    const expected = enabled ? 'current' : 'previous';
    assert.equal(await renderToString(createSSRApp(view)), `<main>${expected}</main>`);
    assert.deepEqual(called, [expected]);
  });
}
