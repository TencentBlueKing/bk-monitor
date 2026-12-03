#!/usr/bin/env node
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
import fs from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { lookup } from 'node:dns/promises';
import { createRequire } from 'node:module';
import { spawnSync } from 'node:child_process';
import { loadConfig, ValidationError } from '../lib/config.mjs';
import { runDoctor } from '../lib/doctor.mjs';
import { syncGlobalSmokeFromSnapshot } from '../lib/sync-global-smoke.mjs';
import { syncGlobalSmokeResponseFromSnapshot } from '../lib/sync-global-smoke-response.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);
const [command, argument, ...rest] = process.argv.slice(2);

const MOCK_RUNNERS = {
  mock: 'e2e-mock.mjs',
  smoke: 'smoke.mjs',
  impact: 'run-impact-e2e.mjs',
  weekly: 'run-weekly-release-e2e.mjs',
  'capture:manage': 'capture-manage-mock.mjs',
  'capture:retrieve': 'capture-retrieve-mock.mjs',
  'capture:ai-native': 'capture-ai-native-mock.mjs',
};

function usage() {
  return `bklog-e2e doctor
bklog-e2e sync-global-smoke --snapshot=<get_repository_directory.json>
bklog-e2e sync-global-smoke-response --snapshot=<get_repository_directory.json>
bklog-e2e mock [args...]
bklog-e2e smoke|impact|weekly [args...]
bklog-e2e capture:manage|capture:retrieve|capture:ai-native [args...]
bklog-e2e validate|run <config.json>
bklog-e2e install <project> [--cursor]

Configure absolute e2e.localMock.dataRoot in .aafe.config.json (outside bklog/web).
Agent syncs GLOBAL_SMOKE via git_code_get_token get_repository_directory, then sync-global-smoke.
Mock responses: remote GLOBAL_SMOKE/response → sync-global-smoke-response.
YAML cases + mock scenes live under the same dataRoot (casesRel / mockRel).
`;
}

function parseFlag(argv, name) {
  const prefix = `--${name}=`;
  const hit = argv.find((item) => item.startsWith(prefix));
  return hit ? hit.slice(prefix.length) : null;
}

async function install(destination) {
  if (!destination) throw new Error('install requires destination project directory');
  const target = path.resolve(destination);
  const installed = path.join(target, '.e2e-skills');
  const skills = await fs.readdir(path.join(ROOT, 'skills'));
  const paths = [installed, ...skills.map((s) => path.join(target, '.agents/skills', s))];
  if (rest.includes('--cursor')) paths.push(path.join(target, '.cursor/rules/bklog-e2e.mdc'));
  for (const p of paths) {
    try {
      await fs.access(p);
      throw new Error('install destination already exists');
    } catch (e) {
      if (e.code !== 'ENOENT') throw e;
    }
  }
  await fs.mkdir(installed, { recursive: true });
  for (const entry of [
    '.codex-plugin',
    'skills',
    'rules',
    'bin',
    'lib',
    'docs',
    'scripts',
    'templates',
    'examples',
    'package.json',
    'README.md',
    'LICENSE',
    'tests',
  ]) {
    await fs.cp(path.join(ROOT, entry), path.join(installed, entry), {
      recursive: true,
      errorOnExist: true,
      force: false,
    });
  }
  await fs.writeFile(path.join(installed, '.gitignore'), 'node_modules/\n.runs/\n.auth/\n*.tgz\n');
  for (const s of skills) {
    const dir = path.join(target, '.agents/skills', s);
    await fs.mkdir(dir, { recursive: true });
    const content = await fs.readFile(path.join(ROOT, 'skills', s, 'SKILL.md'), 'utf8');
    await fs.writeFile(path.join(dir, 'SKILL.md'), content.replaceAll('../../', `${installed}/`));
  }
  if (rest.includes('--cursor')) {
    const dest = path.join(target, '.cursor/rules/bklog-e2e.mdc');
    await fs.mkdir(path.dirname(dest), { recursive: true });
    await fs.copyFile(path.join(ROOT, 'rules/bklog-e2e.mdc'), dest);
  }
  console.log(
    JSON.stringify({
      installed,
      next: `npm --prefix ${installed} install --ignore-scripts`,
      note: 'Add .e2e-skills/.runs and .e2e-skills/node_modules to project ignores. Store E2E cases/mock outside the repository via .aafe.config.json (e2e.localMock.dataRoot).',
    }),
  );
}

function runMockRunner(name, argv) {
  const file = path.join(ROOT, 'lib/mock-runner', MOCK_RUNNERS[name]);
  const result = spawnSync(process.execPath, [file, ...argv], { stdio: 'inherit' });
  process.exitCode = result.status ?? 1;
}

async function main() {
  if (!command || command === '--help' || command === '-h') {
    console.log(usage());
    process.exitCode = command ? 0 : 0;
    return;
  }

  if (command === 'doctor') {
    const report = runDoctor();
    console.log(JSON.stringify(report, null, 2));
    process.exitCode = report.ok ? 0 : 1;
    return;
  }

  if (command === 'sync-global-smoke') {
    const argv = [argument, ...rest].filter(Boolean);
    const snapshotPath = parseFlag(argv, 'snapshot') || (argument && !argument.startsWith('-') ? argument : null);
    if (!snapshotPath) throw new Error('sync-global-smoke requires --snapshot=<get_repository_directory.json>');
    const snapshot = JSON.parse(await fs.readFile(path.resolve(snapshotPath), 'utf8'));
    const result = await syncGlobalSmokeFromSnapshot(snapshot);
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = result.ok ? 0 : 1;
    return;
  }

  if (command === 'sync-global-smoke-response') {
    const argv = [argument, ...rest].filter(Boolean);
    const snapshotPath = parseFlag(argv, 'snapshot') || (argument && !argument.startsWith('-') ? argument : null);
    if (!snapshotPath) {
      throw new Error('sync-global-smoke-response requires --snapshot=<get_repository_directory.json>');
    }
    const snapshot = JSON.parse(await fs.readFile(path.resolve(snapshotPath), 'utf8'));
    const result = await syncGlobalSmokeResponseFromSnapshot(snapshot);
    console.log(JSON.stringify(result, null, 2));
    process.exitCode = result.ok ? 0 : 1;
    return;
  }

  if (Object.hasOwn(MOCK_RUNNERS, command)) {
    const argv = command === 'mock' || command.startsWith('capture')
      ? [argument, ...rest].filter((item) => item != null)
      : [argument, ...rest].filter((item) => item != null);
    return runMockRunner(command, argv);
  }

  if (command === 'install') {
    if (rest.some((x) => x !== '--cursor')) throw new Error('unknown installation argument');
    return install(argument);
  }

  if (!['validate', 'run'].includes(command) || !argument) {
    console.log(usage());
    process.exitCode = 1;
    return;
  }
  if (rest.length) throw new Error('unknown arguments');
  const c = await loadConfig(argument);
  if (command === 'validate') {
    console.log(JSON.stringify({ valid: true, mode: c.mode, cases: c.caseData.length }));
    return;
  }
  if (c.mode === 'mock') {
    const host = new URL(c.baseURL).hostname.replace(/^\[|\]$/g, '');
    const addresses = await lookup(host, { all: true });
    if (!addresses.length || addresses.some((x) => !['127.0.0.1', '::1'].includes(x.address))) {
      throw new Error('mock hostname is not loopback');
    }
  }
  if (c.mode === 'online' && !process.env.BKLOG_E2E_MCP_FILE) {
    throw new Error('online requires private MCP response via BKLOG_E2E_MCP_FILE');
  }
  const run = await fs.mkdtemp(
    path.join(await fs.mkdir(path.join(ROOT, '.runs'), { recursive: true }).then(() => path.join(ROOT, '.runs')), 'run-'),
  );
  await fs.chmod(run, 0o700);
  const config = {
    testDir: path.join(ROOT, 'lib'),
    testMatch: 'cases.spec.mjs',
    workers: 1,
    retries: 0,
    timeout: 60000,
    outputDir: path.join(run, 'artifacts'),
    reporter: [[path.join(ROOT, 'lib/reporter.mjs')]],
    use: {
      headless: true,
      serviceWorkers: 'block',
      trace: 'off',
      video: 'off',
      screenshot: 'off',
      actionTimeout: 10000,
    },
  };
  if (c.mode === 'mock') config.reporter.push(['list']);
  await fs.writeFile(path.join(run, 'playwright.config.mjs'), `export default ${JSON.stringify(config)}`, {
    mode: 0o600,
  });
  const child = spawnSync(
    process.execPath,
    [require.resolve('@playwright/test/cli'), 'test', '-c', path.join(run, 'playwright.config.mjs')],
    {
      stdio: 'inherit',
      env: {
        ...process.env,
        BKLOG_E2E_CONFIG: path.resolve(argument),
        BKLOG_E2E_MODE: c.mode,
        BKLOG_E2E_REPORT: run,
      },
    },
  );
  if (c.mode === 'online') await fs.rm(path.join(run, 'artifacts'), { recursive: true, force: true });
  console.log(JSON.stringify({ report: run, exitCode: child.status ?? 1 }));
  process.exitCode = child.status ?? 1;
}

main().catch((error) => {
  if (error instanceof ValidationError) console.error(error.message);
  console.error(
    'E2E command failed. Check config/schema, .aafe.config.json (e2e.localMock.dataRoot), dependencies and private authentication input; no secret values were logged.',
  );
  process.exitCode = 1;
});
