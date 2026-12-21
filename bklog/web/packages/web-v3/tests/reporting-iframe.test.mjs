/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';
test('subscription iframe retains V2 development/production URL and follows Pinia business changes', () => {
  const originalWindow = globalThis.window,
    originalMode = process.env.NODE_ENV,
    originalHost = process.env.devHost;
  globalThis.window = { MONITOR_URL: 'https://monitor.fixture.invalid' };
  process.env.devHost = 'appdev.fixture.invalid';
  try {
    const store = Vue.reactive({ state: { bkBizId: 900001 } });
    const component = loadTypeScript(
      new URL('../src/features/reporting/index.tsx', import.meta.url),
      {
        vue: Vue,
        '@/shared/composables/use-store': { __esModule: true, default: () => store },
      },
      { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
    ).default;
    for (const mode of ['development', 'production']) {
      process.env.NODE_ENV = mode;
      store.state.bkBizId = 900001;
      const render = component.setup();
      const iframe = () => render().children[0];
      const host = mode === 'development' ? 'http://appdev.fixture.invalid:7001' : 'https://monitor.fixture.invalid';
      assert.equal(iframe().props.src, host + '/?bizId=900001&needMenu=false#/trace/report');
      store.state.bkBizId = 5000141;
      assert.equal(iframe().props.src, host + '/?bizId=5000141&needMenu=false#/trace/report');
      assert.equal(iframe().props.style, 'width: 100%;height: calc(100vh - 106px);border: none;');
    }
  } finally {
    if (originalWindow === undefined) delete globalThis.window;
    else globalThis.window = originalWindow;
    if (originalMode === undefined) delete process.env.NODE_ENV;
    else process.env.NODE_ENV = originalMode;
    if (originalHost === undefined) delete process.env.devHost;
    else process.env.devHost = originalHost;
  }
});
