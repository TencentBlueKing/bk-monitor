/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { spawnSync } from 'node:child_process';
import { mkdirSync, readdirSync, readFileSync, rmSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { assembleWebIndex } from './assemble-web-index.mjs';

const scriptDir = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(scriptDir, '..');
const v3Root = resolve(webRoot, 'packages/web-v3');
const v2Root = resolve(webRoot, 'packages/web-v2');
const distRoot = resolve(process.env.BKLOG_DIST_ROOT || resolve(webRoot, '../static/dist'));
const manager = JSON.parse(readFileSync(resolve(v3Root, 'package.json'), 'utf8')).packageManager;

function run(command, args, { cwd, env = process.env } = {}) {
  let result = spawnSync(command, args, { cwd, env, stdio: 'inherit' });
  if (!process.env.PNPM && command === (process.env.PNPM || 'pnpm') && result.error?.code === 'ENOENT') {
    result = spawnSync(
      'npm',
      ['--loglevel=error', 'exec', '--yes', '--package', manager, '--', 'pnpm', ...args],
      { cwd, env, stdio: 'inherit' },
    );
  }
  if (result.error) {
    console.error(result.error.message);
    process.exit(1);
  }
  if (result.status !== 0) process.exit(result.status || 1);
}

function runPnpm(args, env = process.env) {
  run(process.env.PNPM || 'pnpm', args, { cwd: v3Root, env });
}

// 1) Vue3 → static/dist/v3
for (const args of [
  ['--ignore-workspace', 'install', '--frozen-lockfile', '--prod=false'],
  ['--ignore-workspace', 'run', 'build'],
]) {
  const env = args.includes('build')
    ? { ...process.env, NODE_ENV: 'production', BKLOG_WEB_DIST_VERSION: 'v3' }
    : process.env;
  runPnpm(args, env);
}

// 2) Vue2 → static/dist/v2
run('npm', ['install', '--legacy-peer-deps'], { cwd: v2Root });
run('npm', ['run', 'build'], {
  cwd: v2Root,
  env: { ...process.env, NODE_ENV: 'production', BKLOG_WEB_DIST_VERSION: 'v2', MONITOR_APP: 'log' },
});

// 3) Root index.html loads v2/v3 assets by window.RUN_WEB_VERSION
mkdirSync(distRoot, { recursive: true });
assembleWebIndex(distRoot);

// Drop leftover flat-layout artifacts at dist root (keep version dirs + chooser files).
const keep = new Set(['v2', 'v3', 'index.html', 'run-web-version.js', '.web-versions.json']);
for (const name of readdirSync(distRoot)) {
  if (keep.has(name)) continue;
  rmSync(resolve(distRoot, name), { recursive: true, force: true });
}
