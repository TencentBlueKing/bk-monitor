/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import test from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { createMemoryHistory, createRouter } from 'vue-router';
import { mkdtempSync, mkdirSync, readFileSync, writeFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createRequire } from 'node:module';
import { build } from 'esbuild';
import { compileTemplate, parse } from '@vue/compiler-sfc';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { isTDesignVueModule, transformTDesignVueSource, tdesignVueCompatVitePlugin, tdesignVueCompatEsbuildPlugin } from '../tools/tdesign-vue-compat.mjs';
const root = new URL('../', import.meta.url).pathname;
const { preserveVue3ComponentModel } = loadTypeScript(new URL('../src/platform/compat/vue3-component-model.ts', import.meta.url));

test('migrated templates compile identically with or without Vue 2 template compatibility', () => {
  const files = [
    'collection/access/components/step-add/config-log-set-edit-item.vue',
    'collection/access/components/step-add/match-label-item.vue',
    'collection/access/components/step-add/monaco-editor.vue',
    'collection/access/field-table.vue',
    'index-sets/components/index-set/create/index.vue',
    'index-sets/log-collection/collection-item/manage-collection/components/container-base.vue',
    'retrieval/workbench/condition-comp/select-date.vue',
    'retrieval/workbench/setting-modal/log-cluster.vue',
  ];
  for (const featurePath of files) {
    const filename = `src/features/${featurePath}`;
    const { descriptor, errors } = parse(readFileSync(new URL(`../${filename}`, import.meta.url), 'utf8'), { filename });
    assert.deepEqual(errors, [], filename);
    assert.ok(descriptor.template, filename);
    const compile = MODE => compileTemplate({
      source: descriptor.template.content,
      filename,
      id: 'template-compat',
      compilerOptions: {
        isCustomElement: tag => tag === 'bk-user-display-name',
        compatConfig: { MODE, COMPILER_V_BIND_SYNC: false, COMPILER_V_ON_NATIVE: false },
      },
    });
    const compat = compile(2);
    const standard = compile(3);
    assert.deepEqual(compat.errors, [], filename);
    assert.deepEqual(standard.errors, [], filename);
    assert.ok(compat.code === standard.code, `${filename} still relies on Vue 2 template compilation`);
  }
});

test('TDesign facade preserves component identity, model/render modes, slots and setup exposure', () => {
  const facade = loadTypeScript(new URL('../src/platform/compat/tdesign/native-vue-runtime.ts', import.meta.url), {
    '../vue-runtime.mjs': Vue, '../vue3-component-model': { preserveVue3ComponentModel },
  });
  const exposed = {}, slots = { default: () => ['synthetic'] };
  const options = { name: 'SyntheticInput', compatConfig: { customFlag: true },
    setup(props, context) { context.expose(exposed); return () => context.slots.default(); } };
  const component = facade.defineComponent(options);
  assert.equal(component, options);
  assert.deepEqual(component.compatConfig, { customFlag: true, MODE: 3, COMPONENT_V_MODEL: false, RENDER_FUNCTION: false });
  let actual;
  const render = component.setup({}, { slots, expose: value => { actual = value; } });
  assert.equal(actual, exposed);
  assert.deepEqual(render(), ['synthetic']);
  assert.equal(facade.h, Vue.h);
});

test('production transform and development optimizer only redirect TDesign modules', () => {
  const source = `import { defineComponent } from 'vue'; export default defineComponent({});`;
  const plugin = tdesignVueCompatVitePlugin(root);
  const id = '/synthetic/node_modules/tdesign-vue-next/es/input/input.mjs';
  assert.equal(isTDesignVueModule(id), true);
  assert.equal(isTDesignVueModule(id.replaceAll('/', '\\')), true);
  assert.equal(isTDesignVueModule('/synthetic/src/input.ts'), false);
  assert.equal(plugin.transform(source, '/synthetic/src/input.ts'), undefined);
  assert.equal(plugin.transform(source, id).code, transformTDesignVueSource(source, root));
  assert.match(plugin.transform(source, id).code, /tdesign\/native-vue-runtime\.ts/);
  assert.equal(transformTDesignVueSource(source, root).includes("from 'vue'"), false);
});

test('unused public TDesign components remain tree-shakeable while lazy imports retain native metadata', async () => {
  const dir = mkdtempSync(join(tmpdir(), 'bklog-entry-compat-'));
  try {
    const library = join(dir, 'node_modules/tdesign-vue-next');
    mkdirSync(join(library, 'es'), { recursive: true });
    writeFileSync(join(library, 'package.json'), JSON.stringify({ name: 'tdesign-vue-next', type: 'module', module: './es/index.js', sideEffects: false }));
    writeFileSync(join(library, 'es/index.js'), `export { default as Used } from './used.js'; export { default as Unused } from './unused.js';`);
    writeFileSync(join(library, 'es/used.js'), `import { defineComponent } from 'vue'; export default defineComponent({ name: 'SYNTHETIC_USED_COMPONENT' });`);
    writeFileSync(join(library, 'es/unused.js'), `import { defineComponent } from 'vue'; export default defineComponent({ name: 'SYNTHETIC_UNUSED_COMPONENT' });`);
    writeFileSync(join(dir, 'lazy.js'), `export { Used } from 'tdesign-vue-next';`);
    writeFileSync(join(dir, 'entry.js'), `export async function load() { return (await import('./lazy.js')).Used; }`);
    const result = await build({ entryPoints: [join(dir, 'entry.js')], bundle: true, platform: 'node', format: 'cjs', write: false,
      plugins: [tdesignVueCompatEsbuildPlugin(root)], logLevel: 'silent' });
    const code = result.outputFiles[0].text;
    assert.doesNotMatch(code, /SYNTHETIC_UNUSED_COMPONENT/);
    assert.match(code, /SYNTHETIC_USED_COMPONENT/);
    const file = join(dir, 'bundle.cjs');
    writeFileSync(file, code);
    const component = await createRequire(import.meta.url)(file).load();
    assert.equal(component.compatConfig.MODE, 3);
    assert.equal(component.compatConfig.COMPONENT_V_MODEL, false);
    assert.equal(component.compatConfig.RENDER_FUNCTION, false);
  } finally { rmSync(dir, { recursive: true, force: true }); }
});

const rumModule = sdk => loadTypeScript(new URL('../src/platform/observability/open-telemetry.ts', import.meta.url), {
  '@blueking/rum-web': sdk,
});
const withWindow = async (value, run) => {
  const previous = globalThis.window;
  globalThis.window = value;
  try { await run(); } finally {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  }
};

test('disabled and Monitor RUM do not load or construct the optional SDK', async () => {
  for (const state of [
    undefined,
    { BKLOG_RUM_ENABLED: 'false', BKLOG_RUM_ENDPOINT: 'https://synthetic.invalid' },
    { BKLOG_RUM: { enabled: false, endpoint: 'https://synthetic.invalid' } },
    { BKLOG_RUM: { enabled: true, endpoint: '' } },
    { BKLOG_RUM: { enabled: true, endpoint: ' /v1/rum/ ' } },
    { __IS_MONITOR_COMPONENT__: true, BKLOG_RUM: { enabled: true, endpoint: 'https://synthetic.invalid' } },
  ]) await withWindow(state, async () => {
    const sdk = { get BkRumWeb() { throw Error('SDK must stay unloaded'); } };
    assert.equal(await rumModule(sdk).initOpenTelemetry(), undefined);
  });
});

test('enabled RUM initializes once and retries failed imports', async () => {
  await withWindow({ BKLOG_RUM: { enabled: true, endpoint: 'https://synthetic.invalid' } }, async () => {
    let loads = 0, constructions = 0;
    class FakeSdk { constructor() { constructions++; } }
    const sdk = { get BkRumWeb() { loads++; if (loads === 1) throw Error('synthetic import failure'); return FakeSdk; } };
    const rum = rumModule(sdk);
    await assert.rejects(rum.initOpenTelemetry(), /synthetic import failure/);
    const [first, second] = await Promise.all([rum.initOpenTelemetry(), rum.initOpenTelemetry()]);
    assert.equal(first, second);
    assert.equal(await rum.initOpenTelemetry(), first);
    assert.equal(constructions, 1);
    assert.equal(loads, 2);
  });
});

test('the installed RUM SDK normalizes the endpoint and applies privacy and request hooks', async () => {
  const { BkRumWeb, resolveConfig } = await import('@blueking/rum-web');
  await withWindow({ BKLOG_RUM_ENABLED: 'true', BKLOG_RUM_ENDPOINT: ' https://synthetic.invalid/v1/rum/ ',
    BKLOG_RUM_TOKEN: 'synthetic-only', VERSION: 'test',
    location: { href: 'https://app.invalid/#/retrieve/1', origin: 'https://app.invalid' } }, async () => {
    let options;
    const rum = rumModule({ BkRumWeb: class { constructor(value) { options = value; } } });
    await rum.initOpenTelemetry();
    assert.equal(options.transport.endpoint, 'https://synthetic.invalid');
    assert.equal(options.transport.token, 'synthetic-only');
    assert.deepEqual(options.application, { name: 'bk-log', environment: process.env.NODE_ENV, version: 'test' });
    const config = resolveConfig(options);
    assert.equal(config.transport.endpoint, 'https://synthetic.invalid/v1/rum');
    assert.equal(config.view.tracking, 'auto');
    assert.equal(config.hooks.getViewUrlTemplate('/#!/retrieve/1?foo=bar'), '/retrieve/:id');
    assert.equal(config.hooks.getViewUrlTemplate('/#/share/synthetic'), '/share/:linkId');
    assert.equal(config.hooks.getRequestUrlTemplate('/api/share/synthetic/?foo=bar'), '/api/share/:linkId/');
    for (const path of ['/api/share/create_or_update_token/', '/api/share/get_share_params/']) {
      assert.equal(options.tracking.request.getUrlTemplate(path), undefined);
      assert.equal(config.hooks.getRequestUrlTemplate(path), path);
    }
    assert.equal(config.hooks.getRequestUrlTemplate('/api/1'), '/api/:id');
    assert.equal(config.hooks.redactUrl('https://a:b@app.invalid/share/synthetic/1?token=synthetic#abc'), 'https://app.invalid/share/***/:id');
    assert.equal(config.hooks.redactUrl('/api/abcdef0123456789/?foo=bar'), 'https://app.invalid/api/:id/');
    assert.equal(config.hooks.redactUrl('http://['), '');
    const attributes = Object.freeze({ 'error.message': 'x?token=a&bk_ticket=b', 'exception.stacktrace': 'y?access_token=c z', count: 1 });
    const cleaned = config.hooks.redactAttributes(attributes);
    assert.deepEqual(cleaned, { 'error.message': 'x?token=***&bk_ticket=***', 'exception.stacktrace': 'y?access_token=*** z', count: 1 });
    assert.deepEqual(config.hooks.redactAttributes(cleaned), cleaned);
    assert.equal(options.tracking.request.allowedTracingUrls[0]('https://app.invalid/api'), true);
    assert.equal(options.tracking.request.allowedTracingUrls[0]('/api'), true);
    assert.equal(options.tracking.request.allowedTracingUrls[0]('https://other.invalid/api'), false);
    assert.equal(options.tracking.request.allowedTracingUrls[0]('http://['), false);
    assert.deepEqual(options.tracking.request.excludedUrls, ['log_extract/tasks/polling/']);
    assert.deepEqual(options.tracking.view.excludedActivityUrls, ['log_extract/tasks/polling/', '/notice/announcements']);
    assert.equal(options.tracking.blankScreen.rootSelector, '.log-search-container');
    assert.deepEqual(options.tracking.blankScreen.ignoreSelectors, ['.bklog-bootstrap-loading', '.skeleton-table']);
    assert.equal(options.tracking.longTask, true);
    const offline = new BkRumWeb({ ...options, enabled: false, autoStart: false });
    assert.equal(offline.isViewActive(), false);
    await offline.shutdown();
  });
});

test('unmount or disabling RUM during the import cannot resurrect a stale instance', async () => {
  await withWindow({ BKLOG_RUM: { enabled: true, endpoint: 'https://synthetic.invalid' } }, async () => {
    let constructions = 0;
    const rum = rumModule({ BkRumWeb: class { constructor() { constructions++; } } });
    const disabled = rum.initOpenTelemetry();
    window.BKLOG_RUM.enabled = false;
    assert.equal(await disabled, undefined);
    window.BKLOG_RUM.enabled = true;
    const stale = rum.initOpenTelemetry();
    const shutdown = rum.shutdownOpenTelemetry();
    const current = rum.initOpenTelemetry();
    await shutdown;
    assert.equal(await stale, undefined);
    assert.equal(await current, rum.bkOTInstance);
    assert.equal(constructions, 1);
  });
});

test('Vue 3 RUM uses Router 4 templates without navigation and restores the app error handler on unmount', async () => {
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/', redirect: () => ({ name: 'retrieve' }) },
    { path: '/retrieve/:indexId?', name: 'retrieve', component: {} },
    { path: '/share/:linkId?', component: {} },
    { path: '/:pathMatch(.*)*', component: {} },
  ] });
  const location = { href: 'https://app.invalid/', origin: 'https://app.invalid' };
  await withWindow({ location, BKLOG_RUM: { enabled: true, endpoint: 'https://synthetic.invalid' } }, async () => {
    const reports = [], handled = [], users = [];
    let sampled = true, active = true, stopped = 0;
    const rum = rumModule({ BkRumWeb: class {
      isSampled() { return sampled; }
      isViewActive() { return active; }
      reportError(...args) { reports.push(args); throw Error('synthetic failure'); }
      setUser(user) { users.push(user); throw Error('synthetic failure'); }
      async shutdown() { stopped++; throw Error('synthetic failure'); }
    } });
    await rum.initOpenTelemetry();
    rum.setRumUser({ id: 'synthetic', name: 'ignored' });
    assert.deepEqual(users, [{ id: 'synthetic' }]);
    const renderer = Vue.createRenderer({ createComment: () => ({}), insert() {}, remove() {} });
    const error = Error('synthetic');
    const child = { name: 'Child', mounted() { throw error; }, render: () => null };
    const app = renderer.createApp({ name: 'Root', render: () => Vue.h(child) });
    const previous = (...args) => handled.push(args);
    app.config.errorHandler = previous;
    rum.attachRumApp(app, router);
    rum.attachRumApp(app, router);
    assert.equal(rum.getUrlTemplate('/'), '/retrieve/:indexId?');
    assert.equal(rum.getUrlTemplate('/#/retrieve/1'), '/retrieve/:indexId?');
    assert.equal(rum.getUrlTemplate('/share/synthetic'), '/share/:linkId?');
    assert.equal(rum.getUrlTemplate('/unknown/1'), '/unknown/:id');
    assert.equal(router.currentRoute.value.matched.length, 0);
    app.mount({});
    assert.equal(handled.length, 1);
    assert.equal(handled[0][0], error);
    assert.deepEqual(reports, [[error, {
      attributes: { 'error.framework': 'vue', 'vue.info': handled[0][2] },
      componentStack: '<Child> <- <Root>',
    }]]);
    sampled = false;
    app.config.errorHandler(error, null, 'render');
    sampled = true;
    active = false;
    app.config.errorHandler(error, null, 'render');
    assert.equal(handled.length, 3);
    assert.equal(reports.length, 1);
    app.unmount();
    assert.equal(stopped, 1);
    assert.equal(app.config.errorHandler, previous);
    assert.equal(rum.bkOTInstance, undefined);
    assert.equal(rum.getUrlTemplate('/retrieve/1'), '/retrieve/:id');
  });
});

test('bootstrap waits for enabled instrumentation before APIs, while SDK failure does not strand the loading shell', async () => {
  const { readFileSync } = await import('node:fs');
  const source = readFileSync(new URL('../src/app/bootstrap/start.js', import.meta.url), 'utf8');
  const block = source.slice(source.indexOf('const startApplication ='), source.indexOf("if (process.env.NODE_ENV === 'development') {\n  ServicesInstance.meta.getEnvConstant()"));
  let ready;
  const pending = new Promise(resolve => { ready = resolve; }), events = [];
  const fixture = new Function('initOpenTelemetry', 'mountedVueInstance', 'console', block + '\nreturn startApplication;');
  const start = fixture(() => pending.then(() => events.push('sdk')), () => events.push('api'), { warn() {} });
  const run = start();
  assert.deepEqual(events, []);
  ready(); await run;
  assert.deepEqual(events, ['sdk', 'api']);
  let mounted = 0, warned = 0;
  const failure = fixture(async () => { throw Error('synthetic network failure'); }, () => mounted++, { warn: () => warned++ });
  await failure();
  assert.equal(mounted, 1); assert.equal(warned, 1);
});
