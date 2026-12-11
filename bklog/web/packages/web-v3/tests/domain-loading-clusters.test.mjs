/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const readSource = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const currentTable = readSource('../src/features/clusters/current/cluster-manage/index.tsx');
const currentSlider = readSource('../src/features/clusters/current/cluster-manage/es-slider.tsx');
const classicTable = readSource('../src/features/clusters/status/es-cluster-mess/index.vue');
const classicSlider = readSource('../src/features/clusters/status/es-cluster-mess/es-slider.vue');

test('cluster table and slider variants use the shared native TDesign loading component', () => {
  for (const source of [currentTable, currentSlider, classicTable, classicSlider]) {
    assert.doesNotMatch(source, /v-bkloading/);
  }

  assert.match(currentTable, /data-testid='cluster-table-loading'/);
  assert.match(currentTable, /loading=\{tableLoading\.value\}/);
  assert.match(currentSlider, /data-testid='cluster-slider-loading'/);
  assert.match(currentSlider, /loading=\{sliderLoading\.value\}/);

  assert.match(classicTable, /data-testid="cluster-table-loading"/);
  assert.match(classicTable, /:loading="tableLoading"/);
  assert.match(classicTable, /BklogLoading/);
  assert.match(classicSlider, /data-testid="cluster-slider-loading"/);
  assert.match(classicSlider, /:loading="sliderLoading"/);
  assert.match(classicSlider, /BklogLoading/);
});
