/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const readSource = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const gradeOption = readSource('../src/features/charts/components/grade-option.tsx');
const trendChart = readSource('../src/features/charts/trend-chart.vue');
const grokTable = readSource('../src/features/grok/current/grok-table.tsx');
const grokSlider = readSource('../src/features/grok/current/grok-slider.tsx');

test('charts and grok domains use the shared native TDesign loading component', () => {
  for (const source of [gradeOption, trendChart, grokTable, grokSlider]) {
    assert.doesNotMatch(source, /v-bkloading/);
  }

  assert.match(gradeOption, /data-testid='grade-option-loading'/);
  assert.match(gradeOption, /loading=\{isLoading\.value\}/);
  assert.match(gradeOption, /aria-busy=\{isLoading\.value\}/);
  assert.match(gradeOption, /<Button\s+[^>]*loading=\{isLoading\.value\}/);

  assert.match(trendChart, /data-testid="trend-chart-loading"/);
  assert.match(trendChart, /:loading="isLoading"/);
  assert.match(trendChart, /size="mini"/);
  assert.match(trendChart, /:z-index="10"/);

  assert.match(grokTable, /data-testid='grok-table-loading'/);
  assert.match(grokTable, /loading=\{props\.loading\}/);

  assert.match(grokSlider, /data-testid='grok-slider-loading'/);
  assert.match(grokSlider, /loading=\{props\.loading\}/);
});
