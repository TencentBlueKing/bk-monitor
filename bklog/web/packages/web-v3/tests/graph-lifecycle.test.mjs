/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const graph = new URL('../src/features/retrieval/workbench/search-result-panel/graph-analysis/', import.meta.url);

test('graph class registers native unmount and releases observers, scroll listeners and debounce tasks', (t) => {
  const file = new URL('index.tsx', graph),
    dependencies = {},
    effects = [];
  for (const [, id] of readFileSync(file, 'utf8').matchAll(/from ['"]([^'"]+)['"]/g)) dependencies[id] = {};
  const Component = Object.assign(() => (ctor) => ctor, { registerHooks: (hooks) => effects.push(['hooks', hooks]) });
  dependencies['vue-property-decorator'] = { Component, Watch: () => () => {} };
  dependencies['vue-tsx-support'] = { Component: class {} };
  dependencies['lodash-es'] = {
    debounce: (fn) => Object.assign(fn, { cancel: () => effects.push('debounce-cancel') }),
    throttle: (fn) => Object.assign(fn, { cancel: () => effects.push('throttle-cancel') }),
    isElement: (value) => Boolean(value),
    isEqual: (a, b) => a === b,
  };
  dependencies['./index.scss'] = {};
  dependencies['@/app/state/store.type.ts'] = { BK_LOG_STORAGE: {}, SEARCH_MODE_DIC: {} };
  const Class = loadTypeScript(file, dependencies, {
    experimentalDecorators: true,
    useDefineForClassFields: false,
    jsx: ts.JsxEmit.ReactJSX,
    jsxImportSource: 'vue',
  }).default;
  const model = new Class();
  const element = {
    removeEventListener: (name, handler) => effects.push(['remove', name, handler === model.throttleScrollCallback]),
  };
  model.$refs = { refGraphAnalysisBodyLeft: element };
  model.resizeObserver = {
    unobserve: (target) => effects.push(['unobserve', target === element]),
    disconnect: () => effects.push('disconnect'),
  };
  t.mock.method(globalThis, 'clearTimeout', (id) => effects.push(['clear-timeout', id]));
  model.chartParamsTimers.add(23);
  model.beforeUnmount();
  assert.deepEqual(effects, [
    ['hooks', ['beforeUnmount']],
    ['clear-timeout', 23],
    'debounce-cancel',
    'throttle-cancel',
    ['unobserve', true],
    'disconnect',
    ['remove', 'scroll', true],
  ]);
  assert.equal(model.resizeObserver, null);
  assert.equal(model.chartParamsTimers.size, 0);
});

test('chart disposal releases the ECharts instance on explicit mode switch and unmount', async () => {
  let mount, unmount;
  const effects = [];
  let count = 0;
  const useChart = loadTypeScript(new URL('chart/use-chart-render.tsx', graph), {
    vue: {
      ...Vue,
      onMounted: (fn) => {
        mount = fn;
      },
      onBeforeUnmount: (fn) => {
        unmount = fn;
      },
    },
    '@/shared/lib/util': { formatDate: (x) => x },
    echarts: {
      init: () => {
        count++;
        return { setOption: () => {}, dispose: () => effects.push('dispose') };
      },
    },
    './chart-config-def': { lineOrBarOptions: { tooltip: {} }, pieOptions: {} },
  }).default;
  const chart = useChart({ target: Vue.ref({ $el: {} }), type: 'line' });
  await mount();
  assert.equal(count, 1);
  assert.ok(chart.getChartInstance());
  chart.destroyInstance();
  assert.equal(chart.getChartInstance(), null);
  unmount();
  assert.deepEqual(effects, ['dispose']);
});

test('Doris completion cleanup does not remove a newer editor context', () => {
  let provider;
  const lang = loadTypeScript(new URL('sql-editor/lang.ts', graph), {
    'monaco-editor': {
      languages: {
        register: () => {},
        setMonarchTokensProvider: () => {},
        registerCompletionItemProvider: (_, value) => {
          provider = value;
        },
        CompletionItemKind: { Keyword: 1, Function: 2, Field: 3 },
        CompletionItemInsertTextRule: { InsertAsSnippet: 4 },
      },
    },
  });
  const old = lang.setDorisFields(() => [{ name: 'old_field', type: 'keyword', description: '' }]);
  const current = lang.setDorisFields(() => [{ name: 'new_field', type: 'keyword', description: '' }]);
  old();
  const model = { getWordUntilPosition: () => ({ startColumn: 1, endColumn: 2 }) };
  const position = { lineNumber: 1 };
  const labels = () => provider.provideCompletionItems(model, position).suggestions.map((item) => item.label);
  assert.ok(labels().includes('new_field'));
  assert.ok(!labels().includes('old_field'));
  current();
  assert.ok(!labels().includes('new_field'));
});

for (const close of ['destroy', 'unmount']) {
  test(`pending chart initialization cannot recreate an instance after ${close}`, async () => {
    let mount,
      unmount,
      created = 0;
    const useChart = loadTypeScript(new URL('chart/use-chart-render.tsx', graph), {
      vue: {
        ...Vue,
        onMounted: (fn) => {
          mount = fn;
        },
        onBeforeUnmount: (fn) => {
          unmount = fn;
        },
      },
      '@/shared/lib/util': { formatDate: (value) => value },
      echarts: {
        init() {
          created++;
          return { dispose() {} };
        },
      },
      './chart-config-def': { lineOrBarOptions: { tooltip: {} }, pieOptions: {} },
    }).default;
    const chart = useChart({ target: Vue.ref({ $el: {} }), type: 'line' });
    const pending = mount();
    if (close === 'destroy') chart.destroyInstance();
    else unmount();
    await pending;
    assert.equal(created, 0);
    assert.equal(chart.getChartInstance(), null);
  });
}

test('graph theme reads the chart DOM element and only patches visual options', async t => {
  const patches = [];
  let disposed = false;
  const instance = {
    clear() { patches.length = 0; },
    setOption(option) { patches.push(option); },
    dispose() { disposed = true; },
  };
  const setGlobal = (key, value) => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    });
  };

  let mount, unmount, notifyTheme;
  let disconnected = false;
  let dark = false;
  const element = {};
  const root = {};
  setGlobal('document', { documentElement: root });
  setGlobal('getComputedStyle', target => {
    assert.equal(target, element);
    return {
      getPropertyValue: token => {
        if (token === '--td-bg-color-container') return dark ? '#202020' : '#ffffff';
        return dark ? '#dddddd' : '#333333';
      },
    };
  });
  setGlobal('MutationObserver', class {
    constructor(callback) {
      notifyTheme = callback;
    }
    observe(target, options) {
      assert.equal(target, root);
      assert.deepEqual(options.attributeFilter, ['theme-mode']);
    }
    disconnect() {
      disconnected = true;
    }
  });

  const defaults = loadTypeScript(new URL('chart/chart-config-def.tsx', graph));
  const useChart = loadTypeScript(new URL('chart/use-chart-render.tsx', graph), {
    vue: {
      ...Vue,
      onMounted: fn => { mount = fn; },
      onBeforeUnmount: fn => { unmount = fn; },
    },
    '@/shared/lib/util': { formatDate: value => value },
    echarts: { init: () => instance },
    './chart-config-def': defaults,
  }).default;
  const chart = useChart({ target: Vue.shallowRef({ $el: element }), type: 'line' });
  await mount();
  chart.setChartOptions(['category'], ['count'], ['category'], {
    list: [{ category: 'Synthetic', count: 5 }],
  }, 'line');
  assert.ok(patches[0].series.length);
  assert.equal(patches.at(-1).tooltip.backgroundColor, '#ffffff');

  dark = true;
  notifyTheme();
  const themed = patches.at(-1);
  assert.equal(themed.tooltip.backgroundColor, '#202020');
  assert.equal(themed.xAxis.axisLabel.color, '#dddddd');
  assert.equal('series' in themed, false);
  assert.equal('selected' in themed.legend, false);

  unmount();
  assert.equal(disconnected, true);
  assert.equal(disposed, true);
});
