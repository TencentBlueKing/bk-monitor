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
import { readFileSync } from 'node:fs';
import * as Vue from 'vue';
import { m } from '#paraglide/messages.js';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const read = path => JSON.parse(readFileSync(new URL(path, import.meta.url), 'utf8'));
const keys = read('../src/platform/i18n/legacy-message-keys.json');
const catalogs = Object.fromEntries(['zh-cn', 'en'].map(locale => [locale, read(`../src/platform/i18n/messages/${locale}.json`)]));
const { createTranslator } = loadTypeScript(new URL('../src/platform/i18n/translator.ts', import.meta.url), {vue: Vue});
test('V3 catalogs match compiled messages and legacy keys share IDs only for punctuation aliases', () => {
  const canonicalKeys = new Map();
  for (const [key, id] of Object.entries(keys)) {
    const canonical = key.replace(/。$/, '');
    if (canonicalKeys.has(id)) assert.equal(canonicalKeys.get(id), canonical, `unexpected collision: ${key}`);
    else canonicalKeys.set(id, canonical);
  }
  const ids = Object.keys(catalogs['zh-cn']).sort();
  assert.deepEqual(Object.keys(catalogs.en).sort(), ids);
  assert.deepEqual(Object.keys(m).sort(), ids);
  for (const [id, key] of canonicalKeys) assert.ok(Object.hasOwn(m, id), key);
  for (const id of ids) {
    assert.equal(typeof m[id], 'function', id);
    for (const locale of ['zh-cn', 'en']) assert.equal(typeof catalogs[locale][id], 'string', `${locale}:${id}`);
  }
});

test('illustrated empty states distinguish missing data from no search matches in both locales', () => {
  for (const [locale, empty, noMatches] of [
    ['zh-cn', '暂无数据', '搜索无结果'],
    ['en', 'No data', 'No search results'],
  ]) {
    const t = createTranslator(key => m[keys[key] ?? key], () => locale);
    assert.equal(t('暂无数据'), empty);
    assert.equal(t('搜索无结果'), noMatches);
  }
});

test('compiled Paraglide preserves the full source catalog text and list/named interpolation', () => {
  const failures = [];
  let checked = 0;
  for (const locale of ['zh-cn', 'en']) {
    const t = createTranslator(key => m[keys[key] ?? key], () => locale);
    const messages = new Map(Object.entries(keys));
    for (const id of Object.keys(catalogs[locale])) messages.set(id, id);
    for (const [key, id] of messages) {
      const source = catalogs[locale][id];
      const names = [...source.matchAll(/\{([\w$]+)\}/g)].map(match => match[1]);
      const inputs = value => names.every(name => /^\d+$/.test(name)) ? Array.from({length: Math.max(-1, ...names.map(Number)) + 1}, () => value) : Object.fromEntries(names.filter(name => !/^\d+$/.test(name)).map(name => [name, value]));
      const fixtures = [undefined, inputs('fixture'), inputs(12)];
      for (const values of fixtures) {
        const expected = source.replace(/\{(?:'([^']*)'|([\w$]+))\}/g, (_, literal, name) => literal ?? String(values?.[name] ?? ''));
        const actual = t(key, values);
        if (actual !== expected && failures.length < 15) failures.push({locale, key, expected, actual});
        checked++;
      }
    }
  }
  assert.deepEqual(failures, []);
  assert.ok(checked > 16000);
});

test('legacy interpolation preserves zero, false, null, structured values and untranslated fallback', () => {
  const key = '总共 {0} 条';
  const t = createTranslator(() => undefined, () => 'zh-cn');
  for (const [value, expected] of [[0, '0'], [false, 'false'], [null, ''], [undefined, ''], [{a:1}, Vue.toDisplayString({a:1})], [[1,2], Vue.toDisplayString([1,2])]]) assert.equal(t(key, [value]), `总共 ${expected} 条`);
  assert.equal(t(key, {0: 12}), '总共 12 条');
  assert.equal(t('unknown {name}', {name:'fixture'}), 'unknown fixture');
  assert.equal(t('unknown', 'fallback text'), 'fallback text');
});

test('V3 package installation excludes the old translation engine, including SDK transitive declarations', async () => {
  const { createRequire } = await import('node:module');
  const { hooks } = createRequire(import.meta.url)('../../../.pnpmfile.cjs');
  const manifest = read('../package.json');
  for (const field of ['dependencies', 'devDependencies', 'peerDependencies', 'optionalDependencies']) {
    assert.equal(manifest[field]?.['vue-i18n'], undefined);
    const filtered = hooks.readPackage({ name: 'synthetic-sdk', [field]: { 'vue-i18n': '8.0.0', vue: '3.0.0' } });
    assert.equal(filtered[field]['vue-i18n'], undefined);
    assert.equal(filtered[field].vue, '3.0.0');
  }
  assert.doesNotMatch(readFileSync(new URL('../../../pnpm-lock.yaml', import.meta.url), 'utf8'), /vue-i18n|@intlify\//);
});

test('internal fetch sends X-Bk-Language-Code and dev proxy merges blueking_language cookie', async () => {
  const requestSource = readFileSync(new URL('../src/platform/request/index.ts', import.meta.url), 'utf8');
  const viteBaseSource = readFileSync(new URL('../vite.base.config.ts', import.meta.url), 'utf8');

  assert.match(requestSource, /headers\['X-Bk-Language-Code'\]\s*=\s*i18n\.getLocale\(\)/);
  assert.match(viteBaseSource, /export function mergeDevProxyCookie\(/);
  assert.match(viteBaseSource, /proxyReq\.setHeader\('Cookie', mergeDevProxyCookie\(liveCookie, incomingCookie\)\)/);

  const prevNodeEnv = process.env.NODE_ENV;
  process.env.NODE_ENV = 'production';
  try {
    const { mergeDevProxyCookie } = await import('../vite.base.config.ts');
    assert.equal(mergeDevProxyCookie('session=synthetic_a', ''), 'session=synthetic_a; blueking_language=zh-cn');
    assert.equal(
      mergeDevProxyCookie('session=synthetic_a', 'blueking_language=en; theme=light'),
      'session=synthetic_a; blueking_language=en',
    );
    assert.equal(
      mergeDevProxyCookie('session=synthetic_a; blueking_language=en', ''),
      'session=synthetic_a; blueking_language=en',
    );
    assert.equal(
      mergeDevProxyCookie('session=synthetic_a; blueking_language=en', 'blueking_language=zh-cn'),
      'session=synthetic_a; blueking_language=zh-cn',
    );
  } finally {
    if (prevNodeEnv === undefined) delete process.env.NODE_ENV;
    else process.env.NODE_ENV = prevNodeEnv;
  }
});
