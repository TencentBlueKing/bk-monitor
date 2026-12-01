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
 * Materialize GLOBAL_SMOKE/response snapshot into local dataRoot.
 *
 * Canonical remote layout is flat under GLOBAL_SMOKE/response:
 * - index.json / README.md / config.json
 * - responses/ (merged deduped API bodies)
 * - scenes/<module-or-route>/responses/ (AI-Native capture buckets)
 * - retrieve-<indexId>/ (legacy retrieve scene alias)
 *
 * Push: after capture:ai-native, oneshot Memory wipe+rewrite flat tree to
 * bk_log_web/GLOBAL_SMOKE/response (avoid residual files/<rel>/content.json).
 *
 * Legacy leaf layouts are still accepted when pulling old snapshots:
 * - files/<rel>/content.json
 * - index/index.json / pack/*
 *
 * Agent flow:
 * 1) get_repository_directory({ directory: responseRemoteDirectory, projectId })
 * 2) bklog-e2e sync-global-smoke-response --snapshot=<file>
 */
function normalizeResponseFiles(files = {}) {
  const out = {};
  for (const [relative, content] of Object.entries(files)) {
    const rel = String(relative || '').replaceAll('\\', '/').replace(/^\/+/, '');
    if (!rel || rel.includes('..')) continue;

    // Legacy leaf file body
    const leaf = rel.match(/^files\/(.+)\/content\.json$/);
    if (leaf) {
      out[leaf[1]] = content;
      continue;
    }
    // Legacy nested meta
    if (rel === 'index/index.json') {
      out['index.json'] = content;
      continue;
    }
    if (rel === 'pack/README.md') {
      out['README.md'] = content;
      continue;
    }
    if (rel.startsWith('pack/') || rel.startsWith('index/')) continue;
    if (rel.endsWith('.pack.json') || rel.endsWith('pack-meta.json') || rel === 'SYNC-INDEX.json') continue;
    if (rel.endsWith('/content.json')) continue;
    out[rel] = content;
  }
  return out;
}

export async function syncGlobalSmokeResponseFromSnapshot(
  snapshot,
  { webRoot = findWebRoot(), env = process.env } = {},
) {
  const config = resolveLocalMockConfig(webRoot, env);
  const dataRoot = assertDataRootOutsideProject(webRoot, config.dataRoot);
  const smokeRel = config.globalSmoke.localRel || 'GLOBAL_SMOKE';
  const responseRel = config.globalSmoke.responseRel || 'response';
  const targetRoot = path.join(dataRoot, smokeRel, responseRel);
  const normalized = normalizeResponseFiles(snapshot?.files || {});
  if (!Object.keys(normalized).length) {
    throw new Error(
      'GLOBAL_SMOKE/response snapshot missing usable files (expected expanded tree or files/<rel>/content.json)',
    );
  }

  let written = 0;
  for (const [relative, content] of Object.entries(normalized)) {
    const abs = path.join(targetRoot, relative);
    if (!abs.startsWith(targetRoot + path.sep) && abs !== targetRoot) continue;
    await mkdir(path.dirname(abs), { recursive: true });
    const body = typeof content === 'string' ? content : JSON.stringify(content, null, 2);
    await writeFile(abs, body, 'utf8');
    written += 1;
  }

  const meta = {
    syncedAt: new Date().toISOString(),
    projectId: config.globalSmoke.projectId,
    remoteDirectory:
      snapshot.remoteDirectory ||
      config.globalSmoke.responseRemoteDirectory ||
      'bk_log_web/GLOBAL_SMOKE/response',
    sourceRemote: config.globalSmoke.responseRemoteDirectory || 'bk_log_web/GLOBAL_SMOKE/response',
    branch: snapshot.branch || null,
    localDir: targetRoot,
    fileCount: written,
  };
  await mkdir(targetRoot, { recursive: true });
  await writeFile(path.join(targetRoot, '.sync-meta.json'), `${JSON.stringify(meta, null, 2)}\n`, 'utf8');
  await writeFile(
    path.join(targetRoot, 'SYNC-INDEX.json'),
    `${JSON.stringify(
      {
        ...meta,
        files: Object.keys(normalized).sort(),
      },
      null,
      2,
    )}\n`,
    'utf8',
  );

  return {
    ok: true,
    dataRoot,
    targetRoot,
    written,
    mockDir: path.join(dataRoot, config.mockRel),
    meta,
    hint: [
      'GLOBAL_SMOKE/response mock tree synced outside the repo.',
      `Local: ${targetRoot}`,
      `Remote: ${meta.remoteDirectory}`,
    ].join(' '),
  };
}
