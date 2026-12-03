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

/**
 * #13549-compatible path API, backed by e2e-skills + .aafe.config.json (external dataRoot).
 * Hardcoded /data/workspace paths are no longer used.
 */

import { existsSync, readdirSync } from 'node:fs';
import path from 'node:path';

import { launchFile as readLaunch } from './e2e-launch.mjs';
import {
  findWebRoot,
  loadLocalMockPaths,
} from './paths.mjs';

function mockDirHasScenes(dir) {
  if (!dir || !existsSync(dir)) return false;
  const scenes = path.join(dir, 'scenes');
  if (existsSync(scenes)) {
    try {
      return readdirSync(scenes, { withFileTypes: true }).some((entry) => entry.isDirectory());
    } catch {
      return false;
    }
  }
  return existsSync(path.join(dir, 'config.json')) || existsSync(path.join(dir, process.env.BKLOG_MOCK_SCENE || 'retrieve-default', 'manifest.json'));
}

export function launchFile(webRoot = findWebRoot(), env = process.env) {
  return readLaunch(webRoot, env);
}

export function globalSmokeRoot(webRoot = findWebRoot(), env = process.env) {
  if (env.BKLOG_GLOBAL_SMOKE_DIR) return path.resolve(env.BKLOG_GLOBAL_SMOKE_DIR);
  const { globalSmokeDir, dataRoot, config } = loadLocalMockPaths(webRoot, env);
  if (globalSmokeDir) return globalSmokeDir;
  if (dataRoot) return path.join(dataRoot, config.globalSmoke.localRel);
  throw new Error(
    'GLOBAL_SMOKE root unset. Configure e2e.localMock.dataRoot in .aafe.config.json or set BKLOG_GLOBAL_SMOKE_DIR.',
  );
}

export function casesDir(webRoot = findWebRoot(), env = process.env) {
  if (env.BKLOG_E2E_CASES_DIR) return path.resolve(env.BKLOG_E2E_CASES_DIR);
  const { casesDir: dir } = loadLocalMockPaths(webRoot, env);
  if (dir) return dir;
  return path.join(globalSmokeRoot(webRoot, env), 'cases');
}

export function caseDocsDir(webRoot = findWebRoot(), env = process.env) {
  if (env.BKLOG_E2E_CASE_DOCS_DIR) return path.resolve(env.BKLOG_E2E_CASE_DOCS_DIR);
  return path.join(globalSmokeRoot(webRoot, env), '测试用例');
}

export function mockSource(webRoot = findWebRoot(), env = process.env) {
  if (env.BKLOG_E2E_MOCK_SOURCE) return path.resolve(env.BKLOG_E2E_MOCK_SOURCE);
  const reserved = env.AAFE_E2E_MOCK_DIR;
  if (reserved && mockDirHasScenes(path.resolve(reserved))) return path.resolve(reserved);
  const { mockDir } = loadLocalMockPaths(webRoot, env);
  if (mockDir) return mockDir;
  return path.join(globalSmokeRoot(webRoot, env), 'mock');
}
