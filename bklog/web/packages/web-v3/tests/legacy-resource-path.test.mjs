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
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import ts from 'typescript';
import { buildSealedManifest, resolveInstalledLogWeb } from '../tools/legacy-static-entry.mjs';

const installed = resolveInstalledLogWeb();
const { entryJs, entryCss } = installed.entry;
const localRoot = 'https://example.test/logs/legacy-v1/assets/';
const source = readFileSync(new URL('../src/features/retrieval/classic/helper.ts', import.meta.url), 'utf8');
const code = ts.transpileModule(source.replaceAll('import.meta.env', 'viteEnv'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
}).outputText;
const evaluate = new Function('exports', 'require', 'window', 'fetch', 'viteEnv', code);

function load({ dev = false, staticRoot, fetch } = {}) {
  const exports = {};
  evaluate(
    exports,
    createRequire(import.meta.url),
    { location: new URL('https://example.test/logs/#/retrieve/900101'), BK_STATIC_URL: staticRoot },
    fetch,
    { BASE_URL: dev ? '/logs/' : './', DEV: dev },
  );
  return exports;
}

test('V1 entry and webpack lazy chunks share sealed assets under the deployment base', () => {
  const helper = load();
  assert.equal(
    helper.getLegacyAssetRoot('/', 'https://example.test/#/retrieve/900101'),
    'https://example.test/legacy-v1/assets/',
  );
  assert.equal(helper.getLegacyAssetRoot('./', 'https://example.test/logs/#/retrieve/900101'), localRoot);
  assert.equal(helper.getResourceUrl(entryJs), localRoot + entryJs);
  assert.ok(helper.getEnvVariables(false).includes(`window.__WEBPACK_PUBLIC_PATH__ = "${localRoot}";`));
  const dev = load({ dev: true, staticRoot: '/synthetic/static/dist' });
  assert.equal(dev.getResourceUrl(entryJs), localRoot + entryJs);
  assert.ok(dev.getEnvVariables(true).includes(`window.__WEBPACK_PUBLIC_PATH__ = "${localRoot}";`));
});

test('V1 validation rejects successful SPA HTML fallback instead of executing it as JavaScript', async () => {
  const helper = load({
    fetch: async () => new Response(null, { headers: { 'content-type': 'text/html; charset=utf-8' } }),
  });
  assert.equal(await helper.checkResourceExists('/missing.js'), false);
  assert.equal((await helper.validateResources()).valid, false);
});

test('V1 validation accepts real script and style responses and rejects missing resources', async () => {
  const types = new Map([
    [localRoot + entryJs, 'application/javascript'],
    [localRoot + entryCss, 'text/css'],
  ]);
  const helper = load({
    fetch: async (url, { method }) => {
      const type = types.get(url);
      if (method !== 'HEAD' || !type) return new Response(null, { status: 404 });
      return new Response(null, { headers: { 'content-type': type } });
    },
  });
  assert.deepEqual(await helper.validateResources(), { valid: true });
  assert.equal(await helper.checkResourceExists('/missing.css'), false);
  types.delete(localRoot + entryCss);
  assert.equal((await helper.validateResources()).valid, false);
});

test('V1 font adapter uses sealed font files and wins over lazy legacy icon styles', () => {
  const helper = load({ dev: true });
  const manifest = buildSealedManifest(installed);
  const css = helper.getLegacyFontStyles(localRoot);
  assert.equal(helper.LEGACY_FONT_FACES.length, 7);
  for (const font of helper.LEGACY_FONT_FACES) {
    assert.ok(manifest.files.some(file => file.path === `fonts/${font.file}`), font.file);
    const bytes = readFileSync(resolve(installed.distDir, 'fonts', font.file));
    assert.ok(bytes.length > 100, font.file);
    assert.ok(css.includes(`${localRoot}fonts/${font.file}`));
    if (font.selector) assert.ok(css.includes(`html body ${font.selector}{font-family:"${font.family}"!important;}`));
  }
  assert.match(css, /html body \.bk-icon/);
  assert.match(css, /html body \.bklog-icon/);
  assert.doesNotMatch(css, /url\(["']?\/fonts\//);
  const html = helper.generateIframeSrcdoc(true);
  const link = html.indexOf(`<link rel="stylesheet" href="${localRoot}${entryCss}">`);
  assert.ok(link >= 0 && html.indexOf(css) > link);
});

test('V1 follows the backend static root for app-subpath and CDN deployments', () => {
  for (const base of ['/synthetic/static/dist', 'https://cdn.example.invalid/app/static/dist']) {
    const helper = load({ staticRoot: base });
    const root = new URL(base + '/legacy-v1/assets/', 'https://example.test').href;
    assert.equal(helper.getResourceUrl(entryJs), root + entryJs);
    const html = helper.generateIframeSrcdoc(false);
    assert.ok(html.includes(`script.src = "${root}${entryJs}";`));
    assert.ok(html.includes(`<link rel="stylesheet" href="${root}${entryCss}">`));
    assert.ok(html.includes(`window.__WEBPACK_PUBLIC_PATH__ = "${root}";`));
  }
});
