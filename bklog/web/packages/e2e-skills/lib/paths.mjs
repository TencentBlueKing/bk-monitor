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

import { existsSync, readdirSync, readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

import {
  assertDataRootOutsideProject,
  resolveLocalMockConfig,
} from './aafe-config.mjs';

export const ARCH_DIR_NAME = 'architecture-chema';

const PKG_MARKERS = ['dev:e2e', 'e2e:mock'];

export function packageRootFromMeta(metaUrl = import.meta.url) {
  return path.resolve(path.dirname(fileURLToPath(metaUrl)), '..');
}

/**
 * Walk upward until package.json looks like bklog/web (has e2e:mock or dev:e2e).
 */
export function findWebRoot(startDir = packageRootFromMeta()) {
  let dir = path.resolve(startDir);
  for (let i = 0; i < 10; i += 1) {
    const pkgPath = path.join(dir, 'package.json');
    if (existsSync(pkgPath)) {
      try {
        const pkg = JSON.parse(readFileSync(pkgPath, 'utf8'));
        const scripts = pkg?.scripts || {};
        if (PKG_MARKERS.some((key) => typeof scripts[key] === 'string' && scripts[key].trim())) {
          return dir;
        }
      } catch {
        // keep walking
      }
    }
    const parent = path.dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  throw new Error(`bklog/web root not found from ${startDir} (need package.json with e2e:mock or dev:e2e)`);
}

export function loadLocalMockPaths(webRoot, env = process.env) {
  const config = resolveLocalMockConfig(webRoot, env);
  const dataRoot = config.dataRoot ? assertDataRootOutsideProject(webRoot, config.dataRoot) : null;
  const globalSmokeDir = env.BKLOG_GLOBAL_SMOKE_DIR
    ? path.resolve(env.BKLOG_GLOBAL_SMOKE_DIR)
    : dataRoot
      ? path.join(dataRoot, config.globalSmoke.localRel)
      : null;
  const casesDir = env.BKLOG_E2E_CASES_DIR
    ? path.resolve(env.BKLOG_E2E_CASES_DIR)
    : dataRoot
      ? path.join(dataRoot, config.casesRel)
      : null;
  const mockDir = env.BKLOG_E2E_MOCK_SOURCE
    ? path.resolve(env.BKLOG_E2E_MOCK_SOURCE)
    : dataRoot
      ? path.join(dataRoot, config.mockRel)
      : null;
  const caseDocsDir = env.BKLOG_E2E_CASE_DOCS_DIR
    ? path.resolve(env.BKLOG_E2E_CASE_DOCS_DIR)
    : globalSmokeDir
      ? path.join(globalSmokeDir, '测试用例')
      : null;
  const responseRel = config.globalSmoke?.responseRel || 'response';
  const globalSmokeResponseDir = env.BKLOG_E2E_RESPONSE_DIR
    ? path.resolve(env.BKLOG_E2E_RESPONSE_DIR)
    : globalSmokeDir
      ? path.join(globalSmokeDir, responseRel)
      : null;
  return {
    config,
    dataRoot,
    casesDir,
    mockDir,
    fixturesDir: dataRoot ? path.join(dataRoot, config.fixturesRel) : null,
    globalSmokeDir,
    globalSmokeResponseDir,
    caseDocsDir,
  };
}

/** @deprecated use loadLocalMockPaths; kept for callers expecting a single docs root */
export function resolveDocsRoot(webRoot, env = process.env) {
  const { dataRoot } = loadLocalMockPaths(webRoot, env);
  if (!dataRoot) {
    throw new Error(
      'Private e2e dataRoot missing. Configure e2e.localMock.dataRoot in .aafe.config.json (outside repo) or set BKLOG_E2E_DOCS_ROOT.',
    );
  }
  return dataRoot;
}

export function resolveArchRoot(webRoot, env = process.env) {
  const { dataRoot, config } = loadLocalMockPaths(webRoot, env);
  if (!dataRoot) return null;
  // architecture-chema parent of casesRel when casesRel is architecture-chema/cases
  return path.dirname(path.join(dataRoot, config.casesRel));
}

export function resolveCasesDir(webRoot, env = process.env) {
  return loadLocalMockPaths(webRoot, env).casesDir;
}

export function resolveMockDir(webRoot, env = process.env) {
  return loadLocalMockPaths(webRoot, env).mockDir;
}

export function docsLayoutStatus(webRoot, env = process.env) {
  let paths;
  let configError = null;
  try {
    paths = loadLocalMockPaths(webRoot, env);
  } catch (error) {
    configError = error instanceof Error ? error.message : String(error);
    paths = {
      config: resolveLocalMockConfig(webRoot, env),
      dataRoot: null,
      casesDir: null,
      mockDir: null,
      globalSmokeDir: null,
      globalSmokeResponseDir: null,
    };
  }
  const { config, dataRoot, casesDir, mockDir, globalSmokeDir, globalSmokeResponseDir } = paths;
  let caseCount = 0;
  if (casesDir && existsSync(casesDir)) {
    try {
      caseCount = readdirSync(casesDir).filter(
        (name) => name.endsWith('.yaml') || name.endsWith('.yml'),
      ).length;
    } catch {
      caseCount = 0;
    }
  }
  let smokeFileCount = 0;
  if (globalSmokeDir && existsSync(globalSmokeDir)) {
    try {
      smokeFileCount = countFilesRecursive(globalSmokeDir);
    } catch {
      smokeFileCount = 0;
    }
  }
  return {
    docsRoot: dataRoot,
    dataRoot,
    archRoot: casesDir ? path.dirname(casesDir) : null,
    casesDir,
    mockDir,
    globalSmokeDir,
    globalSmokeResponseDir,
    source: config.source,
    configError,
    hasDocsRoot: Boolean(dataRoot) && existsSync(dataRoot || ''),
    hasArch: Boolean(casesDir) && existsSync(path.dirname(casesDir || '')),
    hasCases: caseCount > 0,
    caseCount,
    hasMockDir: Boolean(mockDir) && existsSync(mockDir || ''),
    hasGlobalSmoke: smokeFileCount > 0,
    smokeFileCount,
    hasGlobalSmokeResponse:
      Boolean(globalSmokeResponseDir) && existsSync(globalSmokeResponseDir || ''),
    ready: Boolean(dataRoot) && caseCount > 0 && !configError,
  };
}

function countFilesRecursive(dir, limit = 5000) {
  let count = 0;
  const stack = [dir];
  while (stack.length && count < limit) {
    const current = stack.pop();
    for (const name of readdirSync(current, { withFileTypes: true })) {
      const full = path.join(current, name.name);
      if (name.isDirectory()) stack.push(full);
      else count += 1;
    }
  }
  return count;
}

/**
 * Resolve @aafe/agent-runtime e2e module URL from the product install.
 */
export function resolveAafeE2eModule(webRoot, fileName) {
  const candidates = [
    path.join(webRoot, 'node_modules/@aafe/agent-runtime/src/testing/e2e', fileName),
    path.join(webRoot, 'packages/web-v2/node_modules/@aafe/agent-runtime/src/testing/e2e', fileName),
  ];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return pathToFileURL(candidate).href;
  }
  throw new Error(
    `@aafe/agent-runtime e2e/${fileName} not found under ${webRoot} (install in bklog/web or packages/web-v2)`,
  );
}

export async function importAafeE2e(webRoot, fileName) {
  return import(resolveAafeE2eModule(webRoot, fileName));
}

export function resolvePlaywrightBin(webRoot) {
  const candidates = [
    path.join(webRoot, 'node_modules/.bin/playwright'),
    path.join(webRoot, 'packages/web-v2/node_modules/.bin/playwright'),
    path.join(webRoot, 'packages/e2e-skills/node_modules/.bin/playwright'),
  ];
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate;
  }
  return path.join(webRoot, 'node_modules/.bin/playwright');
}
