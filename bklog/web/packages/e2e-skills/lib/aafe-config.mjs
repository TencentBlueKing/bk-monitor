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

import { existsSync, readFileSync } from 'node:fs';
import os from 'node:os';
import path from 'node:path';

export const DEFAULT_LOCAL_MOCK = Object.freeze({
  /** Absolute or ~/ path outside the repo. Prefer `.aafe.config.json` for machine-local values. */
  dataRoot: null,
  casesRel: path.join('architecture-chema', 'cases'),
  mockRel: path.join('architecture-chema', 'mock'),
  fixturesRel: path.join('architecture-chema', 'fixtures'),
  globalSmoke: Object.freeze({
    enabled: true,
    projectId: 'bk_log_web',
    remoteDirectory: 'bk_log_web/GLOBAL_SMOKE',
    localRel: 'GLOBAL_SMOKE',
    /** Under localRel / remoteDirectory: Mock response tree */
    responseRel: 'response',
    responseRemoteDirectory: 'bk_log_web/GLOBAL_SMOKE/response',
  }),
});

function readJsonIfExists(file) {
  if (!existsSync(file)) return null;
  try {
    return JSON.parse(readFileSync(file, 'utf8'));
  } catch {
    return null;
  }
}

function expandHome(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  if (raw === '~') return os.homedir();
  if (raw.startsWith('~/')) return path.join(os.homedir(), raw.slice(2));
  return raw;
}

function deepMerge(base, overlay) {
  if (!overlay || typeof overlay !== 'object' || Array.isArray(overlay)) return overlay ?? base;
  const out = { ...(base && typeof base === 'object' && !Array.isArray(base) ? base : {}) };
  for (const [key, value] of Object.entries(overlay)) {
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      out[key] = deepMerge(out[key], value);
    } else {
      out[key] = value;
    }
  }
  return out;
}

function resolveConfiguredPath(webRoot, value) {
  const raw = expandHome(value);
  if (!raw) return null;
  return path.isAbsolute(raw) ? path.resolve(raw) : path.resolve(webRoot, raw);
}

/**
 * Merge project `.aafe/config.json` with machine-local `.aafe.config.json` (gitignored).
 * Machine overlay wins for e2e.localMock paths.
 */
export function loadAafeProjectConfig(webRoot) {
  const project = readJsonIfExists(path.join(webRoot, '.aafe', 'config.json')) || {};
  const local = readJsonIfExists(path.join(webRoot, '.aafe.config.json')) || {};
  return deepMerge(project, local);
}

export function resolveLocalMockConfig(webRoot, env = process.env) {
  const projectFile = path.join(webRoot, '.aafe', 'config.json');
  const localFile = path.join(webRoot, '.aafe.config.json');
  const project = readJsonIfExists(projectFile) || {};
  const local = readJsonIfExists(localFile) || {};
  const merged = deepMerge(project, local);
  const localMock = deepMerge(DEFAULT_LOCAL_MOCK, merged?.e2e?.localMock || {});
  const globalSmoke = deepMerge(DEFAULT_LOCAL_MOCK.globalSmoke, localMock.globalSmoke || {});

  const envRaw = expandHome(env.BKLOG_E2E_DOCS_ROOT || env.AAFE_E2E_DOCS_ROOT || '');
  let dataRoot = null;
  let source = null;
  if (envRaw) {
    dataRoot = path.resolve(envRaw);
    source = 'env';
  } else if (local?.e2e?.localMock?.dataRoot) {
    dataRoot = resolveConfiguredPath(webRoot, local.e2e.localMock.dataRoot);
    source = '.aafe.config.json';
  } else if (project?.e2e?.localMock?.dataRoot) {
    dataRoot = resolveConfiguredPath(webRoot, project.e2e.localMock.dataRoot);
    source = '.aafe/config.json';
  }

  return {
    ...localMock,
    globalSmoke,
    dataRoot,
    casesRel: localMock.casesRel || DEFAULT_LOCAL_MOCK.casesRel,
    mockRel: localMock.mockRel || DEFAULT_LOCAL_MOCK.mockRel,
    fixturesRel: localMock.fixturesRel || DEFAULT_LOCAL_MOCK.fixturesRel,
    source,
  };
}

export function assertDataRootOutsideProject(webRoot, dataRoot) {
  if (!dataRoot) {
    throw new Error(
      'e2e.localMock.dataRoot is not configured. Set an absolute path outside the repo in .aafe.config.json (preferred) or BKLOG_E2E_DOCS_ROOT.',
    );
  }
  const web = `${path.resolve(webRoot)}${path.sep}`;
  const rootPath = path.resolve(dataRoot);
  if (rootPath === path.resolve(webRoot) || `${rootPath}${path.sep}`.startsWith(web)) {
    throw new Error(
      `e2e.localMock.dataRoot must stay outside the project (got ${dataRoot}). GLOBAL_SMOKE / cases / mock are sensitive and must not live under bklog/web.`,
    );
  }
  return rootPath;
}
