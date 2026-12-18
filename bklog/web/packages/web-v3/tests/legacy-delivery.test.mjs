/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { resolve } from 'node:path';
import { resolveInstalledLogWeb, rewriteLegacyEntry, syncLegacyDeployment } from '../tools/legacy-static-entry.mjs';
import { verifyLegacyDeployment } from '../tools/verify-legacy-deployment.mjs';

test('deployment verification rejects missing, SPA-fallback or modified sealed V1 files', t => {
  const output = mkdtempSync(resolve(tmpdir(), 'bklog-legacy-delivery-'));
  t.after(() => rmSync(output, { recursive: true, force: true }));
  assert.throws(() => verifyLegacyDeployment(output), /Missing deployed legacy V1 index\.html/);

  const installed = resolveInstalledLogWeb();
  const files = readdirSync(installed.distDir, { recursive: true, withFileTypes: true }).filter(file => file.isFile());
  syncLegacyDeployment(output);
  assert.deepEqual(verifyLegacyDeployment(output), {
    status: 'STATIC_DELIVERY_VERIFIED',
    version: installed.version,
    files: files.length,
    runtimeAccepted: false,
  });

  const index = resolve(output, 'legacy-v1/index.html');
  const original = readFileSync(index);
  writeFileSync(index, '<title>Vue3</title>');
  assert.throws(() => verifyLegacyDeployment(output), /index\.html differs from its source/);
  writeFileSync(index, original);
  writeFileSync(resolve(output, 'legacy-v1/assets', installed.entry.entryJs), 'changed');
  assert.throws(() => verifyLegacyDeployment(output), {
    message: `Missing or changed legacy V1 asset: ${installed.entry.entryJs}`,
  });
});

test('legacy directory entry is served before SPA fallback, including deployment subpaths', () => {
  assert.equal(rewriteLegacyEntry('/legacy-v1/'), '/legacy-v1/index.html');
  assert.equal(rewriteLegacyEntry('/logs/legacy-v1/?fixture=1', '/logs/'), '/logs/legacy-v1/index.html?fixture=1');
  assert.equal(rewriteLegacyEntry('/legacy-v1/host.js'), '/legacy-v1/host.js');
  assert.equal(rewriteLegacyEntry('/retrieve/900101'), '/retrieve/900101');
});
