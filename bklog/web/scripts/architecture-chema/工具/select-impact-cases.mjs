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
import { existsSync } from 'node:fs';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { loadMockConfig } from './mock-base-url.mjs';
import { caseBaseModule, isDetailCase, listYamlCases } from './select-mock-cases.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const REPO = path.resolve(WEB, '../..');

const PATH_RULES = [
  { test: /retrieve-v3\/search-bar\/scene|scene-filter/i, modules: ['SCENE'] },
  { test: /retrieve-v3\/search-bar|retrieve-v2\/search-bar|condition-comp/i, modules: ['QUERY'] },
  { test: /retrieve-v3\/search-result|retrieve-v2\/search-result|result-comp/i, modules: ['RESULT'] },
  { test: /field-filter|field-filter-comp/i, modules: ['FIELDS'] },
  { test: /retrieve-v3|retrieve-v2|retrieve-helper|store\/retrieve/i, modules: ['APP', 'QUERY', 'RESULT', 'FIELDS', 'SCENE'] },
  { test: /router\/index|src\/main\./i, modules: ['APP'] },
  { test: /log-collection\/collection|custom-report/i, modules: ['COLLECT'] },
  { test: /log-index-set|index-set|bk-data-collection/i, modules: ['INDEX'] },
  { test: /grok-manage|clean-list|clean-template|databus\/clean/i, modules: ['CLEAN'] },
  { test: /archive-repository|archive-list|archive-restore/i, modules: ['ARCHIVE'] },
  { test: /log-extract|extract-link|extract-task|tgpa/i, modules: ['EXTRACT', 'CLIENT'] },
  { test: /desensitize|mask/i, modules: ['MASK'] },
  { test: /report-manage/i, modules: ['REPORT'] },
  { test: /data-link|es-cluster|storage/i, modules: ['SOURCE'] },
  { test: /template-manage|clustering|log-clustering/i, modules: ['CLUSTER'] },
];

function usage() {
  return `Usage:
  node .docs/architecture-chema/工具/select-impact-cases.mjs [--diff] [--files=a,b] [--prs=<url,...>] [--impact-json=<file>] [--priority=P0] [--detail] [--out=<json>]
`;
}

function parseArgs(argv) {
  const out = {
    diff: true,
    files: [],
    prs: [],
    impactJson: '',
    priority: ['P0'],
    includeDetail: false,
    out: path.join(ARCH, 'tests', 'e2e-mock', 'impact-selected.json'),
    help: false,
  };
  for (const arg of argv) {
    if (arg === '--help' || arg === '-h') out.help = true;
    else if (arg === '--no-diff') out.diff = false;
    else if (arg === '--detail') out.includeDetail = true;
    else if (arg === '--no-detail') out.includeDetail = false;
    else if (arg.startsWith('--files=')) out.files = arg.slice('--files='.length).split(/[,，\s]+/).filter(Boolean);
    else if (arg.startsWith('--prs=')) out.prs = arg.slice('--prs='.length).split(/[,，\s]+/).filter(Boolean);
    else if (arg.startsWith('--impact-json=')) out.impactJson = arg.slice('--impact-json='.length);
    else if (arg.startsWith('--priority=')) out.priority = arg.slice('--priority='.length).split(/[,，\s]+/).filter(Boolean).map((item) => item.toUpperCase());
    else if (arg.startsWith('--out=')) out.out = arg.slice('--out='.length);
  }
  return out;
}

function normalizeRel(file) {
  const raw = String(file || '').replaceAll('\\', '/');
  const markers = ['bklog/web/', 'web/'];
  for (const marker of markers) {
    const index = raw.indexOf(marker);
    if (index >= 0) return raw.slice(index + marker.length);
  }
  return raw.replace(/^\.\//, '');
}

export function filesFromPrs(urls) {
  const files = new Set();
  for (const url of urls) {
    const diff = spawnSync('gh', ['pr', 'diff', url, '--name-only'], { cwd: REPO, encoding: 'utf8', timeout: 60000 });
    const view = spawnSync('gh', ['pr', 'view', url, '--json', 'files', '--jq', '.files[].path'], {
      cwd: REPO,
      encoding: 'utf8',
      timeout: 60000,
    });
    const text = `${diff.stdout || ''}\n${view.stdout || ''}`;
    for (const line of text.split('\n')) {
      if (line.trim()) files.add(line.trim());
    }
  }
  return [...files];
}

function gitFiles() {
  const cmds = [
    ['diff', '--name-only'],
    ['diff', '--cached', '--name-only'],
    ['diff', '--name-only', 'HEAD'],
  ];
  const files = new Set();
  for (const args of cmds) {
    const result = spawnSync('git', args, { cwd: REPO, encoding: 'utf8' });
    if (result.status !== 0) continue;
    for (const line of String(result.stdout || '').split('\n')) {
      if (line.trim()) files.add(line.trim());
    }
  }
  return [...files];
}

function modulesFromFile(file) {
  const rel = normalizeRel(file);
  const hit = [];
  for (const rule of PATH_RULES) {
    if (rule.test.test(rel)) hit.push(...rule.modules);
  }
  return [...new Set(hit)];
}

export function sceneOf(entryPath) {
  const entry = String(entryPath || '');
  if (entry.includes('/manage') || entry.startsWith('/template-manage')) return 'manage-log-collection';
  if (entry.includes('/retrieve')) return process.env.BKLOG_MOCK_SCENE || 'retrieve-default';
  return '';
}

function sourceHit(caseItem, files) {
  const sources = (caseItem.sources || []).map((item) => normalizeRel(item.path || item)).filter(Boolean);
  return files.filter((file) => {
    const rel = normalizeRel(file);
    return sources.some((src) => rel.endsWith(src) || rel.includes(src) || src.includes(rel));
  });
}

async function loadImpactFiles(impactJson) {
  if (!impactJson) return [];
  const file = path.isAbsolute(impactJson) ? impactJson : path.resolve(WEB, impactJson);
  if (!existsSync(file)) return [];
  const raw = JSON.parse(await readFile(file, 'utf8'));
  const bag = [
    ...(raw.files || []),
    ...(raw.changedFiles || []),
    ...(raw.impact_scope?.files || []),
    ...(raw.impact?.files || []),
  ];
  return bag.map((item) => (typeof item === 'string' ? item : item.path || item.file || '')).filter(Boolean);
}

function selectCases(allCases, { files, modules, priority, includeDetail, excludeIds }) {
  const fileSet = files.map(normalizeRel);
  const moduleSet = new Set(modules);
  const selected = [];
  for (const item of allCases) {
    if (excludeIds.has(String(item.id || '').toUpperCase())) continue;
    if (priority.length && !priority.includes(String(item.priority || '').toUpperCase())) continue;
    if (!includeDetail && isDetailCase(item.id)) continue;
    const entry = item.entry?.path || '';
    const module = caseBaseModule(item.id);
    const hits = sourceHit(item, fileSet);
    const moduleHit = moduleSet.has(module);
    const scene = sceneOf(entry);
    if (!hits.length && !moduleHit) continue;
    if (!scene) continue;
    selected.push({
      id: item.id,
      title: item.title,
      module,
      priority: item.priority,
      entry,
      scene,
      reason: hits.length ? `source:${hits.map(normalizeRel).join(',')}` : `module:${module}`,
    });
  }
  return selected.sort((a, b) => a.id.localeCompare(b.id));
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }

  const files = [
    ...(args.diff ? gitFiles() : []),
    ...args.files,
    ...filesFromPrs(args.prs),
    ...(await loadImpactFiles(args.impactJson)),
  ].filter((file) => /bklog\/web|src\/|\.vue$|\.tsx?$|\.jsx?$|\.scss$|\.css$/.test(file));
  const uniqFiles = [...new Set(files)];
  const modules = [...new Set(uniqFiles.flatMap(modulesFromFile))];
  const allCases = await listYamlCases();
  const mockConfig = await loadMockConfig();
  const excludeIds = new Set(
    Object.values(mockConfig.scenes || {})
      .flatMap((item) => item?.task?.excludeIds || [])
      .concat(mockConfig.task?.excludeIds || [])
      .map((item) => String(item).toUpperCase()),
  );
  const selected = selectCases(allCases, {
    files: uniqFiles,
    modules,
    priority: args.priority,
    includeDetail: args.includeDetail,
    excludeIds,
  });

  const scenes = {};
  for (const item of selected) {
    if (!scenes[item.scene]) scenes[item.scene] = { scene: item.scene, ids: [], modules: new Set() };
    scenes[item.scene].ids.push(item.id);
    scenes[item.scene].modules.add(item.module);
  }

  const payload = {
    ok: true,
    files: uniqFiles.map(normalizeRel),
    modules,
    cases: selected.length,
    selected,
    scenes: Object.values(scenes).map((item) => ({
      scene: item.scene,
      ids: item.ids,
      modules: [...item.modules],
      cases: item.ids.length,
    })),
  };

  const outFile = path.isAbsolute(args.out) ? args.out : path.resolve(WEB, args.out);
  await mkdir(path.dirname(outFile), { recursive: true });
  await writeFile(outFile, `${JSON.stringify(payload, null, 2)}\n`, 'utf8');
  process.stdout.write(`${JSON.stringify({ ...payload, out: path.relative(WEB, outFile) }, null, 2)}\n`);
}

function isDirectRun() {
  const argvPath = process.argv[1];
  if (!argvPath) return false;
  const self = fileURLToPath(import.meta.url);
  const resolved = path.resolve(argvPath);
  return resolved === self || path.basename(resolved) === path.basename(self);
}

if (isDirectRun()) {
  main().catch((error) => {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
    process.exitCode = 1;
  });
}
