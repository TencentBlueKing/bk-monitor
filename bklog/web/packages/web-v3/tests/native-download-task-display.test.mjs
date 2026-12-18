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
import ts from 'typescript';
import * as Vue from 'vue';
import { Progress } from 'tdesign-vue-next';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const result = new URL('../src/features/retrieval/workbench/result-comp/', import.meta.url);
const TaskItem = loadTypeScript(
  new URL('TaskItem.tsx', result),
  {
    vue: Vue,
    'tdesign-vue-next': { Progress },
    '@/shared/composables/use-locale': { t: key => key },
    '@/features/retrieval/workbench/result-comp/download/downloadProgress': loadTypeScript(
      new URL('download/downloadProgress.ts', result),
    ),
  },
  { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
).default;

function nodes(node) {
  if (!Vue.isVNode(node)) return [];
  return [node, ...(Array.isArray(node.children) ? node.children.flatMap(nodes) : [])];
}

function renderTask(item) {
  const emitted = [];
  const render = TaskItem.setup({ item }, { emit: (...args) => emitted.push(args) });
  const tree = nodes(render());
  const bars = tree.filter(node => node.type === Progress);
  assert.equal(bars.length, 1);
  return {
    progress: bars[0].props,
    find: className => tree.find(node => node.props?.class === className),
    emitted,
  };
}

test('download, package and upload show formatted counts and rounded progress without retry', () => {
  for (const status of ['download_log', 'export_package', 'export_upload']) {
    const { progress, find, emitted } = renderTask({
      id: 7,
      export_status: status,
      progressPercent: 37,
      exported_count: 37,
      export_total_count: 100,
    });
    assert.equal(progress.percentage, 37, status);
    assert.equal(progress.color, 'var(--bklog-brand-primary)');
    assert.equal(progress.label, false);
    assert.equal(progress.strokeWidth, 6);
    assert.equal(find('task-id').children.join(''), '#7');
    assert.equal(find('progress-text').children.join(''), '37 % (37 / 100)');
    assert.equal(find('detail-link'), undefined);
    assert.deepEqual(emitted, []);
  }
});

test('progress rounds fractional percentages, formats large counts and handles missing totals', () => {
  for (const [percent, count, total, expected, text] of [
    [37.5, 1500, 4000, 38, '37.5 % (1.5K / 4K)'],
    [0, 0, null, 0, '0 % (0 / --)'],
    [100, 100, 100, 100, '100 % (100 / 100)'],
  ]) {
    const { progress, find } = renderTask({
      id: 7,
      export_status: 'download_log',
      progressPercent: percent,
      exported_count: count,
      export_total_count: total,
    });
    assert.equal(progress.percentage, expected);
    assert.equal(find('progress-text').children.join(''), text);
  }
});

test('pending tasks retain existing progress or default to zero without showing a retry link', () => {
  for (const [progressPercent, expected] of [
    [37, 37],
    [null, 0],
    [undefined, 0],
  ]) {
    const { progress, find, emitted } = renderTask({
      id: 7,
      export_status: null,
      progressPercent,
    });
    assert.equal(progress.percentage, expected);
    assert.equal(progress.label, false);
    assert.equal(progress.color, 'var(--bklog-brand-primary)');
    assert.equal(find('status-text').children, '未启动');
    assert.equal(find('progress-text'), undefined);
    assert.equal(find('detail-link'), undefined);
    assert.deepEqual(emitted, []);
  }
});

test('failed task keeps its progress and retries the same item once without bubbling', () => {
  const item = { id: 7, export_status: 'failed', progressPercent: 37 };
  const { progress, find, emitted } = renderTask(item);
  assert.equal(progress.percentage, 37);
  assert.equal(progress.color, 'var(--bk-color-danger-02)');
  assert.equal(progress.label, false);
  assert.equal(find('status-text').children, '失败');
  assert.equal(find('progress-text'), undefined);
  const retry = find('detail-link');
  assert.equal(retry.children, '重试');
  assert.deepEqual(emitted, []);
  let stopped = 0;
  retry.props.onClick({
    stopPropagation() {
      stopped++;
    },
  });
  assert.equal(stopped, 1);
  assert.deepEqual(emitted, [['retry-export', item]]);
  assert.equal(emitted[0][1], item);
});
