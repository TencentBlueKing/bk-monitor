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
import { loadTypeScript } from './helpers/load-typescript.mjs';

const queue = loadTypeScript(new URL('../src/features/retrieval/loading-queue.ts', import.meta.url));

test('trend skeleton waits until the page skeleton leaves the queue', () => {
  queue.resetRetrieveLoadingQueue();
  const releasePage = queue.acquireRetrieveLoading('page');
  const releaseTrend = queue.acquireRetrieveLoading('trend');

  assert.equal(queue.shouldPaintRetrieveLoading('page'), true);
  assert.equal(queue.shouldPaintRetrieveLoading('trend'), false);
  assert.equal(queue.isRetrieveLoadingCovered('trend'), true);

  releasePage();
  assert.equal(queue.shouldPaintRetrieveLoading('page'), false);
  assert.equal(queue.shouldPaintRetrieveLoading('trend'), true);
  assert.equal(queue.isRetrieveLoadingCovered('trend'), false);

  releaseTrend();
  assert.equal(queue.shouldPaintRetrieveLoading('trend'), false);
  releaseTrend();
  queue.resetRetrieveLoadingQueue();
});

test('trend skeleton paints on its own after the page skeleton is already gone', () => {
  queue.resetRetrieveLoadingQueue();
  const releaseTrend = queue.acquireRetrieveLoading('trend');
  assert.equal(queue.shouldPaintRetrieveLoading('trend'), true);
  releaseTrend();
  assert.equal(queue.isRetrieveLoadingActive('trend'), false);
  queue.resetRetrieveLoadingQueue();
});
