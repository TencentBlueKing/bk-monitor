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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { createSSRApp, h } from 'vue';
import { m } from '#paraglide/messages.js';
import { readFileSync } from 'node:fs';
import { renderToString } from '@vue/server-renderer';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const keys = JSON.parse(readFileSync(new URL('../src/platform/i18n/legacy-message-keys.json', import.meta.url), 'utf8'));
const { createTranslator } = loadTypeScript(new URL('../src/platform/i18n/translator.ts', import.meta.url), { vue: Vue });
const rich = loadTypeScript(new URL('../src/platform/i18n/rich-translation.ts', import.meta.url), { vue: Vue });
const t = createTranslator(key => m[keys[key] ?? key], () => 'zh-cn');
const SourceTranslation = loadTypeScript(new URL('../src/platform/i18n/translation.ts', import.meta.url), {
  vue: Vue, './i18n': { t }, './rich-translation': rich,
}).default;
async function render(props, children) {
  const key = '（找到 {0} 条结果，用时 {1} 毫秒) {2}';
  const app = createSSRApp({ render: () => h(SourceTranslation, { path: key, ...props }, { default: () => children }) });
  return renderToString(app);
}
test('Paraglide interpolation retains source text, default span, VNodes and missing trailing placeholder', async () => {
  const html = await render({ class: 'time-result' }, [h('span', { class: 'total-count' }, '0'), h('span', '514')]);
  assert.match(html, /^<span class="time-result">（找到 <span class="total-count">0<\/span> 条结果，用时 <span>514<\/span> 毫秒\)/);
  assert.doesNotMatch(html, /\{2\}|undefined|bklog_slot/);
});
test('Paraglide interpolation retains explicit tag and locale override', async () => {
  const html = await render({ tag: 'div', locale: 'en' }, [h('b', '12'), h('i', '20')]);
  assert.match(html, /^<div>/);
  assert.match(html, /<b>12<\/b>/);
  assert.match(html, /<i>20<\/i>/);
  assert.doesNotMatch(html, /找到|\{2\}|bklog_slot/);
});
test('Paraglide interpolation keeps named slots, Fragment contents and node callbacks', async () => {
  const click = () => {};
  const app = createSSRApp({ render: () => h(SourceTranslation, { path: 'action: {action}' }, {
    action: () => [h('button', { onClick: click }, 'retry')],
  }) });
  assert.match(await renderToString(app), /action: <button>retry<\/button>/);
  const fragment = await render({}, [h(Vue.Fragment, null, [h('b', '1'), h('i', '2')])]);
  assert.match(fragment, /<b>1<\/b> 条结果，用时 <i>2<\/i>/);
});
