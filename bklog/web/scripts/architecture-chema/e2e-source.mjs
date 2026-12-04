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
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_GLOBAL_SMOKE_DIR = path.join(os.tmpdir(), 'bklog-e2e-global-smoke');

function readLaunchFile() {
  const file = process.env.BKLOG_E2E_LAUNCH_CONFIG
    ? path.resolve(process.env.BKLOG_E2E_LAUNCH_CONFIG)
    : path.join(HERE, 'e2e-launch.json');
  if (!existsSync(file)) return { file, config: {} };
  return { file, config: JSON.parse(readFileSync(file, 'utf8')) };
}

export function launchFile() {
  return readLaunchFile();
}

export function globalSmokeRoot() {
  const { config } = readLaunchFile();
  return path.resolve(process.env.BKLOG_GLOBAL_SMOKE_DIR || config.globalSmokeDir || DEFAULT_GLOBAL_SMOKE_DIR);
}

function reservedCasesDir() {
  if (!process.env.AAFE_E2E_MOCK_DIR) return '';
  const localCases = path.resolve(HERE, '../../tests/ui-ai/cases');
  if (!existsSync(localCases)) return '';
  try {
    const hasYaml = readdirSync(localCases).some((name) => name.endsWith('.yaml') || name.endsWith('.yml'));
    return hasYaml ? localCases : '';
  } catch {
    return '';
  }
}

export function casesDir() {
  const reserved = reservedCasesDir();
  if (reserved) return reserved;
  const { config } = readLaunchFile();
  return path.resolve(
    process.env.BKLOG_E2E_CASES_DIR || config.casesDir || path.join(globalSmokeRoot(), 'cases'),
  );
}

export function caseDocsDir() {
  const { config } = readLaunchFile();
  return path.resolve(
    process.env.BKLOG_E2E_CASE_DOCS_DIR || config.caseDocsDir || path.join(globalSmokeRoot(), '测试用例'),
  );
}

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
  if (existsSync(path.join(dir, 'config.json'))) return true;
  try {
    return readdirSync(dir, { withFileTypes: true }).some(
      (entry) => entry.isDirectory() && existsSync(path.join(dir, entry.name, 'manifest.json')),
    );
  } catch {
    return false;
  }
}

export function mockSource() {
  if (process.env.BKLOG_E2E_MOCK_SOURCE) return path.resolve(process.env.BKLOG_E2E_MOCK_SOURCE);
  const reserved = process.env.AAFE_E2E_MOCK_DIR;
  if (reserved && mockDirHasScenes(path.resolve(reserved))) return path.resolve(reserved);
  const { config } = readLaunchFile();
  return path.resolve(config.mockSource || path.join(globalSmokeRoot(), 'mock'));
}
