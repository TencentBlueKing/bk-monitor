/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import * as Vue from 'vue';
import { renderToString } from '@vue/server-renderer';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const createOperationSource = readFileSync(
  new URL('../src/features/collection/current/components/create-operation/index.tsx', import.meta.url),
  'utf8',
);
const manageRouterSource = readFileSync(
  new URL('../src/app/router/manage.ts', import.meta.url),
  'utf8',
);
const tableListSource = readFileSync(
  new URL('../src/features/collection/current/components/list-main/table-list/table-list-v2.tsx', import.meta.url),
  'utf8',
);

test('collection create wizard keeps only StepClassify eager and lazy-loads heavy steps with immediate skeleton', () => {
  assert.match(createOperationSource, /import StepClassify from '\.\/step1-classify'/);
  assert.doesNotMatch(createOperationSource, /import StepConfiguration from '\.\/step2-configuration'/);
  assert.doesNotMatch(createOperationSource, /import StepBkDataCollection from '\.\/step2-bk-data-collection'/);
  assert.doesNotMatch(createOperationSource, /import StepCustomReport from '\.\/step2-custom-report'/);
  assert.doesNotMatch(createOperationSource, /import StepClean from '\.\/step3-clean'/);
  assert.doesNotMatch(createOperationSource, /import StepStorage from '\.\/step4-storage'/);
  assert.doesNotMatch(createOperationSource, /import V2MaskingOperation from '\.\.\/masking-operation\/index'/);
  assert.doesNotMatch(createOperationSource, /import CollectIssuedSlider from '\.\.\/business-comp\/step3\/collect-issued-slider'/);

  assert.match(createOperationSource, /loadingComponent: CollectionStepFormSkeleton/);
  assert.match(createOperationSource, /delay: 0/);
  assert.match(createOperationSource, /hasOpenedIssuedSlider\.value \|\| showCollectIssuedSlider\.value/);
  assert.match(createOperationSource, /preloadCreateStepByType/);
});

test('collection create route mounts immediate route skeleton and list button preloads create view', () => {
  assert.match(manageRouterSource, /CollectionCreateRouteSkeleton/);
  assert.match(manageRouterSource, /loadingComponent: CollectionCreateRouteSkeleton/);
  assert.match(manageRouterSource, /delay: 0/);
  assert.match(tableListSource, /preloadCollectionCreateView/);
});

test('route and step skeletons render accessible loading placeholders without errors', async () => {
  const { CollectionCreateRouteSkeleton, CollectionStepFormSkeleton } = loadTypeScript(
    new URL('../src/shared/ui/loading/route-view-skeleton.tsx', import.meta.url),
    {
      vue: Vue,
      './route-view-skeleton.scss': {},
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  );

  const routeHtml = await renderToString(Vue.createSSRApp(CollectionCreateRouteSkeleton));
  assert.match(routeHtml, /data-testid="collection-create-route-skeleton"/);
  assert.match(routeHtml, /role="status"/);

  const stepHtml = await renderToString(Vue.createSSRApp(CollectionStepFormSkeleton));
  assert.match(stepHtml, /data-testid="collection-step-form-skeleton"/);
  assert.match(stepHtml, /role="status"/);
});
