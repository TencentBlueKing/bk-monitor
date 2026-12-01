/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, mkdtempSync, mkdirSync, writeFileSync, rmSync, chmodSync, existsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { productionOutput } from '../tools/production-paths.mjs';
import { productionHtml, environmentTemplate } from '../tools/production-delivery.mjs';
import { verifyProductionBuild } from '../tools/verify-production-build.mjs';
import { resolveInstalledLogWeb, syncLegacyDeployment } from '../tools/legacy-static-entry.mjs';
import { verifyLegacyDeployment } from '../tools/verify-legacy-deployment.mjs';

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
  assert.ok(lines[0].includes('/packages/web-v3|') && lines[0].includes('|--loglevel=error exec --yes --package pnpm@'));
  assert.match(lines[0], /--ignore-workspace install --frozen-lockfile --prod=false$/);
  assert.match(lines[1], /\|production\|--loglevel=error exec --yes --package pnpm@/);
  assert.match(lines[1], /--ignore-workspace run build$/);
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
