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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));

test('fallback url resolver router defines components to avoid Vue Router no-match warnings', () => {
  const source = readFileSync(resolve(root, 'src/app/state/default-values.ts'), 'utf8');
  assert.match(source, /path:\s*'\/:pathMatch\(\.\*\)\*',\s*\n\s*component:\s*\(\)\s*=>\s*null/);
});

test('permission create-auth checks ignore AbortError caused by scope switches', () => {
  for (const file of [
    'src/features/clusters/current/cluster-manage/index.tsx',
    'src/features/collection/current/hook/useCollectList.ts',
    'src/features/collection/composables/use-collected-items.ts',
  ]) {
    const source = readFileSync(resolve(root, file), 'utf8');
    assert.match(source, /name === 'AbortError'\)\s*return;/, `${file} should ignore AbortError`);
  }
});

test('management tables do not render unregistered bk-table-setting-content components', () => {
  for (const file of [
    'src/features/grok/current/grok-table.tsx',
    'src/features/index-sets/log-collection/collection-item/index.vue',
    'src/features/clusters/status/es-cluster-mess/index.vue',
  ]) {
    const source = readFileSync(resolve(root, file), 'utf8');
    assert.doesNotMatch(source, /<bk-table-setting-content/, `${file} should not use bk-table-setting-content`);
    assert.match(source, /<TableColumnSetting/, `${file} should use native TableColumnSetting`);
  }
});

test('FieldItem declares toggleItem emit for fragment root rendering', () => {
  const source = readFileSync(resolve(root, 'src/features/retrieval/workbench/field-filter-comp/field-item.tsx'), 'utf8');
  assert.match(source, /@Component\(\{\s*emits:\s*\['toggleItem'\],?\s*\}\)/);
});
