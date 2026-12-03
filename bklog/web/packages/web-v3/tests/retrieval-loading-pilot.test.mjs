/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { resolveSceneEmptyView } from '../src/features/retrieval/workspace/scene-empty-view.ts';

const source = readFileSync(
  new URL('../src/features/retrieval/workspace/search-result/log-clustering/log-table/index.tsx', import.meta.url),
  'utf8',
);
const style = readFileSync(
  new URL('../src/features/retrieval/workspace/search-result/log-clustering/log-table/index.scss', import.meta.url),
  'utf8',
);
const skeleton = readFileSync(new URL('../src/app/skeleton/clustering-loader.vue', import.meta.url), 'utf8');

test('cluster table uses native TDesign loading without changing request ownership', () => {
  assert.match(source, /Loading as TLoading/);
  assert.match(source, /loading=\{tableLoading\.value\}/);
  assert.match(source, /showOverlay/);
  assert.match(source, /zIndex=\{0\}/);
  assert.match(source, /data-testid='cluster-table-loading'/);
  assert.match(source, /@\/shared\/ui\/loading\/native/);
  assert.doesNotMatch(source, /v-bkloading/);

  assert.match(source, /const seq = refreshSeq/);
  assert.match(source, /seq !== refreshSeq \|\| isUnmounted/);
  assert.match(source, /\.finally\(\(\) =>/);
  assert.match(style, /\.cluster-table-loading/);
  assert.match(style, /min-height: 0/);
  assert.match(style, /background-color: transparent/);
  assert.match(source, /indicator=\{false\}/);

  assert.doesNotMatch(skeleton, /<bk-table/);
  assert.match(skeleton, /class="skeleton-table__row"/);
  assert.match(skeleton, /height: 43px/);
});

test('scene results show the matching empty state only after the field request settles', () => {
  const initial = {
    isSceneMode: true,
    isSceneFilterEmpty: false,
    isFieldListFetched: false,
    isFieldListEmpty: false,
    hasFieldRequestError: false,
    isSceneLoading: true,
  };
  const loading = {
    showSceneEmptyTip: false,
    showFieldEmptyTip: false,
    showFieldErrorTip: false,
    hideSearchResult: true,
    showResultSkeleton: true,
  };
  const unfiltered = {
    showSceneEmptyTip: true,
    showFieldEmptyTip: false,
    showFieldErrorTip: false,
    hideSearchResult: true,
    showResultSkeleton: false,
  };
  // 1. Default unfiltered scene mode -> "当前日志未过滤"
  assert.deepEqual(
    resolveSceneEmptyView({ ...initial, isSceneFilterEmpty: true, isSceneLoading: false }),
    unfiltered,
  );
  // 2. First filter added before clicking query -> still "当前日志未过滤" (not blank, not skeleton)
  assert.deepEqual(resolveSceneEmptyView({ ...initial, isSceneLoading: false }), unfiltered);
  // 2.5 Clicked query, field request in flight -> skeleton
  assert.deepEqual(resolveSceneEmptyView(initial), loading);
  const refreshingEmpty = { ...initial, isFieldListFetched: true, isFieldListEmpty: true };
  assert.deepEqual(resolveSceneEmptyView(refreshingEmpty), loading);
  // 3. Clicked query, empty fields -> "未匹配到索引集"
  assert.deepEqual(resolveSceneEmptyView({ ...refreshingEmpty, isSceneLoading: false }), {
    ...loading,
    showFieldEmptyTip: true,
    showResultSkeleton: false,
  });
  const failed = { ...refreshingEmpty, hasFieldRequestError: true };
  assert.deepEqual(resolveSceneEmptyView(failed), loading);
  assert.deepEqual(resolveSceneEmptyView({ ...failed, isSceneLoading: false }), {
    ...loading,
    showFieldErrorTip: true,
    showResultSkeleton: false,
  });
  assert.deepEqual(resolveSceneEmptyView({ ...initial, isSceneFilterEmpty: true }), unfiltered);
  for (const input of [{ ...initial, isSceneMode: false }, { ...initial, isFieldListFetched: true }]) {
    assert.deepEqual(resolveSceneEmptyView(input), {
      ...loading,
      hideSearchResult: false,
      showResultSkeleton: false,
    });
  }
});

test('scene filter keeps query hint hidden before first query and resets fetched state when cleared', () => {
  const sceneFilterSource = readFileSync(
    new URL('../src/features/retrieval/workspace/search-bar/scene-filter/index.tsx', import.meta.url),
    'utf8',
  );
  const workspaceSource = readFileSync(
    new URL('../src/features/retrieval/workspace/index.tsx', import.meta.url),
    'utf8',
  );
  assert.match(
    sceneFilterSource,
    /if \(lastQueriedFilterValues\.value === null\)\s*\{[\s\S]*?showQueryHint\.value = false;[\s\S]*?isSceneFilterChanged: hasValues/,
  );
  assert.match(workspaceSource, /watch\(isSceneFilterEmpty,\s*empty\s*=>\s*\{[\s\S]*?isFieldListFetched\.value = false;/);
});

test('clustering tab renders skeleton immediately during initial status request and avoids hidden duplicate mount', () => {
  const containerSource = readFileSync(
    new URL('../src/features/retrieval/workspace/search-result/index.tsx', import.meta.url),
    'utf8',
  );
  const panelSource = readFileSync(
    new URL('../src/features/retrieval/workbench/search-result-panel/index.vue', import.meta.url),
    'utf8',
  );
  const clusteringEntrySource = readFileSync(
    new URL('../src/features/retrieval/workspace/search-result/log-clustering/index.tsx', import.meta.url),
    'utf8',
  );

  assert.match(containerSource, /<SearchResultPanel[\s\S]*?originOnly/);
  assert.match(containerSource, /loader: \(\) => import\([\s\S]*?\.\/log-clustering\/index'\),[\s\S]*?suspensible: false/);
  assert.match(panelSource, /v-else-if="!originOnly && activeTab === 'clustering'"/);
  assert.match(clusteringEntrySource, /const isStatusLoading = ref\(true\)/);
  assert.match(clusteringEntrySource, /globalLoading\.value \|\| \(exhibitAll\.value && isStatusLoading\.value\)/);
  assert.doesNotMatch(clusteringEntrySource, /if \(!statusError\.value && !clusterStepData\.value\) return null/);
});
