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
import { createRequire } from 'node:module';
import path from 'node:path';

import {
  docsLayoutStatus,
  findWebRoot,
  packageRootFromMeta,
  resolveAafeE2eModule,
  resolvePlaywrightBin,
} from './paths.mjs';
import { resolveLocalMockConfig } from './aafe-config.mjs';

export function runDoctor({ startDir = packageRootFromMeta() } = {}) {
  const webRoot = findWebRoot(startDir);
  const localMock = resolveLocalMockConfig(webRoot);
  const layout = docsLayoutStatus(webRoot);
  const pkg = JSON.parse(readFileSync(path.join(webRoot, 'package.json'), 'utf8'));
  const e2eMock = pkg?.scripts?.['e2e:mock'] || null;
  const devE2e = pkg?.scripts?.['dev:e2e'] || null;
  const playwrightBin = resolvePlaywrightBin(webRoot);
  let aafeCompile = null;
  let aafeError = null;
  try {
    aafeCompile = resolveAafeE2eModule(webRoot, 'compile.js');
  } catch (error) {
    aafeError = error instanceof Error ? error.message : String(error);
  }
  const settingsCandidates = [
    path.join(webRoot, 'packages/web-v2/local.settings.e2e.js'),
    path.join(webRoot, 'local.settings.e2e.js'),
    path.join(webRoot, 'packages/web-v2/local.settings.e2e.aafe.cjs'),
    path.join(webRoot, 'local.settings.e2e.aafe.cjs'),
  ];
  const settingsPath = settingsCandidates.find((candidate) => existsSync(candidate)) || settingsCandidates[0];
  let settingsReady = false;
  if (existsSync(settingsPath)) {
    try {
      createRequire(import.meta.url)(settingsPath);
      settingsReady = true;
    } catch {
      settingsReady = false;
    }
  }
  const configuredRetrieve = process.env.BKLOG_MOCK_SCENE || localMock.defaultScene || '';
  const retrieveSceneLabel = configuredRetrieve || 'retrieve-default';
  const requiredSceneIds = ['manage-log-collection', 'collect-bkdata-select-dialog', retrieveSceneLabel];
  const requiredScenes = (() => {
    const mockDir = layout.mockDir;
    if (!mockDir) return { required: requiredSceneIds, missing: [...requiredSceneIds] };
    const hasScene = (scene) => {
      if (existsSync(path.join(mockDir, scene, 'manifest.json'))) return true;
      if (!configuredRetrieve && scene === 'retrieve-default' && existsSync(mockDir)) {
        try {
          return readdirSync(mockDir, { withFileTypes: true }).some(
            (entry) =>
              entry.isDirectory() &&
              entry.name.startsWith('retrieve-') &&
              existsSync(path.join(mockDir, entry.name, 'manifest.json')),
          );
        } catch {
          return false;
        }
      }
      return false;
    };
    const missing = requiredSceneIds.filter((scene) => !hasScene(scene));
    return { required: requiredSceneIds, missing };
  })();

  const ok =
    Boolean(e2eMock) &&
    Boolean(devE2e) &&
    layout.ready &&
    existsSync(playwrightBin) &&
    Boolean(aafeCompile) &&
    settingsReady &&
    requiredScenes.missing.length === 0;

  return {
    ok,
    webRoot,
    scripts: { 'e2e:mock': e2eMock, 'dev:e2e': devE2e },
    localMock: {
      source: localMock.source,
      dataRoot: localMock.dataRoot,
      casesRel: localMock.casesRel,
      mockRel: localMock.mockRel,
      globalSmoke: localMock.globalSmoke,
    },
    docs: layout,
    playwrightBin,
    playwrightReady: existsSync(playwrightBin),
    aafeCompile,
    aafeError,
    localSettingsE2e: settingsPath,
    localSettingsReady: settingsReady,
    requiredScenes,
    hint: ok
      ? null
      : [
          !localMock.dataRoot
            ? 'Configure .aafe.config.json → e2e.localMock.dataRoot (absolute path outside bklog/web).'
            : null,
          !layout.hasGlobalSmoke
            ? `Sync GLOBAL_SMOKE via MCP get_repository_directory then: npm run e2e:sync-smoke -- --snapshot=<file>`
            : null,
          !layout.hasGlobalSmokeResponse
            ? `Sync GLOBAL_SMOKE/response via MCP (${localMock.globalSmoke?.responseRemoteDirectory || 'bk_log_web/GLOBAL_SMOKE/response'}) then: npm run e2e:sync-response -- --snapshot=<file>`
            : null,
          !layout.hasCases
            ? `Put YAML cases under ${layout.casesDir || '<dataRoot>/architecture-chema/cases'}`
            : null,
          !layout.hasMockDir
            ? `Put mock scenes under ${layout.mockDir || '<dataRoot>/architecture-chema/mock'}`
            : null,
          requiredScenes.missing.length
            ? `Missing mock scenes: ${requiredScenes.missing.join(', ')} under ${layout.mockDir || '<dataRoot>/architecture-chema/mock'}`
            : null,
          layout.configError,
        ]
          .filter(Boolean)
          .join(' '),
  };
}
