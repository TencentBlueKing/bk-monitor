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

import { spawnSync } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { sceneOf } from './select-impact-cases.mjs';
import { listYamlCases } from './select-mock-cases.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const SELECT = path.join(HERE, 'select-impact-cases.mjs');
const RUNNER = path.join(HERE, 'e2e-mock.mjs');

const DEFAULT_RETRIEVE_SCENE = process.env.BKLOG_MOCK_SCENE || 'retrieve-default';
const SMOKE_SCENES = [
  { scene: DEFAULT_RETRIEVE_SCENE, entryIncludes: '/retrieve' },
  { scene: 'manage-log-collection', entryIncludes: '/manage,/template-manage' },
];

function usage() {
  return `Usage:
  node .docs/architecture-chema/工具/run-weekly-release-e2e.mjs [--prs=<url,...>] [--files=a,b] [--impact-json=<file>] [--no-smoke] [--headed] [--no-webpack]

  按 TAPD/PR 影响对照 cases 跑 mock 自测，再按 mock 场景批量跑全量冒烟。跳过登录。
`;
}

function parseArgs(argv) {
  const out = {
    prs: '',
    files: '',
    impactJson: '',
    smoke: true,
    headed: false,
    webpack: true,
    baseUrl: '',
    help: false,
  };
  for (const arg of argv) {
    if (arg === '--help' || arg === '-h') out.help = true;
    else if (arg === '--no-smoke') out.smoke = false;
    else if (arg === '--headed') out.headed = true;
    else if (arg === '--no-webpack') out.webpack = false;
    else if (arg.startsWith('--prs=')) out.prs = arg.slice('--prs='.length);
    else if (arg.startsWith('--files=')) out.files = arg.slice('--files='.length);
    else if (arg.startsWith('--impact-json=')) out.impactJson = arg.slice('--impact-json='.length);
    else if (arg.startsWith('--base-url=')) out.baseUrl = arg.slice('--base-url='.length);
  }
  return out;
}

function runNode(script, args, inherit = false) {
  return spawnSync(process.execPath, [script, ...args], {
    cwd: WEB,
    encoding: 'utf8',
    stdio: inherit ? 'inherit' : 'pipe',
    maxBuffer: 20 * 1024 * 1024,
  });
}

function parseJsonOutput(stdout) {
  const text = String(stdout || '').trim();
  const start = text.lastIndexOf('\n{') >= 0 ? text.lastIndexOf('\n{') + 1 : text.indexOf('{');
  if (start < 0) throw new Error('command did not print JSON');
  return JSON.parse(text.slice(start));
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }
  if (!args.prs && !args.files && !args.impactJson) {
    throw new Error('weekly release needs --prs= and/or --files= / --impact-json= from frontend TAPD + PR');
  }

  const day = new Date().toISOString().slice(0, 10);
  const reportDir = path.join(ARCH, 'tests', 'e2e-mock', 'weekly', day);
  await mkdir(reportDir, { recursive: true });

  const selectArgs = ['--no-diff', `--out=${path.join(reportDir, 'impact-selected.json')}`];
  if (args.prs) selectArgs.push(`--prs=${args.prs}`);
  if (args.files) selectArgs.push(`--files=${args.files}`);
  if (args.impactJson) selectArgs.push(`--impact-json=${args.impactJson}`);

  const selectedRun = runNode(SELECT, selectArgs);
  if (selectedRun.stdout) process.stdout.write(selectedRun.stdout);
  if (selectedRun.status !== 0) {
    if (selectedRun.stderr) process.stderr.write(selectedRun.stderr);
    process.exitCode = selectedRun.status ?? 1;
    return;
  }
  const plan = parseJsonOutput(selectedRun.stdout);

  const runFlags = [];
  if (args.headed) runFlags.push('--headed');
  if (!args.webpack) runFlags.push('--no-webpack');
  if (args.baseUrl) runFlags.push(`--base-url=${args.baseUrl}`);

  const impactResults = [];
  let failed = 0;
  for (const scene of plan.scenes || []) {
    const sceneDir = path.join(reportDir, `impact-${scene.scene}`);
    const run = runNode(
      RUNNER,
      [`--scene=${scene.scene}`, `--ids=${scene.ids.join(',')}`, `--report-dir=${sceneDir}`, ...runFlags],
      true,
    );
    const item = { suite: 'impact', scene: scene.scene, ids: scene.ids, cases: scene.cases, exitCode: run.status ?? 1, ok: run.status === 0 };
    impactResults.push(item);
    if (!item.ok) failed += 1;
  }

  const smokeResults = [];
  if (args.smoke) {
    for (const item of SMOKE_SCENES) {
      const sceneDir = path.join(reportDir, `smoke-${item.scene}`);
      const run = runNode(RUNNER, [`--scene=${item.scene}`, '--all', `--report-dir=${sceneDir}`, ...runFlags], true);
      const row = { suite: 'smoke', scene: item.scene, exitCode: run.status ?? 1, ok: run.status === 0 };
      smokeResults.push(row);
      if (!row.ok) failed += 1;
    }
    const leftover = (await listYamlCases())
      .filter((item) => !sceneOf(item.entry?.path))
      .map((item) => item.id);
    if (leftover.length) {
      const sceneDir = path.join(reportDir, 'smoke-other');
      const run = runNode(
        RUNNER,
        [`--scene=${DEFAULT_RETRIEVE_SCENE}`, `--ids=${leftover.join(',')}`, `--report-dir=${sceneDir}`, ...runFlags],
        true,
      );
      const row = { suite: 'smoke', scene: `other→${DEFAULT_RETRIEVE_SCENE}`, ids: leftover, cases: leftover.length, exitCode: run.status ?? 1, ok: run.status === 0 };
      smokeResults.push(row);
      if (!row.ok) failed += 1;
    }
  }

  const summary = {
    ok: failed === 0,
    auth: 'skipped-mcp',
    mock: true,
    day,
    files: plan.files || [],
    modules: plan.modules || [],
    impact: { cases: plan.cases || 0, selected: plan.selected || [], scenes: plan.scenes || [], results: impactResults },
    smoke: { enabled: args.smoke, results: smokeResults },
    reportDir: path.relative(WEB, reportDir),
    exitCode: failed === 0 ? 0 : 1,
  };
  await writeFile(path.join(reportDir, 'summary.json'), `${JSON.stringify(summary, null, 2)}\n`, 'utf8');
  process.stdout.write(
    `${JSON.stringify(
      {
        ok: summary.ok,
        cases: summary.impact.cases,
        impact: impactResults,
        smoke: smokeResults,
        reportDir: summary.reportDir,
        exitCode: summary.exitCode,
      },
      null,
      2,
    )}\n`,
  );
  process.exitCode = summary.exitCode;
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
