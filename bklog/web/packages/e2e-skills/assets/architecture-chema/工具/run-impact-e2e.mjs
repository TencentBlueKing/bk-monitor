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

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const SELECT = path.join(HERE, 'select-impact-cases.mjs');
const RUNNER = path.join(HERE, 'e2e-mock.mjs');

function usage() {
  return `Usage:
  node .docs/architecture-chema/工具/run-impact-e2e.mjs [--priority=P0] [--detail] [--headed] [--no-webpack] [--base-url=<origin>]
`;
}

async function main() {
  const argv = process.argv.slice(2);
  if (argv.includes('--help') || argv.includes('-h')) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }

  const selectArgs = argv.filter((arg) => arg.startsWith('--priority=') || arg.startsWith('--files=') || arg.startsWith('--impact-json=') || arg === '--detail' || arg === '--no-detail' || arg === '--no-diff');
  const runArgs = argv.filter((arg) => arg === '--headed' || arg === '--no-webpack' || arg.startsWith('--base-url='));

  const selected = spawnSync(process.execPath, [SELECT, ...selectArgs], {
    cwd: WEB,
    encoding: 'utf8',
    maxBuffer: 20 * 1024 * 1024,
  });
  if (selected.stdout) process.stdout.write(selected.stdout);
  if (selected.status !== 0) {
    if (selected.stderr) process.stderr.write(selected.stderr);
    process.exitCode = selected.status ?? 1;
    return;
  }

  let plan;
  try {
    plan = JSON.parse(selected.stdout);
  } catch {
    throw new Error('select-impact-cases did not print JSON');
  }

  const reportDir = path.join(ARCH, 'tests', 'e2e-mock');
  await mkdir(reportDir, { recursive: true });

  if (!plan.scenes?.length) {
    const empty = {
      ok: true,
      skipped: true,
      reason: 'no-matching-cases',
      files: plan.files || [],
      modules: plan.modules || [],
      cases: 0,
      results: [],
    };
    await writeFile(path.join(reportDir, 'impact-result.json'), `${JSON.stringify(empty, null, 2)}\n`, 'utf8');
    process.stdout.write(`${JSON.stringify(empty, null, 2)}\n`);
    return;
  }

  const results = [];
  let failed = 0;
  for (const scene of plan.scenes) {
    const args = [RUNNER, `--scene=${scene.scene}`, `--ids=${scene.ids.join(',')}`, ...runArgs];
    const run = spawnSync(process.execPath, args, {
      cwd: WEB,
      encoding: 'utf8',
      stdio: 'inherit',
      maxBuffer: 20 * 1024 * 1024,
    });
    const item = {
      scene: scene.scene,
      ids: scene.ids,
      cases: scene.cases,
      exitCode: run.status ?? 1,
      ok: run.status === 0,
    };
    results.push(item);
    if (!item.ok) failed += 1;
  }

  const summary = {
    ok: failed === 0,
    skipped: false,
    files: plan.files || [],
    modules: plan.modules || [],
    cases: plan.cases,
    selected: plan.selected,
    scenes: plan.scenes,
    results,
    reportDir: path.relative(WEB, reportDir),
    exitCode: failed === 0 ? 0 : 1,
  };
  await writeFile(path.join(reportDir, 'impact-result.json'), `${JSON.stringify(summary, null, 2)}\n`, 'utf8');
  process.stdout.write(`${JSON.stringify({ ok: summary.ok, cases: summary.cases, results: summary.results, reportDir: summary.reportDir, exitCode: summary.exitCode }, null, 2)}\n`);
  process.exitCode = summary.exitCode;
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
