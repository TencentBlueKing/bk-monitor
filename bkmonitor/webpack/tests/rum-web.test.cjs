const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const test = require('node:test');
const ts = require('typescript');

const projectRoot = path.resolve(__dirname, '..');
const configFile = path.join(projectRoot, 'src/monitor-pc/rum-web.ts');
const appRequire = createRequire(configFile);
const Vue = appRequire('vue');
const Vuex = appRequire('vuex');
const VueRouter = appRequire('vue-router');
const { resolveConfig } = appRequire('@blueking/rum-web');
Vue.use(Vuex);
Vue.use(VueRouter);

const configCode = ts.transpileModule(fs.readFileSync(configFile, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function harness(t, options = {}) {
  const calls = { actions: [], events: [], console: [], updates: [] };
  const oldHandler = Vue.config.errorHandler;
  Vue.config.errorHandler = options.errorHandler;
  const owner = {
    rum: { enabled: true, endpoint: 'https://rum.example.com' },
    location: { origin: 'https://monitor.example.com', href: 'https://monitor.example.com/?bizId=1#/trace/rum' },
    username: 'test-user', footer_version: 'test-version', bk_tenant_id: 'test-tenant',
    console: { error: (...args) => calls.console.push(args) },
    ...options.window,
  };
  const store = new Vuex.Store({
    state: {
      bizId: '',
      bizIdMap: new Map([
        [1, { space_uid: 'bkcc__1', space_type_id: 'bkcc' }],
        [2, { space_uid: 'bkci__2', space_type_id: 'bkci' }],
      ]),
    },
    getters: { bizId: state => state.bizId, bizIdMap: state => state.bizIdMap },
    mutations: {
      'app/SET_BIZ_ID': (state, id) => { state.bizId = id; },
      'app/SET_APP_STATE': (state, data) => Object.assign(state, data),
      unrelated: () => {},
    },
  });
  const router = new VueRouter({ mode: 'abstract', routes: [
    { path: '/trace/rum', component: {} },
    { path: '/rum/:appName', component: {}, children: [{ path: 'details', component: {} }] },
    { path: '/share/:token', component: {} },
  ] });
  class RumSpy {
    constructor(config) { this.config = resolveConfig(config); }
    reportAction(event) { calls.actions.push(event); }
    reportCustomEvent(event) { calls.events.push(event); }
    isViewActive() { return true; }
  }
  const module = { exports: {} };
  new Function('require', 'module', 'exports', 'window', 'URL', 'process', configCode)(
    name => {
      if (name === '@blueking/rum-web') return { BkRumWeb: RumSpy };
      if (name === 'vue') return { default: Vue };
      throw new Error(`Unexpected dependency: ${name}`);
    }, module, module.exports, owner, URL, { env: { NODE_ENV: 'test' } }
  );
  const instance = module.exports.initRumWeb(router, store, options.apiBaseUrl);
  const plugin = instance?.config.extensions.plugins[0];
  const start = () => plugin?.init({
    setRuntimeAttributes(attributes) {
      calls.updates.push(attributes);
    },
  });
  const stop = () => plugin?.shutdown();
  t.after(() => { stop(); Vue.config.errorHandler = oldHandler; });
  return { calls, owner, store, router, instance, start, stop, exports: module.exports };
}

test('SDK disabled or missing endpoint installs no integration', t => {
  const h = harness(t, { window: { rum: { enabled: false, endpoint: 'https://rum.example.com' } } });
  assert.equal(h.instance, undefined);
  h.owner.rum = { enabled: true };
  assert.equal(h.exports.initRumWeb(h.router, h.store), undefined);
  h.store.commit('app/SET_BIZ_ID', 1);
  assert.equal(h.calls.updates.length, 0);
});

test('PC bootstrap supplies the deployment version before the SDK starts', t => {
  const { pcBuildVariates } = require('../webpack/utils');
  assert.match(pcBuildVariates, /window\.footer_version\s*=\s*[^\n]*\bFOOTER_VERSION\b/);
  const h = harness(t);
  assert.equal(h.instance.config.resourceAttributes['service.version'], h.owner.footer_version);
});

test('PC 启动模板保留平台自身的上报地址，业务应用上报地址缺省为空', () => {
  const { pcBuildVariates } = require('../webpack/utils');
  assert.match(pcBuildVariates, /^\s*endpoint:\s*[^\n]*\bBKAPP_RUM_ENDPOINT\b/m);
  assert.match(pcBuildVariates, /^\s*platform_endpoint:\s*[^\n]*context\.get\('BKAPP_RUM_PLATFORM_ENDPOINT', ''\) \| n,escapejs/m);
});

test('业务应用上报地址不启用或替换监控平台自身的上报地址', t => {
  const rum = { enabled: true, platform_endpoint: 'https://ingest.example.com' };
  const h = harness(t, { window: { rum } });
  assert.equal(h.instance, undefined);
  rum.endpoint = 'https://monitor.example.com';
  const instance = h.exports.initRumWeb(h.router, h.store);
  assert.equal(instance.config.transport.endpoint, 'https://monitor.example.com/v1/rum');
});

test('all requested collectors are enabled and tracing retains the actual API path', t => {
  const h = harness(t, { apiBaseUrl: 'https://api.example.com/monitor/' });
  const { tracking, view, transport, user } = h.instance.config;
  assert.equal(view.tracking, 'auto');
  assert.notEqual(tracking.error, false);
  assert.deepEqual(user, { id: 'test-user' });
  assert.equal(transport.endpoint, 'https://rum.example.com/v1/rum');
  assert.equal(tracking.cspViolation, true);
  assert.equal(tracking.websocket, true);
  assert.equal(tracking.device, undefined);
  assert.equal(tracking.longTask, true);
  assert.equal(tracking.blankScreen.rootSelector, '.bk-monitor .page-container');
  const allows = tracking.request.allowedTracingUrls;
  assert.equal(allows('/local-api'), true);
  assert.equal(allows('https://api.example.com/monitor'), true);
  assert.equal(allows('https://api.example.com/monitor/data?q=x'), true);
  assert.equal(allows('https://api.example.com/monitoring'), false);
  assert.equal(allows('https://monitor.example.com.invalid/'), false);
  assert.equal(allows('https://other.example/?next=https://monitor.example.com'), false);
  assert.equal(allows('https://[invalid'), false);
  assert.deepEqual(tracking.request.excludedUrls, tracking.view.excludedActivityUrls);
  assert.equal(h.exports.initRumWeb(h.router, h.store), h.instance);
});

test('relative API base resolves to the project origin', t => {
  const h = harness(t, { apiBaseUrl: '/api/monitor/' });
  const allows = h.instance.config.tracking.request.allowedTracingUrls;
  assert.equal(allows('/api/monitor/data'), true);
  assert.equal(allows('https://other.example/api/monitor/data'), false);
});

test('hash views use the matched route template for each supplied URL', t => {
  const h = harness(t);
  const { getViewUrlTemplate, getRequestUrlTemplate } = h.instance.config.hooks;
  assert.equal(getViewUrlTemplate('/app/?bizId=1#/rum/cart/details?tab=a'), '/rum/:appName/details');
  assert.equal(getViewUrlTemplate('/app/#/rum/checkout/details?tab=b'), '/rum/:appName/details');
  assert.equal(getViewUrlTemplate('/app/#!/share/example'), '/share/:token');
  assert.equal(getViewUrlTemplate('/share/example'), '/share/:token');
  assert.equal(getRequestUrlTemplate('/api/share/example/detail?q=1'), '/api/share/:token/detail');
  assert.equal(getRequestUrlTemplate('/api/users/123'), '/api/users/:id');
});

test('URL redaction keeps hash route queries and removes credentials, outer queries and anchors', t => {
  const h = harness(t);
  const redact = h.instance.config.hooks.redactUrl;
  assert.equal(
    redact('https://user:pass@monitor.example.com/app/?external=value#/trace/rum?internal=value#anchor'),
    'https://monitor.example.com/app/#/trace/rum?internal=value'
  );
  assert.equal(redact('/share/example?key=value#section'), 'https://monitor.example.com/share/***');
  assert.equal(redact('/app/#/share/example?key=value'), 'https://monitor.example.com/app/#/share/***?key=value');
  const query = '?tag=a+b&tag=a%20b&empty=&encoded=%23%2F%3F%26&next=/details?q=1';
  assert.equal(redact(`/app/#!/trace/rum${query}#section`), `https://monitor.example.com/app/#!/trace/rum${query}`);
  assert.equal(redact('/app/#!/trace/rum#anchor'), 'https://monitor.example.com/app/#!/trace/rum');
  assert.equal(redact('wss://socket.example.com/ws?key=value'), 'wss://socket.example.com/ws');
  assert.equal(redact(''), '');
  assert.equal(redact('https://[invalid'), '');
});

test('switch actions retain business IDs without adding business, space or tenant to runtime attributes', t => {
  const h = harness(t);
  h.start();
  h.store.commit('app/SET_APP_STATE', { bizId: 1 });
  assert.equal(h.calls.actions.length, 0);
  h.store.commit('app/SET_BIZ_ID', 2);
  h.store.commit('app/SET_BIZ_ID', 2);
  h.store.commit('unrelated');
  h.stop();
  h.store.commit('app/SET_BIZ_ID', 1);
  assert.deepEqual(h.calls.actions, [
    { name: 'switch_business', attributes: { 'bk.previous_biz_id': 1, 'bk.target_biz_id': 2 } },
  ]);
  for (const update of h.calls.updates) {
    for (const key of ['bk.biz_id', 'bk.space_uid', 'bk.tenant_id']) {
      assert.equal(Object.hasOwn(update, key), false, key);
    }
  }
});

test('Vue errors report a custom failure with the component stack and preserve the original handler', t => {
  const forwarded = [];
  const original = (...args) => forwarded.push(args);
  const h = harness(t, { errorHandler: original });
  h.start();
  const error = new Error('render failure');
  const parent = new Vue({ name: 'Root' });
  const child = new Vue({ name: 'Chart', parent });
  Vue.config.errorHandler(error, child, 'render');
  assert.deepEqual(h.calls.events, [{
    name: 'vue_error', error,
    attributes: { 'error.framework': 'vue', 'vue.info': 'render', 'vue.component_stack': 'Chart\nRoot' },
  }]);
  assert.deepEqual(forwarded, [[error, child, 'render']]);
  h.stop();
  assert.equal(Vue.config.errorHandler, original);
});

test('default Vue error handler keeps local logging and shutdown preserves a newer handler', t => {
  const h = harness(t);
  h.start();
  const error = new Error('mounted failure');
  Vue.config.errorHandler(error, null, 'mounted');
  assert.equal(h.calls.events.length, 1);
  assert.deepEqual(h.calls.console, [[error]]);
  const replacement = () => {};
  Vue.config.errorHandler = replacement;
  h.stop();
  assert.equal(Vue.config.errorHandler, replacement);
});

test('app ready waits for navigation and Vue tick, then reports once across collection restart', async t => {
  const h = harness(t);
  h.start();
  assert.equal(h.calls.events.length, 0);
  await h.router.push('/trace/rum');
  await Vue.nextTick();
  assert.deepEqual(h.calls.events, [{ name: 'app_ready' }]);
  h.stop();
  h.start();
  await Vue.nextTick();
  assert.equal(h.calls.events.length, 1);
  h.store.commit('app/SET_APP_STATE', { bizId: 1 });
  h.store.commit('app/SET_BIZ_ID', 2);
  assert.equal(h.calls.actions.length, 1);
});

test('shutdown before initial navigation does not report a stale readiness event', async t => {
  const h = harness(t);
  h.start();
  h.stop();
  await h.router.push('/trace/rum');
  await Vue.nextTick();
  assert.equal(h.calls.events.length, 0);
});

test('strategy success reports before navigation without changing the disabled-SDK flow', () => {
  const file = path.join(projectRoot, 'src/monitor-pc/pages/strategy-config/strategy-config-set.tsx');
  const ast = ts.createSourceFile(file, fs.readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const component = ast.statements.find(node => ts.isClassDeclaration(node));
  const method = component.members.find(node => ts.isMethodDeclaration(node) && node.name.getText(ast) === 'handleSave');
  const code = ts.transpileModule(`const page = { ${method.getText(ast)} }; return page.handleSave;`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  }).outputText;
  for (const name of ['strategy-config-edit', 'strategy-config-add', 'strategy-config-clone']) {
    const calls = [];
    const sdk = { reportAction: event => calls.push(event) };
    const save = new Function('rumWeb', code)(sdk);
    const page = { needCheck: true, $route: { name }, $router: { push: target => calls.push(target) } };
    save.call(page);
    assert.deepEqual(calls, [
      { name: 'strategy_save', attributes: { 'strategy.operation': name === 'strategy-config-edit' ? 'edit' : 'create' } },
      { name: 'strategy-config' },
    ]);
    assert.equal(page.needCheck, false);
  }
  const targets = [];
  const disabledSave = new Function('rumWeb', code)(undefined);
  const page = { needCheck: true, $router: { push: target => targets.push(target) } };
  disabledSave.call(page);
  assert.deepEqual(targets, [{ name: 'strategy-config' }]);
  assert.equal(page.needCheck, false);
});
