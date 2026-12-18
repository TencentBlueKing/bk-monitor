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

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync, chmodSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { productionOutput } from '../tools/production-paths.mjs';
import { productionHtml, environmentTemplate } from '../tools/production-delivery.mjs';
import { verifyProductionBuild } from '../tools/verify-production-build.mjs';
import { resolveInstalledLogWeb, syncLegacyDeployment } from '../tools/legacy-static-entry.mjs';
import { verifyLegacyDeployment } from '../tools/verify-legacy-deployment.mjs';
import { parse } from 'yaml';
import { assembleWebIndex } from '../../../scripts/assemble-web-index.mjs';
import { checkDeclarations, checkInstallBoundary, undeclaredImports } from '../tools/check-workspace.mjs';
import { readWorkspaceLock, v3LockInputs } from '../tools/workspace-lock.mjs';

test('production directory and backend runtime template preserve the V2 server contract', () => {
  assert.equal(productionOutput, fileURLToPath(new URL('../../../../static/dist/v3/', import.meta.url)));
  const v2 = readFileSync(new URL('../../web-v2/webpack.config.js', import.meta.url), 'utf8');
  const variables = v2.split('pcBuildVariates: `')[1].split('`,\n};')[0].replaceAll('\\${', '${').trim();
  assert.equal(environmentTemplate.trim(), variables);
  assert.match(variables, /window\.RUN_WEB_VERSION\s*=\s*'\$\{RUN_WEB_VERSION\}'/);
  assert.match(v2, /BKLOG_WEB_DIST_VERSION \|\| 'v2'/);
  const make = readFileSync(new URL('../../../../Makefile', import.meta.url), 'utf8');
  assert.match(make, /cd web && node scripts\/build-web.mjs/);
  const buildWeb = readFileSync(new URL('../../../scripts/build-web.mjs', import.meta.url), 'utf8');
  assert.match(buildWeb, /packages\/web-v2/);
  assert.match(buildWeb, /assembleWebIndex/);
  assert.doesNotMatch(make, /npm install --legacy-peer-deps/);
});
test('HTML uses backend static prefix and preserves the module script bootstrap ordering', () => {
  const html = productionHtml('<head><title>Dev</title><script type="module" src="./assets/app.js"></script><link href="./assets/app.css"></head>');
  assert.match(html, /src="\$\{BK_STATIC_URL\}\/assets\/app.js"/);
  assert.match(html, /href="\$\{BK_STATIC_URL\}\/assets\/app.css"/);
  assert.ok(html.includes('${TITLE}'));
  assert.ok(html.includes('window.AJAX_URL_PREFIX'));
  assert.ok(html.includes('window.BKLOG_RUM'));
});
test('production artifact checks reject missing resources and origin-root asset URLs', t => {
  const dir = mkdtempSync(join(tmpdir(), 'bklog-production-synthetic-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(join(dir, 'assets'));
  writeFileSync(join(dir, 'index.html'), productionHtml('<head><title>x</title><script type="module" src="./assets/app.js"></script><link href="./assets/app.css"></head>'));
  writeFileSync(join(dir, 'assets/app.js'), 'export const synthetic = true;');
  const cssPath = join(dir, 'assets/app.css');
  const inlineSvg = '.synthetic { background-image: url("data:image/svg+xml,%3Csvg%3E%3Cpath fill=\'url(%23pattern-1)\'/%3E%3C/svg%3E"); }';
  writeFileSync(cssPath, inlineSvg);
  writeFileSync(join(dir, 'asset-manifest.js'), 'self.assetData =["__STATIC_URL__assets/app.js","__STATIC_URL__assets/app.css"];');
  assert.equal(verifyProductionBuild(dir).status, 'PRODUCTION_DELIVERY_VERIFIED');
  writeFileSync(cssPath, inlineSvg + '.missing { background-image: url("missing%20image.svg#fragment"); }');
  assert.throws(() => verifyProductionBuild(dir), /Missing\/escaping asset: missing%20image\.svg#fragment/);
  writeFileSync(cssPath, inlineSvg);
  writeFileSync(join(dir, '.env.local'), 'SYNTHETIC_ONLY=true');
  assert.throws(() => verifyProductionBuild(dir), /Private/);
  rmSync(join(dir, '.env.local'));
  writeFileSync(join(dir, 'assets/raw-worker.ts'), 'export type Synthetic = string;');
  assert.throws(() => verifyProductionBuild(dir), /Private/);
  rmSync(join(dir, 'assets/raw-worker.ts'));
  rmSync(join(dir, 'assets/app.css'));
  assert.throws(() => verifyProductionBuild(dir), /Missing/);
});

test('V3 uses the shared web lockfile and leaves the legacy npm packages outside the workspace', () => {
  const webRoot = new URL('../../../', import.meta.url);
  assert.ok(existsSync(new URL('pnpm-lock.yaml', webRoot)));
  assert.equal(existsSync(new URL('../pnpm-lock.yaml', import.meta.url)), false);
  const projects = spawnSync('pnpm', ['list', '--recursive', '--depth=-1', '--json'], {
    cwd: webRoot,
    encoding: 'utf8',
  });
  assert.equal(projects.status, 0, projects.stderr);
  const names = JSON.parse(projects.stdout).map(project => project.name).sort();
  assert.deepEqual(names, ['@bklog/web-tools', '@bklog/web-v3', 'blueking-log']);
  const workspace = parse(readFileSync(new URL('pnpm-workspace.yaml', webRoot), 'utf8'));
  const root = JSON.parse(readFileSync(new URL('package.json', webRoot), 'utf8'));
  const tools = JSON.parse(readFileSync(new URL('scripts/package.json', webRoot), 'utf8'));
  const lock = readWorkspaceLock();
  checkInstallBoundary(workspace, root, lock);
  checkDeclarations(tools, lock.importers.scripts);
  assert.throws(() => checkInstallBoundary(workspace, { devDependencies: { tool: '1' } }, lock), /installed in CI/);
  assert.throws(() => checkInstallBoundary({ ...workspace, packages: ['packages/*'] }, root, lock), /Unexpected workspace/);
});

test('V3 declarations reject stale specs and imports available only from the parent workspace', () => {
  const manifest = { dependencies: { widget: '2.0.0' } };
  const importer = { dependencies: { widget: { specifier: '1.0.0', version: '1.0.0' } } };
  assert.throws(() => checkDeclarations(manifest, importer), /differs from pnpm-lock/);
  const code = `<script setup>
    import 'widget/style.css';
    import '@/local';
    import('@tools/root-only/subpath');
    require('transitive');
    // import 'ignored';
  </script>`;
  assert.deepEqual(undeclaredImports(code, 'sample.vue', new Set(['widget'])), ['@tools/root-only', 'transitive']);
});

test('monitor lock inputs track V3 aliases, peers and optional dependencies but not root-only tools', () => {
  const lock = {
    lockfileVersion: '9.0',
    importers: {
      '.': {},
      scripts: { devDependencies: { tool: { version: '1' } } },
      'packages/web-v3': { devDependencies: { alias: { version: 'widget@1(peer@2)' } } },
    },
    packages: { 'tool@1': {}, 'widget@1': {}, 'peer@2': {}, 'native@1': { resolution: { integrity: 'first' } } },
    snapshots: {
      'tool@1': {},
      'widget@1(peer@2)': { dependencies: { peer: '2' }, optionalDependencies: { native: '1' } },
      'peer@2': { dependencies: { widget: '1(peer@2)' } },
      'native@1': {},
    },
  };
  const fingerprint = () => JSON.stringify(v3LockInputs(lock));
  const before = fingerprint();
  delete lock.importers.scripts.devDependencies.tool;
  delete lock.packages['tool@1'];
  delete lock.snapshots['tool@1'];
  assert.equal(fingerprint(), before);
  lock.packages['native@1'].resolution.integrity = 'second';
  assert.notEqual(fingerprint(), before);
  delete lock.snapshots['peer@2'];
  assert.throws(fingerprint, /Missing workspace lock entry/);
});

test('Make installer works on npm-only hosts and builds V3 then V2 into versioned dist dirs', t => {
  const dir = mkdtempSync(join(tmpdir(), 'bklog-build-bootstrap-synthetic-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const trace = join(dir, 'trace.txt'), shim = join(dir, 'npm');
  writeFileSync(
    shim,
    `#!/bin/sh
printf '%s\\n' "$PWD|$NODE_ENV|$*" >> "$SYNTHETIC_TRACE"
# Pretend V2 install/build succeed without touching the real tree.
case "$*" in
  *'install --legacy-peer-deps'*|*'run build'*) exit 0 ;;
esac
`,
  );
  chmodSync(shim, 0o755);
  const fakeDist = join(dir, 'dist');
  mkdirSync(join(fakeDist, 'v3'), { recursive: true });
  mkdirSync(join(fakeDist, 'v2'), { recursive: true });
  writeFileSync(
    join(fakeDist, 'v3', 'index.html'),
    '<head><link href="${BK_STATIC_URL}/assets/v3.css"><script type="module" src="${BK_STATIC_URL}/assets/v3.js"></script></head>',
  );
  writeFileSync(
    join(fakeDist, 'v2', 'index.html'),
    '<head><link href="${BK_STATIC_URL}/css/v2.css"><script src="${BK_STATIC_URL}/js/v2.js"></script></head>',
  );
  writeFileSync(join(fakeDist, 'stale-root.txt'), 'remove-me');
  const result = spawnSync(process.execPath, [fileURLToPath(new URL('../../../scripts/build-web.mjs', import.meta.url))], {
    env: {
      ...process.env,
      PATH: dir,
      PNPM: '',
      NODE_ENV: 'development',
      SYNTHETIC_TRACE: trace,
      BKLOG_DIST_ROOT: fakeDist,
    },
    encoding: 'utf8',
  });
  assert.equal(result.status, 0, result.stderr);
  const lines = readFileSync(trace, 'utf8').trim().split('\n');
  assert.ok(lines.length >= 4, `expected V3(pnpmx2)+V2(npmx2) calls, got ${lines.length}`);
  const webRoot = fileURLToPath(new URL('../../../', import.meta.url)).replace(/\/$/, '');
  const { packageManager } = JSON.parse(readFileSync(join(webRoot, 'package.json'), 'utf8'));
  assert.match(packageManager, /^pnpm@\d+\.\d+\.\d+$/);
  const pnpm = `--loglevel=error exec --yes --package ${packageManager} -- pnpm`;
  assert.equal(lines[0], `${webRoot}|development|${pnpm} --filter @bklog/web-v3 --fail-if-no-match install --frozen-lockfile --prod=false`);
  assert.equal(lines[1], `${webRoot}|production|${pnpm} --dir packages/web-v3 run build`);
  assert.ok(lines.some(line => line.includes('/packages/web-v2|') && line.includes('|install --legacy-peer-deps')));
  assert.ok(lines.some(line => line.includes('/packages/web-v2|') && /\|production\|run build$/.test(line)));
  const rootIndex = readFileSync(join(fakeDist, 'index.html'), 'utf8');
  assert.match(rootIndex, /window\.RUN_WEB_VERSION/);
  assert.match(rootIndex, /"v3"\s*:/);
  assert.match(rootIndex, /assets\/v3\.js/);
  assert.match(rootIndex, /js\/v2\.js/);
  assert.ok(existsSync(join(fakeDist, 'run-web-version.js')));
  assert.equal(existsSync(join(fakeDist, 'stale-root.txt')), false);
});

test('V3 management shell precedes the entry module, skips other modes and cleans up before Vue starts', t => {
  const dir = mkdtempSync(join(tmpdir(), 'bklog-shell-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  for (const version of ['v2', 'v3']) {
    mkdirSync(join(dir, version));
    writeFileSync(join(dir, version, 'index.html'), '<script src="app.js"></script>');
  }
  assembleWebIndex(dir);
  const production = readFileSync(join(dir, 'index.html'), 'utf8');
  const development = readFileSync(new URL('../src/index.html', import.meta.url), 'utf8');
  assert.ok(production.includes('id="bklog-manage-skeleton-style"'));
  const chooser = production.match(/<body>[\s\S]*?<script>([\s\S]*?)<\/script>/)[1];
  const standalone = development.match(/<script id="bklog-manage-bootstrap">([\s\S]*?)<\/script>/)[1];
  function run(script, hash, version = 'V3', timing = true) {
    const events = [];
    const location = { hash, search: '' };
    const window = Object.assign(new EventTarget(), {
      RUN_WEB_VERSION: version, AJAX_URL_PREFIX: '/', BK_LOGIN_URL: '/',
      performance: timing ? { mark: name => events.push(name) } : undefined,
    });
    let shell;
    const document = {
      getElementById: () => shell,
      createElement: tag => Object.assign(new EventTarget(), {
        tag, setAttribute() {}, remove() { shell = undefined; },
      }),
      body: { appendChild(el) { events.push(el.tag); if (el.tag === 'div') shell = el; } },
    };
    vm.runInNewContext(script, { window, location, document, URLSearchParams });
    return { events, location, window, shell: () => shell };
  }
  for (const script of [standalone, chooser]) {
    const entry = run(script, '#/manage');
    assert.deepEqual(entry.events, ['div', 'bklog:manage-shell', ...(script === chooser ? ['script'] : [])]);
    assert.match(entry.shell().innerHTML, /bklog-manage-skeleton--layout/);
    entry.shell().dispatchEvent(new Event('bklog:release'));
    assert.equal(entry.shell(), undefined);
    for (const hash of ['#/manage?hl=1', '#/retrieve', '#/management']) assert.equal(run(script, hash).shell(), undefined);
    assert.equal(run(script, '#/manage', 'V2').shell(), undefined);
    const failed = run(script, '#/manage/list', 'V3', false);
    assert.ok(failed.shell());
    failed.window.dispatchEvent(new Event('unhandledrejection'));
    assert.equal(failed.shell(), undefined);
    const redirected = run(script, '#/manage/list');
    redirected.location.hash = '#/retrieve';
    redirected.window.dispatchEvent(new Event('hashchange'));
    assert.equal(redirected.shell(), undefined);
  }
  assert.equal(run(chooser, '#/manage?RUN_WEB_VERSION=V2').shell(), undefined);
  assert.ok(run(chooser, '#/manage?RUN_WEB_VERSION=V3', 'V2').shell());
  assert.equal(run(chooser, '#/manage', '').shell(), undefined);
  assert.equal(run(chooser, '#/manage', '${RUN_WEB_VERSION}').shell(), undefined);
  assert.match(readFileSync(join(dir, 'run-web-version.js'), 'utf8'), /window\.RUN_WEB_VERSION\s*=\s*window\.RUN_WEB_VERSION\s*\|\|\s*'V2'/);
});

test('RUN_WEB_VERSION prioritizes URL query (search/hash) over injected window.RUN_WEB_VERSION without localStorage leakage', () => {
  const chooserHtml = readFileSync(new URL('../../../scripts/index-web-version.html', import.meta.url), 'utf8');
  const scriptMatch = chooserHtml.match(/<body>[\s\S]*?<script>([\s\S]*?)<\/script>/);
  assert.ok(scriptMatch, 'chooser script not found');
  const catalog = {
    v2: { css: [{ href: 'css/v2.css' }], js: [{ src: 'js/v2.js', module: false }], links: [] },
    v3: { css: [{ href: 'assets/v3.css' }], js: [{ src: 'assets/v3.js', module: true }], links: [] },
  };
  const scriptBody = scriptMatch[1].replace('{/*BKLOG_VERSION_CATALOG*/}', JSON.stringify(catalog));

  const runCase = ({ search = '', hash = '', injected = '', stored = '' }) => {
    const appendedScripts = [];
    const appendedLinks = [];
    const win = {
      AJAX_URL_PREFIX: '/api/v1/',
      BK_LOGIN_URL: 'https://login.example.invalid/',
      BK_STATIC_URL: '/static/dist',
      RUN_WEB_VERSION: injected,
    };
    const sandbox = {
      window: win,
      location: { search, hash },
      URLSearchParams,
      localStorage: {
        getItem: () => stored,
        setItem: () => {
          throw new Error('localStorage.setItem must not be called');
        },
      },
      document: {
        createElement: tag => ({ tag }),
        head: { appendChild: el => appendedLinks.push(el) },
        body: { appendChild: el => appendedScripts.push(el) },
        getElementById: () => ({ textContent: '' }),
      },
      console,
    };
    vm.runInNewContext(scriptBody, sandbox);
    return { version: win.RUN_WEB_VERSION, staticUrl: win.BK_STATIC_URL, scripts: appendedScripts.map(s => s.src) };
  };

  // 1. URL search query overrides injected version
  const fromSearch = runCase({ search: '?RUN_WEB_VERSION=V2', injected: 'V3' });
  assert.equal(fromSearch.version, 'V2');
  assert.equal(fromSearch.staticUrl, '/static/dist/v2');
  assert.deepEqual(fromSearch.scripts, ['/static/dist/v2/js/v2.js']);

  // 2. URL hash query overrides injected version (case-insensitive)
  const fromHash = runCase({ hash: '#/retrieve?spaceUid=demo&run_web_version=v2', injected: 'V3' });
  assert.equal(fromHash.version, 'V2');
  assert.deepEqual(fromHash.scripts, ['/static/dist/v2/js/v2.js']);

  // 3. No URL query -> uses injected value, ignoring stale localStorage
  const fromInjected = runCase({ injected: 'v2', stored: 'V3' });
  assert.equal(fromInjected.version, 'V2');
  assert.deepEqual(fromInjected.scripts, ['/static/dist/v2/js/v2.js']);

  // 4. Invalid URL query falls back to injected value
  const invalidQuery = runCase({ search: '?RUN_WEB_VERSION=unknown', injected: 'V2' });
  assert.equal(invalidQuery.version, 'V2');
  assert.deepEqual(invalidQuery.scripts, ['/static/dist/v2/js/v2.js']);

  // 5. Missing query + unrendered placeholder falls back to default V2, ignoring stale localStorage
  const fallbackDefault = runCase({ injected: '${RUN_WEB_VERSION}', stored: 'V3' });
  assert.equal(fallbackDefault.version, 'V2');
  assert.equal(fallbackDefault.staticUrl, '/static/dist/v2');
  assert.deepEqual(fallbackDefault.scripts, ['/static/dist/v2/js/v2.js']);

  // 6. Missing query + invalid injected value falls back to default V2
  const invalidInjected = runCase({ injected: 'unknown', stored: 'V3' });
  assert.equal(invalidInjected.version, 'V2');
  assert.deepEqual(invalidInjected.scripts, ['/static/dist/v2/js/v2.js']);

  // 7. URL query can explicitly select V3 even when injected value is missing or invalid
  const queryV3 = runCase({ search: '?RUN_WEB_VERSION=V3', injected: '${RUN_WEB_VERSION}' });
  assert.equal(queryV3.version, 'V3');
  assert.equal(queryV3.staticUrl, '/static/dist/v3');
  assert.deepEqual(queryV3.scripts, ['/static/dist/v3/assets/v3.js']);
});

test('legacy V1 deployment syncs in real time from installed @blueking/log-web matching package.json', t => {
  const dir = mkdtempSync(join(tmpdir(), 'bklog-legacy-sync-synthetic-'));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  const pkgJson = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
  const resolved = resolveInstalledLogWeb();
  assert.equal(resolved.version, pkgJson.dependencies['@blueking/log-web']);

  const synced = syncLegacyDeployment(dir);
  assert.equal(synced.version, resolved.version);
  assert.deepEqual(synced.entry, resolved.entry);

  const verified = verifyLegacyDeployment(dir);
  assert.equal(verified.status, 'STATIC_DELIVERY_VERIFIED');
  assert.equal(verified.version, resolved.version);

  const manifestPath = join(dir, 'legacy-v1/sealed-manifest.json');
  const stale = JSON.parse(readFileSync(manifestPath, 'utf8'));
  writeFileSync(manifestPath, JSON.stringify({ ...stale, version: '0.0.0-stale' }));
  assert.throws(() => verifyLegacyDeployment(dir), /does not match installed @blueking\/log-web/);

  writeFileSync(manifestPath, JSON.stringify(stale));
  writeFileSync(join(dir, 'legacy-v1/assets/stale-leftover.js'), '// stale');
  assert.throws(() => verifyLegacyDeployment(dir), /do not match installed @blueking\/log-web dist files/);
});
