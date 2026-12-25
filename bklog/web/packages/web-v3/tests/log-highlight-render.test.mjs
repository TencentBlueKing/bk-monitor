/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import * as Vue from 'vue';
import * as jsx from 'vue/jsx-runtime';
import { renderToString } from '@vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const { default: Highlight } = loadTypeScript(new URL('../src/features/retrieval/log-view/highlight-html.tsx', import.meta.url), {
  vue: Vue, 'vue/jsx-runtime': jsx,
}, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' });
const render = props => renderToString(Vue.h(Highlight, props));

test('Vue3 log highlight preserves unique-first matching and filtered/highlight token markers', async () => {
  const html = await render({ item: { log: 'foo foo bar' }, lightList: [
    { str: 'foo', style: 'color:red', isUnique: true },
    { str: 'foo', style: 'color:blue' },
  ] });
  assert.match(html, /log:/);
  assert.match(html, /color:red[^>]*data-index="filter"[^>]*>foo/);
  assert.match(html, /color:blue[^>]*data-index="light"[^>]*>foo/);
  assert.equal((html.match(/data-index=/g) ?? []).length, 2);
});

test('Vue3 log highlight retains source case rules, literal regex escaping and hidden field keys', async () => {
  const html = await render({ item: { log: 'A.B a.b' }, ignoreCase: true, isShowKey: false, lightList: [
    { str: 'a.b', style: 'background:yellow' },
  ] });
  assert.doesNotMatch(html, /log:/);
  assert.equal((html.match(/data-index="light"/g) ?? []).length, 1);
  assert.match(html, /A.B/);
  const insensitive = await render({ item: { log: 'A.B a.b' }, ignoreCase: false, lightList: [
    { str: 'a.b', style: 'background:yellow' },
  ] });
  assert.equal((insensitive.match(/data-index="light"/g) ?? []).length, 2);
});
