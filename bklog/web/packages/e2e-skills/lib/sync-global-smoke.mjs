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

import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

import {
  assertDataRootOutsideProject,
  resolveLocalMockConfig,
} from './aafe-config.mjs';
import { findWebRoot } from './paths.mjs';

/**
 * Materialize a get_repository_directory snapshot into the configured external dataRoot.
 * Agent flow:
 * 1) Call MCP get_repository_directory({ directory: remoteDirectory, projectId })
 * 2) Save JSON to a temp file (outside repo) or pipe via --snapshot=
 * 3) Run: bklog-e2e sync-global-smoke --snapshot=<file>
 */
export async function syncGlobalSmokeFromSnapshot(snapshot, { webRoot = findWebRoot(), env = process.env } = {}) {
  const config = resolveLocalMockConfig(webRoot, env);
  const dataRoot = assertDataRootOutsideProject(webRoot, config.dataRoot);
  const targetRoot = path.join(dataRoot, config.globalSmoke.localRel);
  const files = snapshot?.files;
  if (!files || typeof files !== 'object') {
    throw new Error('GLOBAL_SMOKE snapshot missing files map (expected get_repository_directory payload)');
  }

  let written = 0;
  for (const [relative, content] of Object.entries(files)) {
    const rel = String(relative || '').replaceAll('\\', '/').replace(/^\/+/, '');
    if (!rel || rel.includes('..')) continue;
    const abs = path.join(targetRoot, rel);
    if (!abs.startsWith(targetRoot + path.sep) && abs !== targetRoot) continue;
    await mkdir(path.dirname(abs), { recursive: true });
    const body = typeof content === 'string' ? content : JSON.stringify(content, null, 2);
    await writeFile(abs, body, 'utf8');
    written += 1;
  }

  const meta = {
    syncedAt: new Date().toISOString(),
    projectId: config.globalSmoke.projectId,
    remoteDirectory: snapshot.remoteDirectory || config.globalSmoke.remoteDirectory,
    branch: snapshot.branch || null,
    localDir: targetRoot,
    fileCount: written,
  };
  await mkdir(targetRoot, { recursive: true });
  await writeFile(path.join(targetRoot, '.sync-meta.json'), `${JSON.stringify(meta, null, 2)}\n`, 'utf8');

  return {
    ok: true,
    dataRoot,
    targetRoot,
    written,
    casesDir: path.join(dataRoot, config.casesRel),
    mockDir: path.join(dataRoot, config.mockRel),
    meta,
    hint: [
      'GLOBAL_SMOKE docs/tests synced outside the repo.',
      `YAML cases expected at: ${path.join(dataRoot, config.casesRel)}`,
      `Mock scenes expected at: ${path.join(dataRoot, config.mockRel)}`,
      'Place or refresh those directories under the same dataRoot, then run: npm run e2e:doctor && npm run e2e:mock',
    ].join(' '),
  };
}
