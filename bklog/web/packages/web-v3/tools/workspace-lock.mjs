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

import { readFileSync } from 'node:fs';
import { parse } from 'yaml';

export const webRoot = new URL('../../../', import.meta.url);
export const v3Path = 'packages/web-v3';
export const readWorkspaceLock = () => parse(readFileSync(new URL('pnpm-lock.yaml', webRoot), 'utf8'));

// pnpm v9 lock format: importer versions and snapshot edges retain their peer suffixes.
// Follow both regular and optional edges, but never seed the traversal with root tools.
export function v3LockInputs(lock) {
  const importer = lock.importers?.[v3Path];
  if (String(lock.lockfileVersion) !== '9.0' || !importer) {
    throw new Error('Expected a pnpm v9 workspace lock with a packages/web-v3 importer');
  }
  const snapshots = new Map();
  const packages = new Map();
  function visit(name, ref) {
    // npm aliases already carry the actual package name, e.g. vuedraggable@4.1.0(...).
    const key = Object.hasOwn(lock.snapshots, `${name}@${ref}`) ? `${name}@${ref}` : ref;
    if (snapshots.has(key)) return;
    const snapshot = lock.snapshots[key];
    const packageId = key.split('(')[0];
    if (!snapshot || !lock.packages[packageId]) {
      throw new Error(`Missing workspace lock entry: ${name}@${ref}`);
    }
    snapshots.set(key, snapshot);
    packages.set(packageId, lock.packages[packageId]);
    for (const edges of [snapshot.dependencies, snapshot.optionalDependencies]) {
      for (const [dependency, version] of Object.entries(edges ?? {})) visit(dependency, version);
    }
  }
  for (const field of ['dependencies', 'devDependencies', 'optionalDependencies']) {
    for (const [name, { version }] of Object.entries(importer[field] ?? {})) visit(name, version);
  }
  return {
    lockfileVersion: lock.lockfileVersion,
    settings: lock.settings,
    pnpmfileChecksum: lock.pnpmfileChecksum,
    importer,
    packages: Object.fromEntries(packages),
    snapshots: Object.fromEntries(snapshots),
  };
}
