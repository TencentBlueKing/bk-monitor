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

import assert from 'node:assert/strict';
import { existsSync, readFileSync, readdirSync } from 'node:fs';
import { isBuiltin } from 'node:module';
import { relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parse } from 'yaml';
import { packageRoot, references, walk } from './ai-native.mjs';
import { readWorkspaceLock, v3LockInputs, v3Path, webRoot } from './workspace-lock.mjs';

const fields = ['dependencies', 'devDependencies', 'optionalDependencies'];

export function checkDeclarations(manifest, importer) {
  for (const field of fields) {
    const specs = Object.entries(importer[field] ?? {}).map(([name, ref]) => [name, ref.specifier]);
    assert.deepEqual(Object.fromEntries(specs), manifest[field] ?? {}, `${manifest.name} ${field} differs from pnpm-lock.yaml`);
  }
}

export function undeclaredImports(source, file, declared) {
  const missing = new Set();
  for (const { kind, specifier } of references(source, file)) {
    if (!['module', 'import', 'require', 'type'].includes(kind)) continue;
    const path = specifier.split('!').at(-1).split('?')[0];
    if (/^(?:\.|\/|@\/|#)/.test(path) || isBuiltin(path)) continue;
    if (path === '@legacy-vue' && (kind === 'type' || /\.d\.[cm]?ts$/.test(file))) continue;
    const name = path.split('/').slice(0, path.startsWith('@') ? 2 : 1).join('/');
    if (!declared.has(name)) missing.add(name);
  }
  return [...missing];
}

export function checkInstallBoundary(workspace, root, lock) {
  assert.deepEqual([...workspace.packages].sort(), [v3Path, 'scripts'], 'Unexpected workspace packages');
  assert.equal(workspace.sharedWorkspaceLockfile, true, 'The web workspace must share one lockfile');
  assert.deepEqual(workspace.publicHoistPattern, ['@bkagents/agent-runtime'], 'Only the development CLI may be hoisted');
  assert.equal(workspace.resolvePeersFromWorkspaceRoot, false, 'V3 peers must not depend on root tools');
  assert.deepEqual(Object.keys(lock.importers).sort(), ['.', v3Path, 'scripts'], 'Unexpected pnpm workspace importers');
  // pnpm 10 always includes the workspace root, even for a filtered frozen install.
  for (const field of [...fields, 'peerDependencies']) {
    assert.equal(Object.keys(root[field] ?? {}).length, 0, `Root ${field} would be installed in CI; use scripts/package.json`);
  }
  assert.deepEqual(lock.importers['.'], {}, 'Root lock importer must not install tools');
}

function checkWorkspace() {
  const workspace = parse(readFileSync(new URL('pnpm-workspace.yaml', webRoot), 'utf8'));
  const root = JSON.parse(readFileSync(new URL('package.json', webRoot), 'utf8'));
  const lock = readWorkspaceLock();
  checkInstallBoundary(workspace, root, lock);
  assert.ok(!existsSync(new URL('package-lock.json', webRoot)), 'Unexpected npm lock at workspace root');
  for (const pkg of ['packages/web-v1', 'packages/web-v2', v3Path, 'scripts']) {
    assert.ok(!existsSync(new URL(`${pkg}/pnpm-lock.yaml`, webRoot)), `Unexpected ${pkg}/pnpm-lock.yaml`);
    const legacy = pkg === 'packages/web-v1' || pkg === 'packages/web-v2';
    assert.equal(existsSync(new URL(`${pkg}/package-lock.json`, webRoot)), legacy, `Wrong npm lock: ${pkg}`);
  }
  const manifest = JSON.parse(readFileSync(resolve(packageRoot, 'package.json'), 'utf8'));
  checkDeclarations(manifest, v3LockInputs(lock).importer);
  const declared = new Set(fields.flatMap(field => Object.keys(manifest[field] ?? {})));
  const files = [
    ...walk(resolve(packageRoot, 'src')),
    ...walk(resolve(packageRoot, 'tools')),
    ...readdirSync(packageRoot).filter(name => name.startsWith('vite.')).map(name => resolve(packageRoot, name)),
  ];
  const errors = [];
  for (const file of files.filter(path => /\.(?:[cm]?[jt]sx?|vue)$/.test(path))) {
    const missing = undeclaredImports(readFileSync(file, 'utf8'), file, declared);
    if (missing.length) errors.push(`${relative(packageRoot, file)}: ${missing.join(', ')}`);
  }
  if (errors.length) throw new Error(`Undeclared web-v3 imports:\n${errors.join('\n')}`);
  console.log('Workspace verified: independent V1/V2 npm locks, shared V3 lock and declared imports');
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) checkWorkspace();
