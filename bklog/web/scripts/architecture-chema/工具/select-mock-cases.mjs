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

import { readdir, readFile } from 'node:fs/promises';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { parseCaseYaml } from '../../../node_modules/@aafe/agent-runtime/src/testing/e2e/yaml.js';

import { casesDir } from '../e2e-source.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const CASES_DIR = casesDir();

export const DEFAULT_TASK = {
  id: 'retrieve-16176-e2e',
  modules: ['APP', 'QUERY', 'SCENE', 'RESULT', 'FIELDS'],
  priority: ['P0'],
  includeDetail: false,
  entryIncludes: '/retrieve',
  excludeIds: ['APP-002'],
};

function splitList(value) {
  return String(value || '')
    .split(/[,，\s]+/)
    .map((item) => item.trim())
    .filter(Boolean);
}

export function caseModule(id) {
  return String(id || '').split('-')[0] || '';
}

export function caseBaseModule(id) {
  return caseModule(id).replace(/D$/, '');
}

export function isDetailCase(id) {
  return /D$/.test(caseModule(id));
}

async function readYamlCases(casesDir) {
  const names = (await readdir(casesDir)).filter((name) => name.endsWith('.yaml') || name.endsWith('.yml'));
  const cases = [];
  for (const name of names) {
    const file = path.join(casesDir, name);
    const text = await readFile(file, 'utf8');
    const parsed = parseCaseYaml(text);
    if (!parsed.id) continue;
    const scene = text.match(/^scene:\s*['"]?([^'"\n#]+)['"]?\s*$/m);
    if (scene && !parsed.scene) parsed.scene = scene[1].trim();
    parsed.file = file;
    parsed.module = caseModule(parsed.id);
    cases.push(parsed);
  }
  return cases;
}

export async function listYamlCases(casesDir = CASES_DIR) {
  const byId = new Map();
  for (const item of await readYamlCases(casesDir)) byId.set(item.id, item);
  const localDir = path.resolve(HERE, '../cases');
  if (localDir !== path.resolve(casesDir)) {
    try {
      for (const item of await readYamlCases(localDir)) byId.set(item.id, item);
    } catch {
      // 仓库内 cases 目录不存在时只使用 GLOBAL_SMOKE。
    }
  }
  return [...byId.values()].sort((a, b) => a.id.localeCompare(b.id));
}

export function applySceneEntry(entryPath, scene) {
  const entry = scene?.manifest?.entry || {};
  const raw = String(entryPath || entry.path || '/retrieve');
  const [rawPath, rawQuery = ''] = raw.split('?');
  const sceneQuery = new URLSearchParams(entry.query || {});
  if (raw.includes('/retrieve')) {
    const pathName = entry.path || '/retrieve/16176';
    const merged = new URLSearchParams(rawQuery);
    for (const [key, value] of sceneQuery.entries()) {
      if (!merged.has(key)) merged.set(key, value);
    }
    const search = merged.toString();
    return search ? `${pathName}?${search}` : pathName;
  }
  if (raw.includes('/manage') || raw === '/template-manage' || raw.startsWith('/template-manage')) {
    const merged = new URLSearchParams(rawQuery);
    for (const [key, value] of sceneQuery.entries()) {
      if (!merged.get(key)) merged.set(key, value);
    }
    const search = merged.toString();
    return search ? `${rawPath}?${search}` : rawPath;
  }
  return raw;
}

export function selectMockCases(allCases, options = {}) {
  const task = { ...DEFAULT_TASK, ...options.task };
  const modules = new Set((options.modules?.length ? options.modules : task.modules).map((item) => item.toUpperCase()));
  const priorities = (options.priority?.length ? options.priority : task.priority).map((item) => item.toUpperCase());
  const includeDetail = options.includeDetail ?? task.includeDetail;
  const entryIncludes = []
    .concat(options.entryIncludes || task.entryIncludes || '/retrieve')
    .filter(Boolean);
  const ids = new Set((options.ids || []).map((item) => String(item).toUpperCase()));
  const excludeIds = new Set((options.excludeIds || task.excludeIds || []).map((item) => String(item).toUpperCase()));

  return allCases.filter((item) => {
    const id = String(item.id || '').toUpperCase();
    if (ids.size) return ids.has(id);
    if (excludeIds.has(id)) return false;
    if (item.scene && task.scene && item.scene !== task.scene) return false;
    const entry = String(item.entry?.path || item.entry || '');
    if (entryIncludes.length && !entryIncludes.some((item) => entry.includes(item))) return false;
    if (modules.size && !modules.has(caseBaseModule(item.id))) return false;
    if (!includeDetail && isDetailCase(item.id)) return false;
    if (priorities.length && !priorities.includes(String(item.priority || '').toUpperCase())) return false;
    return true;
  });
}

export function parseCaseFilters(argv) {
  const out = {
    modules: [],
    priority: [],
    ids: [],
    includeDetail: null,
  };
  for (const arg of argv) {
    if (arg.startsWith('--modules=')) out.modules = splitList(arg.slice('--modules='.length)).map((item) => item.toUpperCase());
    else if (arg.startsWith('--priority=')) out.priority = splitList(arg.slice('--priority='.length)).map((item) => item.toUpperCase());
    else if (arg.startsWith('--ids=')) out.ids = splitList(arg.slice('--ids='.length));
    else if (arg === '--detail') out.includeDetail = true;
    else if (arg === '--no-detail') out.includeDetail = false;
  }
  return out;
}
