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
import { createHash, randomBytes } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { compileCaseToSpec } from '../../../node_modules/@aafe/agent-runtime/src/testing/e2e/compile.js';
import { parseCaseYaml } from '../../../node_modules/@aafe/agent-runtime/src/testing/e2e/yaml.js';

import { casesDir, globalSmokeRoot } from '../e2e-source.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const REPO = path.resolve(WEB, '../..');
const SMOKE_ROOT = globalSmokeRoot();
const CASES_DIR = casesDir();
const TESTS_DIR = path.join(SMOKE_ROOT, 'tests');
const FIXTURE = path.join(SMOKE_ROOT, 'fixtures', 'env.json');
const FEATURES = path.join(SMOKE_ROOT, '清单', '功能清单.json');
const BKREPO_PROJECT = 'bk_log_web';
const BKREPO_ROOT = 'GLOBAL_SMOKE/tests';

const MODULES = [
  'APP',
  'QUERY',
  'SCENE',
  'RESULT',
  'FIELDS',
  'RELATED',
  'GREP',
  'CLUSTER',
  'GRAPH',
  'FAVORITE',
  'EXPORT',
  'COLLECT',
  'INDEX',
  'CLEAN',
  'MASK',
  'ARCHIVE',
  'EXTRACT',
  'SOURCE',
  'CLIENT',
  'DASH',
  'AUTH',
  'REPORT',
  'INTEGRATION',
  'SHARED',
];

const DETAIL_PREFIX = {
  APP: 'APPD',
  QUERY: 'QUERYD',
  SCENE: 'SCENED',
  RESULT: 'RESULTD',
  FIELDS: 'FIELDSD',
  RELATED: 'RELATEDD',
  GREP: 'GREPD',
  CLUSTER: 'CLUSTERD',
  GRAPH: 'GRAPHD',
  FAVORITE: 'FAVORITED',
  EXPORT: 'EXPORTD',
  COLLECT: 'COLLECTD',
  INDEX: 'INDEXD',
  CLEAN: 'CLEAND',
  MASK: 'MASKD',
  ARCHIVE: 'ARCHIVED',
  EXTRACT: 'EXTRACTD',
  SOURCE: 'SOURCED',
  CLIENT: 'CLIENTD',
  DASH: 'DASHD',
  AUTH: 'AUTHD',
  REPORT: 'REPORTD',
  INTEGRATION: 'INTEGRATIOND',
  SHARED: 'SHAREDD',
};

function usage() {
  return `Usage:
  node .docs/architecture-chema/工具/smoke.mjs ALL [--task-id=<id>] [--run] [--base-url=<url>]
  node .docs/architecture-chema/工具/smoke.mjs --mode=ALL [--task-id=<id>] [--run] [--base-url=<url>]
  node .docs/architecture-chema/工具/smoke.mjs --mode=modules --modules=APP,QUERY [--task-id=<id>] [--run]
  node .docs/architecture-chema/工具/smoke.mjs --mode=impact --commits=<sha,...> [--pr=<url,...>] [--task-id=<id>] [--run]

  --dry-run     只选用例并写报告，不启动 Playwright
  --run         有 baseUrl 时直接执行 Playwright
  --ids=APP-001,APP-002  在所选集合内再按用例 ID 收敛
  --task-id     本次执行 ID，产物写在 tests/{YYYY-MM-DD}/runs/{taskId}/
  --out-dir     覆盖当天结果根目录，默认 tests/{YYYY-MM-DD}
`;
}

function splitList(value) {
  return String(value || '')
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function parseArgs(argv) {
  const out = {
    mode: '',
    modules: [],
    commits: [],
    prs: [],
    taskId: '',
    baseUrl: '',
    ids: [],
    outDir: '',
    run: false,
    dryRun: false,
    help: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const raw = argv[i];
    const next = argv[i + 1];
    const take = () => {
      i += 1;
      return next;
    };
    if (raw === '--help' || raw === '-h') out.help = true;
    else if (raw === '--run') out.run = true;
    else if (raw === '--dry-run') out.dryRun = true;
    else if (raw === 'ALL' || raw === 'all') out.mode = 'ALL';
    else if (raw === '--mode' || raw === '-m') {
      const value = String(take() || '').trim();
      out.mode = value.toUpperCase() === 'ALL' ? 'ALL' : value.toLowerCase();
    } else if (raw.startsWith('--mode=')) {
      const value = raw.slice(7).trim();
      out.mode = value.toUpperCase() === 'ALL' ? 'ALL' : value.toLowerCase();
    } else if (raw === '--modules') {
      out.modules = splitList(take()).map((item) => item.toUpperCase());
    } else if (raw.startsWith('--modules=')) {
      out.modules = splitList(raw.slice(10)).map((item) => item.toUpperCase());
    } else if (raw === '--commits') {
      out.commits = splitList(take());
    } else if (raw.startsWith('--commits=')) {
      out.commits = splitList(raw.slice(10));
    } else if (raw === '--pr' || raw === '--prs') {
      out.prs = splitList(take());
    } else if (raw.startsWith('--pr=') || raw.startsWith('--prs=')) {
      out.prs = splitList(raw.replace(/^--prs?=/, ''));
    } else if (raw === '--task-id' || raw === '--taskId') {
      out.taskId = String(take() || '').trim();
    } else if (raw.startsWith('--task-id=') || raw.startsWith('--taskId=')) {
      out.taskId = raw.replace(/^--task-?id=/i, '').trim();
    } else if (raw === '--base-url' || raw === '--baseUrl') {
      out.baseUrl = String(take() || '').trim();
    } else if (raw.startsWith('--base-url=') || raw.startsWith('--baseUrl=')) {
      out.baseUrl = raw.replace(/^--base-?url=/i, '').trim();
    } else if (raw === '--ids') {
      out.ids = splitList(take()).map((item) => item.toUpperCase());
    } else if (raw.startsWith('--ids=')) {
      out.ids = splitList(raw.slice(6)).map((item) => item.toUpperCase());
    } else if (raw === '--out-dir' || raw === '--outDir') {
      out.outDir = String(take() || '').trim();
    } else if (raw.startsWith('--out-dir=') || raw.startsWith('--outDir=')) {
      out.outDir = raw.replace(/^--out-?dir=/i, '').trim();
    }
  }
  if (out.mode === 'all') out.mode = 'ALL';
  return out;
}

function todayStamp(date = new Date()) {
  const y = date.getFullYear();
  const m = String(date.getMonth() + 1).padStart(2, '0');
  const d = String(date.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function shortId() {
  return randomBytes(3).toString('hex');
}

function moduleOfCaseId(id) {
  const ordered = Object.entries(DETAIL_PREFIX).sort((a, b) => b[1].length - a[1].length);
  for (const [mod, prefix] of ordered) {
    if (id.startsWith(`${prefix}-`)) return mod;
  }
  const head = String(id).split('-')[0];
  return MODULES.includes(head) ? head : '';
}

async function loadEnv() {
  if (!existsSync(FIXTURE)) return {};
  try {
    return JSON.parse(await readFile(FIXTURE, 'utf8'));
  } catch {
    return {};
  }
}

function applyEnvToEntry(entryPath, env) {
  let value = String(entryPath || '/retrieve');
  const indexId = String(env.indexId || '').trim();
  if (indexId && /^\/retrieve\/?(\?|$)/.test(value)) {
    const [pathname, query = ''] = value.split('?');
    value = `/retrieve/${indexId}${query ? `?${query}` : ''}`;
  }
  const extra = { ...(env.query || {}) };
  if (env.spaceUid) extra.spaceUid = env.spaceUid;
  if (env.bkBizId) extra.bkBizId = env.bkBizId;
  if (env.bizId && !extra.bkBizId && !extra.bizId) extra.bizId = env.bizId;
  const keys = Object.entries(extra).filter(([, val]) => val !== '' && val != null);
  if (!keys.length) return value;
  const url = new URL(value, 'https://smoke.local');
  for (const [key, val] of keys) url.searchParams.set(key, String(val));
  return `${url.pathname}${url.search}`;
}

async function listYamlCases() {
  const names = (await readdir(CASES_DIR)).filter((name) => name.endsWith('.yaml') || name.endsWith('.yml'));
  const cases = [];
  for (const name of names) {
    const file = path.join(CASES_DIR, name);
    const parsed = parseCaseYaml(await readFile(file, 'utf8'));
    if (!parsed.id) continue;
    parsed.file = file;
    parsed.module = moduleOfCaseId(parsed.id);
    cases.push(parsed);
  }
  return cases.sort((a, b) => a.id.localeCompare(b.id));
}

async function fileToModules() {
  const map = new Map();
  if (!existsSync(FEATURES)) return map;
  const data = JSON.parse(await readFile(FEATURES, 'utf8'));
  for (const feature of data.features || []) {
    const mod = feature.module;
    for (const ref of feature.source_refs || []) {
      const rel = String(ref.path || '').replaceAll('\\', '/');
      if (!rel) continue;
      if (!map.has(rel)) map.set(rel, new Set());
      map.get(rel).add(mod);
    }
  }
  return map;
}

function gitCwd() {
  return existsSync(path.join(REPO, '.git')) ? REPO : WEB;
}

function gitNames(args) {
  const result = spawnSync('git', args, { cwd: gitCwd(), encoding: 'utf8' });
  if (result.status !== 0) return [];
  return result.stdout
    .split(/\r?\n/)
    .map((line) => line.trim().replaceAll('\\', '/'))
    .filter(Boolean);
}

function isChangedPath(line) {
  if (!line || line.startsWith('commit ') || line.startsWith('diff ')) return false;
  if (/^[0-9a-f]{7,40}$/.test(line)) return false;
  return true;
}

function filesFromOneCommit(spec) {
  const raw = String(spec || '').trim();
  if (!raw) return [];
  const files = new Set();
  const add = (list) => {
    for (const file of list.filter(isChangedPath)) files.add(file);
  };
  if (raw.includes('...')) {
    add(gitNames(['diff', '--name-only', raw]));
    return [...files];
  }
  if (raw.includes('..')) {
    const [start, end] = raw.split('..');
    add(gitNames(['diff', '--name-only', start || 'HEAD', end || 'HEAD']));
    return [...files];
  }
  add(gitNames(['show', '-m', '--pretty=format:', '--name-only', '--diff-filter=ACDMRT', raw]));
  if (!files.size) add(gitNames(['diff', '--name-only', `${raw}^1`, raw]));
  if (!files.size) add(gitNames(['diff-tree', '--no-commit-id', '--name-only', '-r', '-m', raw]));
  const head = gitNames(['rev-parse', 'HEAD'])[0];
  const resolved = gitNames(['rev-parse', raw])[0];
  if (head && resolved && head === resolved) {
    add(gitNames(['diff', '--name-only']));
    add(gitNames(['diff', '--name-only', '--cached']));
  }
  return [...files];
}

function filesFromCommits(commits) {
  const files = new Set();
  for (const sha of commits) {
    for (const file of filesFromOneCommit(sha)) files.add(file);
  }
  return [...files];
}

function prIdFromUrl(url) {
  const text = String(url || '');
  const github = text.match(/\/pull\/(\d+)/);
  if (github) return github[1];
  const mr = text.match(/\/merge_requests\/(\d+)/);
  if (mr) return mr[1];
  if (/^\d+$/.test(text)) return text;
  return '';
}

function filesFromPrs(prs) {
  const files = new Set();
  for (const pr of prs) {
    const id = prIdFromUrl(pr);
    const gh = spawnSync('gh', ['pr', 'diff', id || pr, '--name-only'], { cwd: REPO, encoding: 'utf8' });
    if (gh.status === 0) {
      for (const line of gh.stdout.split(/\r?\n/).map((item) => item.trim()).filter(Boolean)) files.add(line);
      continue;
    }
    for (const file of gitNames(['diff', '--name-only', 'origin/master...HEAD'])) files.add(file);
    for (const file of gitNames(['diff', '--name-only', 'upstream/master...HEAD'])) files.add(file);
  }
  return [...files];
}

function normalizeWebPath(file) {
  const rel = String(file).replaceAll('\\', '/');
  const marker = 'bklog/web/';
  if (rel.startsWith(marker)) return rel.slice(marker.length);
  if (rel.startsWith('src/') || rel.startsWith('bklog/web/src/')) {
    return rel.replace(/^bklog\/web\//, '');
  }
  return rel;
}

function heuristicModules(rel) {
  const pathRel = String(rel);
  if (pathRel.includes('retrieve-v3/grep') || pathRel.includes('/grep/')) return ['GREP'];
  if (pathRel.includes('log-clustering') || pathRel.includes('log_clustering') || pathRel.includes('template-manage')) {
    return ['CLUSTER'];
  }
  if (pathRel.includes('graph-analysis')) return ['GRAPH'];
  if (pathRel.includes('field-filter') || pathRel.includes('fields-config')) return ['FIELDS'];
  if (pathRel.includes('scene-filter')) return ['SCENE'];
  if (pathRel.includes('favorite')) return ['FAVORITE'];
  if (pathRel.includes('log-collection') || pathRel.includes('log_databus')) return ['COLLECT', 'CLEAN', 'INDEX'];
  if (pathRel.includes('log-index-set') || pathRel.includes('index-set') || pathRel.includes('log_search')) {
    return ['APP', 'QUERY', 'RESULT', 'INDEX'];
  }
  if (pathRel.includes('clean-list') || pathRel.includes('grok')) return ['CLEAN'];
  if (pathRel.includes('desensitize') || pathRel.includes('masking')) return ['MASK'];
  if (pathRel.includes('archive')) return ['ARCHIVE'];
  if (pathRel.includes('extract')) return ['EXTRACT'];
  if (pathRel.includes('es-cluster') || pathRel.includes('data-link')) return ['SOURCE'];
  if (pathRel.includes('client-log') || pathRel.includes('tgpa')) return ['CLIENT'];
  if (pathRel.includes('dashboard') || pathRel.includes('grafana')) return ['DASH'];
  if (pathRel.includes('authorization') || pathRel.includes('external-auth')) return ['AUTH'];
  if (pathRel.includes('report-manage') || pathRel.includes('subscription')) return ['REPORT'];
  if (pathRel.includes('retrieve')) return ['APP', 'QUERY', 'RESULT', 'FIELDS'];
  if (pathRel.includes('src/main.') || pathRel.includes('src/app.') || pathRel.includes('webpack.config')) {
    return ['APP', 'SHARED'];
  }
  return [];
}

function modulesFromFiles(files, fileMap) {
  const modules = new Set();
  const reasons = [];
  for (const file of files) {
    const rel = normalizeWebPath(file);
    const hit = fileMap.get(rel);
    if (hit) {
      for (const mod of hit) modules.add(mod);
      reasons.push({ file: rel, modules: [...hit], via: 'feature-map' });
      continue;
    }
    let matched = false;
    for (const [src, mods] of fileMap.entries()) {
      if (rel.endsWith(src) || src.endsWith(rel) || (src && rel.includes(src))) {
        for (const mod of mods) modules.add(mod);
        reasons.push({ file: rel, modules: [...mods], via: 'feature-map-fuzzy' });
        matched = true;
        break;
      }
    }
    if (matched) continue;
    const guessed = heuristicModules(rel);
    if (guessed.length) {
      for (const mod of guessed) modules.add(mod);
      reasons.push({ file: rel, modules: guessed, via: 'heuristic' });
    }
  }
  return { modules: [...modules], reasons };
}

function selectByModules(cases, modules) {
  const allow = new Set(modules);
  return cases.filter((item) => allow.has(item.module));
}

async function writeOutput(rootDir, payload) {
  const files = {};
  for (const [name, content] of Object.entries(payload)) {
    const target = path.join(rootDir, name);
    await mkdir(path.dirname(target), { recursive: true });
    const body =
      typeof content === 'string'
        ? content.endsWith('\n')
          ? content
          : `${content}\n`
        : `${JSON.stringify(content, null, 2)}\n`;
    await writeFile(target, body, 'utf8');
    files[name] = target;
  }
  return files;
}

function countCaseStatus(cases) {
  const counts = { passed: 0, failed: 0, selected: 0, other: 0 };
  for (const item of cases) {
    if (item.status === 'passed') counts.passed += 1;
    else if (item.status === 'failed') counts.failed += 1;
    else if (item.status === 'selected') counts.selected += 1;
    else counts.other += 1;
  }
  return counts;
}

function groupCasesByModule(cases) {
  const map = new Map();
  for (const item of cases) {
    const key = item.module || 'UNKNOWN';
    if (!map.has(key)) map.set(key, { module: key, total: 0, passed: 0, failed: 0, selected: 0 });
    const row = map.get(key);
    row.total += 1;
    if (item.status === 'passed') row.passed += 1;
    else if (item.status === 'failed') row.failed += 1;
    else if (item.status === 'selected') row.selected += 1;
  }
  return [...map.values()];
}

function renderCaseMarkdown(cases) {
  if (!cases.length) return '（无选中用例）';
  if (cases.length > 40) {
    const rows = groupCasesByModule(cases)
      .map((row) => `| ${row.module} | ${row.total} | ${row.passed} | ${row.failed} | ${row.selected} |`)
      .join('\n');
    return `用例超过 40 条，按模块汇总：

| 模块 | 选中 | 通过 | 失败 | 未跑 |
| --- | --- | --- | --- | --- |
${rows}`;
  }
  const rows = cases
    .map((item) => `| ${item.id} | ${item.module} | ${item.title} | ${item.status} |`)
    .join('\n');
  return `| ID | 模块 | 标题 | 结果 |
| --- | --- | --- | --- |
${rows}`;
}

function renderSummaryMarkdown(day, latest, report) {
  const cases = report.cases || [];
  const counts = countCaseStatus(cases);
  const runRows = (day.runs || [])
    .slice()
    .reverse()
    .map(
      (run) =>
        `| ${run.runId} | ${run.mode} | ${run.status} | ${run.selected} | ${run.passed ?? '-'} | ${run.failed ?? '-'} | ${run.finishedAt} |`,
    )
    .join('\n');
  const modules = latest.modules?.length ? `（${latest.modules.join(', ')}）` : '';
  return `# 冒烟测试总结 · ${day.date}

## 本次执行

- 任务：\`${latest.runId}\`
- 模式：${latest.mode}${modules}
- 状态：**${latest.status}**
- Playwright：${latest.e2eExecuted ? `直接执行，exit ${latest.exitCode}` : '未执行（仅选用例）'}
- 入口：${latest.baseUrl || '（空）'}
- 时间：${latest.startedAt} → ${latest.finishedAt}
- 用例：选中 ${latest.selected} / 总量 ${latest.total}；passed ${counts.passed} / failed ${counts.failed} / 未跑 ${counts.selected}
- 本地目录：\`${latest.localDir}\`

### 用例结果

${renderCaseMarkdown(cases)}

## 当日汇总

共 ${day.runs.length} 次执行。

| 任务 | 模式 | 状态 | 选中 | 通过 | 失败 | 结束时间 |
| --- | --- | --- | --- | --- | --- | --- |
${runRows || '| （无） | | | | | | |'}
`;
}

async function loadDaySummary(dayDir, date) {
  const file = path.join(dayDir, 'summary.json');
  if (!existsSync(file)) {
    return { date, latestRunId: null, runs: [] };
  }
  try {
    const parsed = JSON.parse(await readFile(file, 'utf8'));
    return {
      date: parsed.date || date,
      latestRunId: parsed.latestRunId || null,
      runs: Array.isArray(parsed.runs) ? parsed.runs : [],
    };
  } catch {
    return { date, latestRunId: null, runs: [] };
  }
}

function upsertDayRun(day, run) {
  const next = { date: day.date, latestRunId: run.runId, runs: [...day.runs] };
  const index = next.runs.findIndex((item) => item.runId === run.runId);
  if (index >= 0) next.runs[index] = run;
  else next.runs.push(run);
  return next;
}

function resolveDayDir(outDir, date) {
  const fallback = path.join(TESTS_DIR, date);
  const raw = String(outDir || '').trim();
  if (!raw) return fallback;
  return path.isAbsolute(raw) ? raw : path.resolve(WEB, raw);
}

function withHashRouter(baseUrl) {
  const raw = String(baseUrl || '').trim();
  if (!raw) return '';
  try {
    const url = new URL(raw);
    if (url.hash) return raw;
    const pathName = url.pathname.replace(/\/+$/, '');
    return `${url.origin}${pathName}/#/`;
  } catch {
    return raw.includes('#') ? raw : `${raw.replace(/\/+$/, '')}/#/`;
  }
}

function resolveBaseUrl(cliUrl, env) {
  return withHashRouter(
    cliUrl ||
      process.env.AAFE_E2E_BASE_URL ||
      String(env.baseUrl || '').trim() ||
      '',
  );
}

function caseStatusFromPlaywright(playwrightJson, cases, fallback) {
  const byFile = new Map();
  const walk = (suites = []) => {
    for (const suite of suites) {
      for (const spec of suite.specs || []) {
        const failed = (spec.tests || []).some((test) =>
          (test.results || []).some((result) => result.status === 'failed' || result.status === 'timedOut'),
        );
        const passed = spec.ok && !failed;
        byFile.set(suite.file, passed ? 'passed' : failed ? 'failed' : fallback);
      }
      if (suite.suites?.length) walk(suite.suites);
    }
  };
  walk(playwrightJson?.suites || []);
  return cases.map((item) => {
    const file = `${item.id}.spec.js`;
    return byFile.get(file) || fallback;
  });
}

function playwrightBaseURL(baseUrl) {
  const raw = String(baseUrl || '').trim();
  if (!raw) return undefined;
  try {
    const url = new URL(raw);
    const pathName = url.pathname.replace(/\/+$/, '');
    return `${url.origin}${pathName}` || url.origin;
  } catch {
    return raw.replace(/#.*$/, '').replace(/\/+$/, '') || undefined;
  }
}

function renderSmokePlaywrightConfig({ specsDir, runDir, artifactsDir, baseUrl, storageState }) {
  const config = {
    testDir: specsDir,
    testMatch: '*.spec.js',
    outputDir: artifactsDir,
    reporter: [
      ['list'],
      ['json', { outputFile: path.join(runDir, 'playwright.json') }],
    ],
    use: {
      baseURL: playwrightBaseURL(baseUrl),
      storageState: storageState || undefined,
      screenshot: 'only-on-failure',
      trace: 'retain-on-failure',
      video: 'retain-on-failure',
    },
  };
  return `// Generated by smoke.mjs. Playwright output stays under this run directory.
export default ${JSON.stringify(config, null, 2)};
`;
}

async function runPlaywright(runDir, cases, baseUrl) {
  const specsDir = path.join(runDir, 'specs');
  const artifactsDir = path.join(runDir, 'artifacts');
  await mkdir(specsDir, { recursive: true });
  await mkdir(artifactsDir, { recursive: true });
  for (const item of cases) {
    const spec = compileCaseToSpec(item, { baseUrl });
    await writeFile(path.join(specsDir, `${item.id}.spec.js`), spec, 'utf8');
  }
  const storageState = existsSync(path.join(WEB, '.aafe/e2e/auth/mcp-local.json'))
    ? path.join(WEB, '.aafe/e2e/auth/mcp-local.json')
    : existsSync(path.join(WEB, '.aafe/e2e/auth/storageState.json'))
      ? path.join(WEB, '.aafe/e2e/auth/storageState.json')
      : null;
  const configFile = path.join(runDir, 'playwright.config.mjs');
  await writeFile(
    configFile,
    renderSmokePlaywrightConfig({ specsDir, runDir, artifactsDir, baseUrl, storageState }),
    'utf8',
  );
  const playwrightBin = path.join(WEB, 'node_modules/.bin/playwright');
  const playwrightArgs = ['test', '-c', configFile, '--output', artifactsDir];
  process.stdout.write(`[smoke] playwright ${playwrightArgs.join(' ')}\n`);
  const result = spawnSync(playwrightBin, playwrightArgs, {
    cwd: WEB,
    encoding: 'utf8',
    maxBuffer: 20 * 1024 * 1024,
    env: { ...process.env, AAFE_E2E_BASE_URL: baseUrl },
  });
  let playwrightJson = null;
  try {
    playwrightJson = JSON.parse(await readFile(path.join(runDir, 'playwright.json'), 'utf8'));
  } catch {
    playwrightJson = null;
  }
  const fallback = result.status === 0 ? 'passed' : 'failed';
  const caseStatus = {};
  const statuses = caseStatusFromPlaywright(playwrightJson, cases, fallback);
  cases.forEach((item, index) => {
    caseStatus[item.id] = statuses[index];
  });
  return {
    status: result.status === 0 ? 'passed' : 'failed',
    exitCode: result.status ?? 1,
    caseStatus,
    command: `${playwrightBin} ${playwrightArgs.join(' ')}`,
    stdout: result.stdout?.slice(-8000) || '',
    stderr: result.stderr?.slice(-8000) || '',
  };
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help || !args.mode) {
    process.stdout.write(`${usage()}\n`);
    process.exit(args.help ? 0 : 2);
  }
  if (!['ALL', 'modules', 'impact'].includes(args.mode)) {
    throw new Error(`unknown mode: ${args.mode}`);
  }
  if (args.mode === 'modules' && args.modules.length === 0) {
    throw new Error('--modules is required');
  }
  if (args.mode === 'impact' && args.commits.length === 0 && args.prs.length === 0) {
    throw new Error('--commits or --pr is required');
  }
  const unknown = args.modules.filter((item) => !MODULES.includes(item));
  if (unknown.length) throw new Error(`unknown modules: ${unknown.join(',')}`);

  const env = await loadEnv();
  const allCases = await listYamlCases();
  let selected = allCases;
  let impact = { files: [], modules: [], reasons: [] };

  if (args.mode === 'modules') {
    selected = selectByModules(allCases, args.modules);
  } else if (args.mode === 'impact') {
    const files = [...filesFromCommits(args.commits), ...filesFromPrs(args.prs)];
    const fileMap = await fileToModules();
    const mapped = modulesFromFiles(files, fileMap);
    impact = { files, modules: mapped.modules, reasons: mapped.reasons };
    if (!mapped.modules.length) {
      selected = [];
    } else {
      selected = selectByModules(allCases, mapped.modules);
    }
  }
  if (args.ids.length) {
    const allow = new Set(args.ids);
    selected = selected.filter((item) => allow.has(String(item.id).toUpperCase()));
  }

  const taskId = args.taskId || `smoke${shortId()}`;
  const date = todayStamp();
  const dayDir = resolveDayDir(args.outDir, date);
  const runDir = path.join(dayDir, 'runs', taskId);
  const startedAt = new Date().toISOString();
  const baseUrl = resolveBaseUrl(args.baseUrl, env);
  const shouldRun = args.run && !args.dryRun && Boolean(baseUrl);
  const modules = args.mode === 'ALL' ? MODULES : args.mode === 'modules' ? args.modules : impact.modules;

  for (const item of selected) {
    item.entry = { path: applyEnvToEntry(item.entry?.path, env) };
  }

  await mkdir(dayDir, { recursive: true });
  await mkdir(path.join(runDir, 'specs'), { recursive: true });

  let execution = {
    e2eExecuted: false,
    status: args.dryRun ? 'dry-run' : shouldRun ? 'running' : 'selected',
    reason: shouldRun ? '' : baseUrl ? 'not-requested' : 'baseUrl-empty',
  };
  if (shouldRun) {
    execution = { e2eExecuted: true, ...(await runPlaywright(runDir, selected, baseUrl)) };
  } else {
    const specsDir = path.join(runDir, 'specs');
    await mkdir(specsDir, { recursive: true });
    for (const item of selected) {
      await writeFile(
        path.join(specsDir, `${item.id}.spec.js`),
        compileCaseToSpec(item, { baseUrl: baseUrl || null }),
        'utf8',
      );
    }
  }

  const finishedAt = new Date().toISOString();
  const reportCases = selected.map((item) => ({
    id: item.id,
    module: item.module,
    title: item.title,
    entry: item.entry?.path,
    source: path.relative(WEB, item.file),
    status: execution.e2eExecuted ? execution.caseStatus?.[item.id] || execution.status : 'selected',
  }));
  const counts = countCaseStatus(reportCases);
  const dayRel = path.relative(WEB, dayDir);
  const runRel = path.relative(WEB, runDir);
  const latest = {
    runId: taskId,
    date,
    mode: args.mode,
    modules,
    selected: selected.length,
    total: allCases.length,
    passed: counts.passed,
    failed: counts.failed,
    startedAt,
    finishedAt,
    baseUrl: baseUrl || null,
    e2eExecuted: execution.e2eExecuted,
    status: execution.status,
    exitCode: execution.exitCode ?? (selected.length ? 0 : 1),
    localDir: runRel,
    playwrightCommand: execution.command || null,
  };
  const report = {
    reportId: `${date}/${taskId}`,
    taskId,
    date,
    mode: args.mode,
    status: execution.status,
    e2eExecuted: execution.e2eExecuted,
    exitCode: latest.exitCode,
    startedAt,
    finishedAt,
    totals: {
      selected: selected.length,
      total: allCases.length,
      passed: counts.passed,
      failed: counts.failed,
    },
    cases: reportCases,
    execution: {
      reason: execution.reason || null,
      command: execution.command || null,
      stdoutTail: execution.stdout || null,
      stderrTail: execution.stderr || null,
    },
  };
  const analysis = {
    mode: args.mode,
    impact,
    moduleCoverage: modules,
    testMapping: `${args.mode} → ${selected.length} YAML from ${CASES_DIR}`,
    envFixture: FIXTURE,
    playwright: {
      config: path.join(runRel, 'playwright.config.mjs'),
      json: path.join(runRel, 'playwright.json'),
      artifacts: path.join(runRel, 'artifacts'),
    },
  };
  const daySummary = upsertDayRun(await loadDaySummary(dayDir, date), latest);
  const summaryMarkdown = renderSummaryMarkdown(daySummary, latest, report);
  const syncFiles = [
    'summary.md',
    'summary.json',
    'sync-manifest.json',
    ...daySummary.runs.flatMap((run) => [`runs/${run.runId}/report.json`, `runs/${run.runId}/analysis.json`]),
  ];
  const syncManifest = {
    projectId: BKREPO_PROJECT,
    memoryDirectory: 'GLOBAL_SMOKE',
    remoteDir: `${BKREPO_ROOT}/${date}`,
    localDir: dayRel,
    files: syncFiles,
    skip: ['runs/*/specs', 'runs/*/artifacts', 'runs/*/playwright.json', 'runs/*/playwright.config.mjs'],
  };

  await writeOutput(runDir, {
    'report.json': report,
    'analysis.json': analysis,
  });
  await writeOutput(dayDir, {
    'summary.md': summaryMarkdown,
    'summary.json': daySummary,
    'sync-manifest.json': syncManifest,
  });

  const fingerprint = createHash('sha1').update(selected.map((item) => item.id).join(',')).digest('hex').slice(0, 12);
  process.stdout.write(
    `${JSON.stringify(
      {
        ok: true,
        date,
        taskId,
        dayDir: dayRel,
        runDir: runRel,
        summary: path.join(dayRel, 'summary.md'),
        mode: args.mode,
        selected: selected.length,
        modules,
        status: latest.status,
        e2eExecuted: latest.e2eExecuted,
        fingerprint,
        bkrepo: {
          projectId: BKREPO_PROJECT,
          directory: `${BKREPO_ROOT}/${date}`,
        },
        syncManifest: path.join(dayRel, 'sync-manifest.json'),
      },
      null,
      2,
    )}\n`,
  );
}

main().catch((error) => {
  process.stderr.write(`${error.stack || error.message}\n`);
  process.exit(1);
});
