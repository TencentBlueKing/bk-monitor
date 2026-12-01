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

import path from 'node:path';
import { fileURLToPath } from 'node:url';

import {
  docsLayoutStatus,
  findWebRoot,
  importAafeE2e,
  loadLocalMockPaths,
  resolvePlaywrightBin,
} from '../paths.mjs';

export const HERE = path.dirname(fileURLToPath(import.meta.url));
export const WEB = findWebRoot(HERE);

const PATHS = loadLocalMockPaths(WEB);
export const DOCS_ROOT = PATHS.dataRoot;
export const ARCH = PATHS.casesDir ? path.dirname(PATHS.casesDir) : null;
export const CASES_DIR = PATHS.casesDir;
export const MOCK_ROOT = PATHS.mockDir;
export const GLOBAL_SMOKE_DIR = PATHS.globalSmokeDir;
export const CASE_DOCS_DIR = PATHS.caseDocsDir;
export const REPO = path.resolve(WEB, '../..');
export const PLAYWRIGHT_BIN = resolvePlaywrightBin(WEB);
export const LOCAL_MOCK_CONFIG = PATHS.config;

export function layoutStatus() {
  return docsLayoutStatus(WEB);
}

export async function loadCompileCaseToSpec() {
  const mod = await importAafeE2e(WEB, 'compile.js');
  return mod.compileCaseToSpec;
}

export async function loadParseCaseYaml() {
  const mod = await importAafeE2e(WEB, 'yaml.js');
  return mod.parseCaseYaml;
}

export function assertDocsReady() {
  const status = layoutStatus();
  if (status.ready) return status;
  throw new Error(
    [
      status.configError || 'Private e2e data is not ready.',
      `dataRoot: ${status.dataRoot || '(unset — configure .aafe.config.json → e2e.localMock.dataRoot)'}`,
      `cases: ${status.casesDir || '(unset)'} (count=${status.caseCount})`,
      `mock: ${status.mockDir || '(unset)'}`,
      `GLOBAL_SMOKE: ${status.globalSmokeDir || '(unset)'} (files=${status.smokeFileCount})`,
      '1) Set absolute dataRoot outside bklog/web in .aafe.config.json',
      '2) Agent: get_repository_directory → bklog-e2e sync-global-smoke --snapshot=<file>',
      '3) Ensure architecture-chema/cases + mock exist under dataRoot',
      '4) npm run e2e:doctor',
    ].join(' '),
  );
}
