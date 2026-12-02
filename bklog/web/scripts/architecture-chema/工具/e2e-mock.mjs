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

import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import http from 'node:http';
import { mkdir, readdir, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { compileCaseToSpec } from '../../../node_modules/@aafe/agent-runtime/src/testing/e2e/compile.js';

import { loadMockConfig } from './mock-base-url.mjs';
import { loadE2eSettings, loadMockScene, resolveE2eMockBaseUrl } from './load-mock-scene.mjs';
import {
  DEFAULT_TASK,
  applySceneEntry,
  listYamlCases,
  parseCaseFilters,
  selectMockCases,
} from './select-mock-cases.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');

function usage() {
  return `Usage:
  npm run e2e:mock
  node scripts/architecture-chema/工具/e2e-mock.mjs [--scene=retrieve-16176] [--modules=APP,QUERY] [--priority=P0] [--ids=APP-001] [--all] [--detail] [--headed] [--dry-run]

  启动 local.settings.e2e.js 的本机 e2e，拦截 e2e-launch.json 指向的 Mock 数据，执行其中关联的 cases，跳过 get_login_cookie。--all 按场景入口跑全量。--dry-run 只解析用例和 Mock 来源。
`;
}

function parseArgs(argv) {
  const filters = parseCaseFilters(argv);
  const out = {
    scene: '',
    baseUrl: '',
    headed: false,
    webpack: true,
    all: false,
    dryRun: false,
    reportDir: '',
    help: false,
    ...filters,
  };
  for (const arg of argv) {
    if (arg === '--help' || arg === '-h') out.help = true;
    else if (arg === '--headed') out.headed = true;
    else if (arg === '--no-webpack') out.webpack = false;
    else if (arg === '--all') out.all = true;
    else if (arg === '--dry-run') out.dryRun = true;
    else if (arg.startsWith('--scene=')) out.scene = arg.slice('--scene='.length);
    else if (arg.startsWith('--base-url=')) out.baseUrl = arg.slice('--base-url='.length);
    else if (arg.startsWith('--report-dir=')) out.reportDir = arg.slice('--report-dir='.length);
  }
  return out;
}

function probe(url) {
  return new Promise((resolve) => {
    const req = http.get(url, { timeout: 3000 }, (res) => {
      res.resume();
      resolve(res.statusCode >= 200 && res.statusCode < 500);
    });
    req.on('error', () => resolve(false));
    req.on('timeout', () => {
      req.destroy();
      resolve(false);
    });
  });
}

async function waitForServer(url, timeoutMs = 180000) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    if (await probe(url)) return true;
    await new Promise((resolve) => setTimeout(resolve, 2000));
  }
  return false;
}

async function ensureWebpack(baseUrl) {
  if (await probe(baseUrl)) {
    return { info: { reused: true, started: false }, child: null };
  }
  const child = spawn('npm', ['run', 'dev:e2e'], {
    cwd: WEB,
    env: withE2eEnv({
      BKLOG_E2E_DEV: '1',
      AAFE_E2E_PORT: process.env.AAFE_E2E_PORT || '',
      AAFE_E2E_PROXY_TARGET: process.env.AAFE_E2E_PROXY_TARGET || 'https://bklog.bkop.woa.com',
    }),
    stdio: 'inherit',
    // A process group lets the runner stop npm, nodemon and webpack together.
    detached: process.platform !== 'win32',
  });
  const ready = await waitForServer(baseUrl);
  if (!ready) {
    await stopWebpack(child);
    throw new Error(`e2e webpack not ready: ${baseUrl}`);
  }
  return { info: { reused: false, started: true, pid: child.pid }, child };
}

async function stopWebpack(child) {
  if (!child || child.exitCode !== null) return;
  const signal = (name) => {
    try {
      if (process.platform !== 'win32' && child.pid) process.kill(-child.pid, name);
      else child.kill(name);
    } catch {
      // The process may have exited between the status check and signal.
    }
  };
  signal('SIGTERM');
  const exited = once(child, 'exit').then(() => true, () => true);
  const graceful = await Promise.race([
    exited,
    new Promise((resolve) => setTimeout(() => resolve(false), 5000)),
  ]);
  if (!graceful) {
    signal('SIGKILL');
    await Promise.race([exited, new Promise((resolve) => setTimeout(resolve, 1000))]);
  }
}

const SELECTOR_ALIASES = {
  '.bklog-date-picker': '.query-params-wrap',
};

function withE2eEnv(extra = {}) {
  const tz = !process.env.TZ || process.env.TZ === 'Etc/Unknown' ? 'Asia/Shanghai' : process.env.TZ;
  return { ...process.env, TZ: tz, ...extra };
}

function caseNeedsLocalSpec(testCase) {
  const steps = testCase.steps || [];
  const assertions = testCase.assertions || [];
  return steps.some((step) => step.action === 'hover' || step.action === 'screenshot' || step.action === 'assert')
    || assertions.some((assertion) => assertion.check === 'computed-style');
}

function renderLocalSteps(steps = []) {
  return steps.map((step) => {
    if (step.action === 'navigate') {
      return "  await page.goto(entryUrl(), { waitUntil: 'domcontentloaded' });";
    }
    if (step.action === 'wait' && (step.target === 'visible' || step.target === 'hidden')) {
      const timeout = String(step.value || '').includes('v3-bklog-root') ? 120000 : 20000;
      return `  await page.locator(${JSON.stringify(step.value || 'body')}).first().waitFor({ state: ${JSON.stringify(step.target)}, timeout: ${timeout} });`;
    }
    if (step.action === 'wait') {
      return "  await page.waitForLoadState('domcontentloaded');";
    }
    if (step.action === 'hover') {
      return `  await page.locator(${JSON.stringify(step.target)}).first().hover();`;
    }
    if (step.action === 'tap') {
      return `  await page.locator(${JSON.stringify(step.target)}).first().click();`;
    }
    if (step.action === 'assert') {
      return `  await expect.poll(async () => page.locator(${JSON.stringify(step.target)}).first().evaluate((el) => getComputedStyle(el).textDecorationLine)).toBe(${JSON.stringify(step.value)});`;
    }
    if (step.action === 'screenshot') {
      return `  await page.screenshot({ path: ${JSON.stringify(step.target)} });`;
    }
    return `  // skipped unsupported step ${step.action}`;
  }).join('\n');
}

function renderLocalAssertions(assertions = []) {
  return assertions.map((assertion) => {
    if (assertion.check === 'dom-exists') {
      return `  await expect(page.locator(${JSON.stringify(assertion.selector || 'body')}).first()).toBeVisible();`;
    }
    if (assertion.check === 'computed-style') {
      return `  await expect.poll(async () => page.locator(${JSON.stringify(assertion.selector)}).first().evaluate((el) => getComputedStyle(el).textDecorationLine)).toBe(${JSON.stringify(assertion.expect)});`;
    }
    if (assertion.check === 'console-no-errors') {
      return '  expect(consoleErrors, "console-no-errors").toEqual([]);';
    }
    if (assertion.check === 'network-no-http-errors') {
      return '  expect(httpErrors, "network-no-http-errors").toEqual([]);';
    }
    return `  // skipped unsupported assertion ${assertion.check}`;
  }).join('\n');
}

function compileLocalSpec(testCase, baseUrl) {
  const compiled = compileCaseToSpec({ ...testCase, steps: [], assertions: [] }, { baseUrl });
  const body = [renderLocalSteps(testCase.steps), renderLocalAssertions(testCase.assertions)].filter(Boolean).join('\n');
  return compiled.replace(
    /page\.on\('response', \(response\) => \{\n\s*if \(response\.status\(\) >= 400\) httpErrors\.push\(response\.status\(\) \+ ' ' \+ response\.url\(\)\);\n\s*\}\);/,
    (match) => `${match}\n${body}`,
  );
}

function withMockFixture(spec, fixtureImport) {
  let out = spec
    .replace(
      "import { expect, test } from '@playwright/test';",
      `import { expect, test } from ${JSON.stringify(fixtureImport)};`,
    )
    .replaceAll('await page.goto(entryUrl());', "await page.goto(entryUrl(), { waitUntil: 'domcontentloaded' });")
    .replaceAll('await page.waitForLoadState("load");', "await page.waitForLoadState('domcontentloaded');")
    .replaceAll("await page.waitForLoadState('load');", "await page.waitForLoadState('domcontentloaded');")
    .replaceAll('await page.waitForLoadState("networkidle");', "await page.waitForLoadState('domcontentloaded');")
    .replaceAll("await page.waitForLoadState('networkidle');", "await page.waitForLoadState('domcontentloaded');");
  for (const [from, to] of Object.entries(SELECTOR_ALIASES)) {
    out = out.replaceAll(JSON.stringify(from), JSON.stringify(to));
  }
  return out
    .replace(/await page\.locator\((["'])((?:\\.|[^\\])*?)\1\)\.waitFor/g, (_, quote, sel) => {
      const loc = `page.locator(${quote}${sel}${quote})`;
      if (String(sel).includes('nth=') || String(sel).includes('>>')) return `await ${loc}.waitFor`;
      return `await ${loc}.filter({ visible: true }).first().waitFor`;
    })
    .replace(/await page\.click\((["'])((?:\\.|[^\\])*?)\1\)/g, 'await page.locator($1$2$1).first().click()');
}

function renderPlaywrightConfig({ specsDir, reportDir, baseUrl, headed }) {
  const slow = Boolean(process.env.AAFE_E2E_MOCK_DIR);
  const config = {
    testDir: specsDir,
    testMatch: '*.spec.mjs',
    outputDir: path.join(reportDir, 'artifacts'),
    timeout: 180000,
    workers: 1,
    reporter: [
      ['list'],
      ['json', { outputFile: path.join(reportDir, 'playwright.json') }],
    ],
    use: {
      baseURL: baseUrl,
      headless: !headed,
      navigationTimeout: slow ? 180000 : 30000,
      actionTimeout: slow ? 45000 : 20000,
      screenshot: 'only-on-failure',
      trace: 'retain-on-failure',
      video: 'retain-on-failure',
    },
  };
  return `// Generated by e2e-mock.mjs. YAML cases + retrieve-16176 mock. No MCP token.
export default ${JSON.stringify(config, null, 2)};
`;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }

  const config = await loadMockConfig();
  const sceneName = args.scene || config.defaultScene || 'retrieve-16176';
  const sceneTask = config.scenes?.[sceneName]?.task || {};
  const task = { ...DEFAULT_TASK, ...(config.task || {}), ...sceneTask, scene: sceneTask.scene || sceneName };
  const origin = args.dryRun
    ? String(args.baseUrl || process.env.AAFE_E2E_DEV_URL || `http://127.0.0.1:${process.env.AAFE_E2E_PORT || '41001'}`).replace(/\/+$/, '')
    : resolveE2eMockBaseUrl({ cliBaseUrl: args.baseUrl, config });
  const pageBaseUrl = `${origin.replace(/\/+$/, '')}/#/`;
  const scene = await loadMockScene({ scene: sceneName, baseUrl: origin });
  const allCases = await listYamlCases();
  const selected = args.all
    ? selectMockCases(allCases, {
        task: {
          ...task,
          modules: args.modules.length ? args.modules : [],
          priority: args.priority.length ? args.priority : [],
          includeDetail: args.includeDetail ?? true,
        },
        modules: args.modules,
        priority: args.priority,
        ids: args.ids,
        includeDetail: args.includeDetail ?? true,
        entryIncludes: task.entryIncludes,
      }).filter((item) => {
        if (args.modules.length || args.priority.length || args.ids.length) return true;
        const entry = String(item.entry?.path || '');
        const includes = [].concat(task.entryIncludes || []);
        return !includes.length || includes.some((part) => entry.includes(part));
      })
    : selectMockCases(allCases, {
        task,
        modules: args.modules,
        priority: args.priority,
        ids: args.ids,
        includeDetail: args.includeDetail,
      });
  if (!selected.length) {
    throw new Error(`no cases selected from ${config.casesDir || 'GLOBAL_SMOKE cases'}`);
  }

  if (args.dryRun) {
    process.stdout.write(
      `${JSON.stringify(
        {
          ok: true,
          dryRun: true,
          auth: 'skipped-mcp',
          task: task.id,
          scene: scene.scene,
          entry: scene.entryUrl,
          casesDir: config.casesDir,
          caseDocsDir: config.caseDocsDir,
          mockSource: config.mockSource,
          mockSceneDir: scene.sceneDir,
          cases: selected.length,
          caseIds: selected.map((item) => item.id),
        },
        null,
        2,
      )}\n`,
    );
    return;
  }

  const e2e = loadE2eSettings();

  const reportDir = args.reportDir
    ? path.isAbsolute(args.reportDir)
      ? args.reportDir
      : path.resolve(WEB, args.reportDir)
    : path.join(ARCH, 'tests', 'e2e-mock');
  const specsDir = path.join(reportDir, 'specs');
  const configFile = path.join(reportDir, 'playwright.config.mjs');
  const fixtureRel = path.relative(specsDir, path.join(HERE, 'e2e-mock.fixture.mjs')).replaceAll('\\', '/');
  const fixtureImport = fixtureRel.startsWith('.') ? fixtureRel : `./${fixtureRel}`;

  await mkdir(specsDir, { recursive: true });
  const stale = (await readdir(specsDir)).filter((name) => name.endsWith('.spec.mjs'));
  await Promise.all(stale.map((name) => rm(path.join(specsDir, name), { force: true })));
  for (const item of selected) {
    item.entry = { path: applySceneEntry(item.entry?.path, scene) };
    const compiled = caseNeedsLocalSpec(item)
      ? compileLocalSpec(item, pageBaseUrl)
      : compileCaseToSpec(item, { baseUrl: pageBaseUrl });
    const spec = withMockFixture(compiled, fixtureImport);
    await writeFile(path.join(specsDir, `${item.id}.spec.mjs`), spec, 'utf8');
  }
  await writeFile(
    path.join(reportDir, 'selected.json'),
    `${JSON.stringify(
      {
        task: task.id,
        scene: scene.scene,
        entry: scene.entryUrl,
        selected: selected.map((item) => ({ id: item.id, title: item.title, entry: item.entry?.path })),
      },
      null,
      2,
    )}\n`,
    'utf8',
  );
  await writeFile(configFile, renderPlaywrightConfig({ specsDir, reportDir, baseUrl: origin, headed: args.headed }), 'utf8');

  let webpack = { reused: false, started: false, skipped: true };
  let webpackChild = null;
  if (args.webpack) {
    const runtime = await ensureWebpack(origin);
    webpack = runtime.info;
    webpackChild = runtime.child;
  }

  const playwrightBin = path.join(WEB, 'node_modules/.bin/playwright');
  let result;
  try {
    result = spawnSync(playwrightBin, ['test', '-c', configFile], {
      cwd: WEB,
      encoding: 'utf8',
      stdio: 'inherit',
      maxBuffer: 20 * 1024 * 1024,
      env: withE2eEnv({
        BKLOG_MOCK_SCENE: scene.scene,
        BKLOG_MOCK_BASE_URL: origin,
        AAFE_E2E_BASE_URL: pageBaseUrl,
      }),
    });
  } finally {
    await stopWebpack(webpackChild);
  }

  process.stdout.write(
    `${JSON.stringify(
      {
        ok: result.status === 0,
        auth: 'skipped-mcp',
        task: task.id,
        scene: scene.scene,
        entry: scene.entryUrl,
        casesDir: config.casesDir,
        caseDocsDir: config.caseDocsDir,
        mockSource: config.mockSource,
        cases: selected.length,
        caseIds: selected.map((item) => item.id),
        e2e: { host: e2e.host, port: e2e.port, baseUrl: origin, pageBaseUrl },
        webpack,
        interceptReady: true,
        reportDir: path.relative(WEB, reportDir),
        exitCode: result.status ?? 1,
      },
      null,
      2,
    )}\n`,
  );
  if (result.stdout) process.stdout.write(result.stdout.slice(-8000));
  if (result.stderr) process.stderr.write(result.stderr.slice(-4000));
  process.exitCode = result.status ?? 1;
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
