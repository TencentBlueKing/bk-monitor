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

import { loadTypeScript } from './helpers/load-typescript.mjs';
import assert from 'node:assert/strict';
import { test } from 'node:test';
const {
  extractRequestId,
  isInternalApiDump,
  parseCollectorApiError,
} = loadTypeScript(new URL('../src/shared/lib/collector-api-error.parser.ts', import.meta.url));

const TAPD_MESSAGE =
  '7fcce575d86c218cd939b429957c0660：[log_search元数据-API][Metadata元数据-API]Failed to get partitions path => /api/bk-monitor/prod/app/metadata/kafka_tail/（3600500）path => /api/c/compapi/v2/bk_log/databus_collectors/collector_config_id/tail/（3600500）';

test('extracts request id from backend message prefix', () => {
  assert.equal(extractRequestId(TAPD_MESSAGE), '7fcce575d86c218cd939b429957c0660');
});

test('extracts request id from traceparent when message has none', () => {
  assert.equal(
    extractRequestId('plain error', '00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-01'),
    'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa',
  );
});

test('maps kafka_tail / partitions dump to kafka_tail kind', () => {
  const parsed = parseCollectorApiError(TAPD_MESSAGE);
  assert.equal(parsed.kind, 'kafka_tail');
  assert.equal(parsed.requestId, '7fcce575d86c218cd939b429957c0660');
  assert.equal(parsed.original.includes('kafka_tail'), true);
});

test('does not rewrite ordinary user-facing chinese errors', () => {
  const parsed = parseCollectorApiError('请选择集群');
  assert.equal(parsed.kind, null);
  assert.equal(isInternalApiDump('请选择集群'), false);
});

test('maps generic path dump without kafka_tail', () => {
  const parsed = parseCollectorApiError('[log_search元数据-API] boom path => /api/c/compapi/v2/bk_log/foo/');
  assert.equal(parsed.kind, 'internal_dump');
});
