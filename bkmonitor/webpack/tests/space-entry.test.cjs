const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const source = path.resolve(__dirname, '../src');
const compiled = new Map();
const flush = () => new Promise(resolve => setImmediate(resolve));

function load(file, globals, dependencies) {
  if (!compiled.has(file)) {
    compiled.set(file, ts.transpileModule(fs.readFileSync(path.join(source, file), 'utf8'), {
      fileName: file,
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, experimentalDecorators: true,
        jsx: ts.JsxEmit.React, jsxFactory: 'h' },
    }).outputText);
  }
  const exports = {};
  new Function('require', 'exports', ...Object.keys(globals), compiled.get(file))(
    id => dependencies[id] || {}, exports, ...Object.values(globals)
  );
  return exports;
}

const pendingPath = 'components/aidev-permission-pending/aidev-permission-pending';
const pendingModule = load('monitor-pc/' + pendingPath + '.tsx', {}, {
  'vue-property-decorator': require('vue-property-decorator'), 'vue-tsx-support': require('vue-tsx-support'),
});

const space = id => ({ bk_biz_id: id, space_name: String(id), space_uid: 'space__' + id });
const basic = (id, access = 'allowed') => ({
  SPACE_LIST_STATE: 'deferred', SPACE_ACCESS: access, BK_BIZ_ID: id,
  SPACE_LIST: access === 'allowed' ? [space(id)] : [],
});

function setup({ url = '?bizId=17#/settings', recent, build, token, child, response = basic(17) } = {}) {
  const location = new URL(url, 'https://example.test/');
  const window = Object.assign(new EventTarget(), {
    location, site_url: '/', i18n: { t: key => key }, __BK_WEWEB_DATA__: { token, $baseStore: child },
  });
  const requests = [], states = [], mounts = [], messages = [];
  const root = { isConnected: true, replaceChildren(...children) { this.children = children; } };
  const vue2Root = { isConnected: true };
  const globals = {
    window, location, history: { replaceState(_state, _title, href) { location.href = href; } },
    localStorage: { getItem: () => recent, setItem() {} },
    process: { env: { defaultBizId: build } },
    document: { body: { querySelector: () => null }, getElementById: () => root,
      createElement: tagName => ({
        tagName, children: [], setAttribute(name, value) { this[name] = value; },
        append(...nodes) { this.children.push(...nodes); },
      }) },
  };
  const { getUrlParam } = load('monitor-common/utils/utils.js', globals, {});
  const features = load('monitor-common/utils/global-feature-map.ts', globals, { './utils': { getUrlParam } });
  const utils = load('monitor-common/utils/index.ts', globals, { './constant': { LOCAL_BIZ_STORE_KEY: 'recent' }, './utils': { getUrlParam } });
  const fetch = name => (params, config) => new Promise((resolve, reject) => {
    requests.push({ name, params, config, resolve, reject });
    if (name === 'basic' && response !== null) resolve(typeof response === 'function' ? response(params) : response);
  });
  const entry = load('monitor-common/utils/space-entry.ts', globals, {
    './index': utils, './utils': { getUrlParam }, 'monitor-api/modules/model': { enhancedContext: fetch('basic') },
    'monitor-api/modules/commons': { listSpaces: fetch('directory') },
    'monitor-api/utils/index': { bkMessage: e => messages.push(e.message) },
  });
  const store = { commit: (_type, data) => states.push(data) };
  const pinia = {};
  const vue3 = { config: {}, use() { return this; }, mount() { mounts.push('app'); }, unmount() {} };
  class Vue {
    static config = {};
    constructor(config) {
      if (config?.el) {
        this.$el = vue2Root;
        mounts.push(config.router ? 'app' : config.render(component => component));
      }
    }
    $destroy() {}
  }
  const deps = {
    vue: { default: Vue, createApp: () => vue3 }, 'monitor-api/api': { default: { model: { enhancedContext: fetch('extra') } } },
    'monitor-api/axios/axios': { default: { defaults: {} } }, 'monitor-api/utils/index': { setVue() {} },
    'monitor-common/service-worker/service-worker': { immediateRegister() {} },
    'monitor-common/utils': { ...utils, getUrlParam }, 'monitor-common/utils/space-entry': entry,
    'monitor-common/utils/global-feature-map': features,
    './store/store': { default: store }, './store/modules/app': { useAppStore: () => pinia },
    './store/modules/authority': { useAuthorityStore: () => ({}) }, './router/router': { default: {} },
    './rum-web': { initRumWeb() {} }, 'monitor-common/utils/iframe-bridge': { initIframeBroadcast() {} },
    './i18n/dayjs': { updateTimezone() {} },
    './common/user-display-name': { userDisplayNameConfigure() {} },
    'monitor-pc/common/user-display-name': { userDisplayNameConfigure() {} },
  };
  function mount(shell) {
    if (shell === 'monitor-pc') deps['./router/router'] = { default: createRouter() };
    const pendingImport = (shell === 'monitor-pc' ? './' : 'monitor-pc/') + pendingPath;
    load(shell + '/index.ts', globals, { ...deps, [pendingImport]: pendingModule });
  }
  function start(data) {
    window.space_list = utils.mergeSpaceList(data.SPACE_LIST);
    window.bk_biz_id = window.cc_biz_id = data.BK_BIZ_ID;
    window.space_access = data.SPACE_ACCESS;
    window.space_list_state = data.SPACE_LIST_STATE;
    return entry.initializeSpaceEntry(data);
  }
  function createRouter(Router = require('vue-router'), Vue = require('vue')) {
    const routeNames = ['share', 'event-center', 'settings', 'no-business', 'exception'];
    const routes = routeNames.map(name => ({ name, path: '/' + name }));
    routes.push({ name: 'alarm-center', path: '/trace/alarm-center' });
    const routeDeps = Object.fromEntries(['dashboard', 'data-retrieval', 'event', 'integrated', 'manager', 'others',
      'platform-setting', 'dashboard/email-subscriptions'].map(name => ['./' + name, { default: [] }]));
    const apmRoutes = load('monitor-pc/router/scenes/apm.ts', globals, {
      '../../common': load('monitor-pc/common/index.ts', globals, {}),
    });
    return load('monitor-pc/router/router.ts', globals, {
      ...deps, ...routeDeps, vue: { default: Vue }, 'vue-router': { default: Router },
      'monitor-common/utils/utils': { getUrlParam }, './home': { default: routes }, './scenes': apmRoutes,
      '../store/store': { default: { ...store, getters: { bizList: [] } } },
      '../store/modules/report-log': { default: { reportRouteLog() {} } },
      './router-config': { isInCommonRoute: () => false, getRouteRootName() {}, getRouteConfigById() {} },
    }).default;
  }
  return { window, location, root, vue2Root, entry, requests, states, mounts, messages, pinia, mount, start, createRouter };
}

test('paged Trace drops late known-space writes after its container detaches or the app unmounts', async () => {
  for (const teardown of ['detach', 'unmount']) {
    const h = setup({ response: null });
    h.start(basic(17));
    const host = { space_list_page_supported: true };
    const seen = [];
    const stop = h.entry.hydrateSpaceDirectory(rows => seen.push(rows), host, () => h.root.isConnected);
    assert.equal(h.requests.length, 0);
    const pending = h.entry.getSpaceSwitchAccess(18, '#/settings');
    if (teardown === 'detach') h.root.isConnected = false;
    else stop();
    h.requests[0].resolve(basic(18));
    await pending;
    assert.deepEqual(seen, []);
    assert.deepEqual(h.window.space_list.map(row => row.bk_biz_id), [17]);
  }
});

for (const shell of ['monitor-pc', 'trace', 'apm', 'fta-solutions']) {
  test(shell + ' mounts on a paged backend without fetching a directory', async () => {
    const h = setup({ response: { ...basic(17), SPACE_LIST_PAGE_SUPPORTED: true } });
    h.mount(shell);
    await flush();
    assert.deepEqual(h.mounts, ['app']);
    assert.deepEqual(h.requests.map(r => r.name), ['basic', 'extra']);
    assert.deepEqual(h.window.space_list.map(row => row.id), [17]);
  });

  test(shell + ' mounts with the admitted space, then fills the directory', async () => {
    const h = setup();
    h.mount(shell);
    assert.deepEqual(h.requests.map(r => r.name), ['basic']);
    assert.equal(h.requests[0].params.include_space_list, 0);
    assert.equal(h.requests[0].params.bk_biz_id, 17);
    await flush();
    assert.deepEqual(h.mounts, ['app']);
    assert.deepEqual(h.window.space_list.map(s => s.id), [17]);
    const directory = h.requests.find(r => r.name === 'directory');
    assert.deepEqual(directory.params, { show_all: false, show_detail: false });
    assert.equal(directory.config.needMessage, false);
    directory.resolve([space(18), space(17)]);
    await flush();
    assert.deepEqual((shell === 'trace' ? h.pinia.bizList : h.states.at(-1).bizList).map(s => s.id), [17, 18]);
  });
}

test('sentinels and cache are preferences, negative space IDs and UIDs are explicit', async () => {
  for (const [url, recent, build, explicit, preferred, uid] of [
    ['?bizId=-1#/', '-12', '7', undefined, -12], ['?bizId=0#/', 'bad', '7', undefined, 7],
    ['?bizId=-19#/', '12', '7', -19], ['?bizId=11&space_uid=a#/', '12', '7', undefined, undefined, 'a'],
  ]) {
    const h = setup({ url, recent, build });
    await h.entry.getBasicSpaceContext();
    const { params, config } = h.requests[0];
    assert.deepEqual([params.bk_biz_id, params.preferred_biz_id, params.space_uid], [explicit, preferred, uid]);
    assert.equal(config.needBiz, false);
  }
});

test('stale cache and user default cannot override the business admitted by basic', () => {
  const h = setup({ url: '?bizId=-1#/settings', recent: '99' });
  h.window.default_biz_id = 44;
  assert.equal(h.start(basic(-12)), -12);
  assert.equal(h.location.searchParams.get('bizId'), '-12');
  assert.equal(h.location.hash, '#/settings');
});

for (const shell of ['monitor-pc', 'trace', 'apm', 'fta-solutions']) {
  test(shell + ' redirects legacy implicit entries before mounting business-specific basic and extra', async () => {
    for (const [recent, build, expected] of [['18', '17', 18], [null, '18', 18], ['99', null, 17]]) {
      const response = ({ bk_biz_id = 17 }) => ({
        BK_BIZ_ID: bk_biz_id, SPACE_LIST: [space(17), space(18)], ENABLE_ISSUE_AI_ANALYSIS: bk_biz_id === 18,
      });
      const first = setup({ url: '#/settings', recent, build, response });
      first.mount(shell);
      await flush();
      assert.equal(first.requests[0].params.preferred_biz_id, Number(recent || build));
      assert.deepEqual(first.requests.map(r => r.name), ['basic']);
      assert.deepEqual(first.mounts, []);
      assert.equal(first.window.cc_biz_id, 17);
      assert.equal(first.location.searchParams.get('bizId'), String(expected));
      const landing = setup({ url: first.location.href, recent, build, response });
      landing.mount(shell);
      await flush();
      assert.deepEqual(landing.requests.map(r => [r.name, r.params.bk_biz_id]), [['basic', expected], ['extra', expected]]);
      assert.deepEqual(landing.mounts, ['app']);
      assert.equal(landing.window.bk_biz_id, expected);
      assert.equal(landing.window.cc_biz_id, expected);
      assert.equal(landing.window.enable_issue_ai_analysis, expected === 18);
      assert.deepEqual(landing.window.space_list.map(s => s.id), [17, 18]);
    }
  });
}

test('denial and no spaces use the no-business route, missing space and service failure remain distinguishable', () => {
  for (const [url, id, access] of [['?bizId=-12#/settings', -12, 'denied'], ['#/settings', -1, 'denied']]) {
    const h = setup({ url });
    assert.equal(h.start(basic(id, access)), id);
    assert.equal(h.location.hash, '#/no-business');
  }
  for (const [status, message] of [['not_found', '空间不存在'], ['error', '空间权限检查失败，请重试']]) {
    const h = setup({ url: '?space_uid=missing#/settings' });
    assert.equal(h.start(basic(-1, status)), false);
    const [icon, title, retry] = h.root.children[0].children[0].children;
    assert.equal(icon['aria-hidden'], 'true');
    assert.equal(title.role, 'alert');
    assert.equal(title.textContent, message);
    assert.equal(retry.tagName, 'button');
    assert.equal(retry.type, 'button');
    assert.equal(retry.textContent, '刷新页面');
    let reloaded = false;
    h.location.reload = () => { reloaded = true; };
    retry.onclick();
    assert.equal(reloaded, true);
    assert.equal(h.location.searchParams.get('space_uid'), 'missing');
  }
});

for (const [url, token] of [['?bizId=-12#/share/example'], ['?bizId=-12#/trace/alarm-center/detail/example'], ['?bizId=-12#/settings', 'sample']]) {
  test('public entry keeps its target ' + url, () => {
    const h = setup({ url, token });
    assert.equal(h.start(basic(-12, 'denied')), -12);
    assert.equal(h.location.pathname + h.location.search + h.location.hash, '/' + url);
    assert.equal(h.entry.isAidevPermissionPending(basic(-12, 'denied')), false);
  });
}

test('standalone FTA keeps a denied explicit target on the entry error screen', async () => {
  for (const url of ['?space_uid=space__18#/set-meal', '?bizId=18#/set-meal']) {
    const h = setup({ url, response: basic(18, 'denied') });
    h.mount('fta-solutions');
    await flush();
    assert.equal(h.root.children[0].children[0].children[1].textContent, '无业务或没有权限');
    assert.deepEqual(h.mounts, []);
    assert.deepEqual(h.requests.map(request => request.name), ['basic']);
    assert.equal(h.location.search + h.location.hash, url);
  }
});

test('standalone AIDev APM waits for a missing explicit target on either backend', async () => {
  for (const target of ['bizId=17', 'space_uid=space__17']) {
    for (const response of [basic(-1, 'not_found'), { SPACE_LIST: [space(18)] }]) {
      const url = '/apm/?from=aidev&needMenu=false&' + target + '#/service';
      const h = setup({ url, response });
      h.mount('apm');
      await flush();
      assert.deepEqual(h.mounts, [pendingModule.default]);
      assert.deepEqual(h.requests.map(r => r.name), ['basic']);
      assert.equal(h.location.pathname + h.location.search + h.location.hash, url);
    }
  }
});

test('authorized AIDev APM mounts on either backend and an ordinary APM link shows a missing-space error', async () => {
  for (const response of [basic(17), { BK_BIZ_ID: 17, SPACE_LIST: [space(17)] }]) {
    const h = setup({ url: '?from=aidev&bizId=17#/service', response });
    h.mount('apm');
    await flush();
    assert.deepEqual(h.mounts, ['app']);
  }
  const h = setup({ url: '?bizId=17#/service?from=aidev', response: basic(-1, 'not_found') });
  h.mount('apm');
  await flush();
  assert.deepEqual(h.mounts, []);
  assert.equal(h.root.children[0].children[0].children[1].textContent, '空间不存在');
  assert.deepEqual(h.requests.map(r => r.name), ['basic']);
});

test('AIDev only waits on private entries with a concrete target', () => {
  for (const [url, token] of [
    ['?from=aidev#/service'], ['?from=aidev&bizId=0#/service'], ['?from=aidev&bizId=-1#/service'],
    ['?from=aidev&bizId=17#/share/example'], ['?from=aidev&bizId=17#/trace/alarm-center/detail/example'],
    ['?from=aidev&bizId=17#/service', 'sample'],
  ]) {
    const h = setup({ url, token });
    h.window.source_app = 'apm';
    assert.equal(h.entry.isAidevPermissionPending(basic(-1, 'not_found')), false);
  }
});

for (const [shell, route] of [['monitor-pc', '/apm/service'], ['apm', '/service']]) {
  const uid = 'bksaas__demo-stag';
  for (const [target, requestedId, spaceUid] of [['bizId=2', 2], ['space_uid=' + uid, undefined, uid],
    ['space_uid=' + uid + '&bizId=2', undefined, uid]]) {
    test(shell + ' preserves the denied AIDev LLM session and retries ' + target + ' after reload', async () => {
      const id = spaceUid ? -12 : 2;
      const url = '?' + target + '&from=aidev&needMenu=false&parentOrigin=https%3A%2F%2Fparent.example#' + route
        + '?dashboardId=service-llm_session&sceneId=apm_service&sceneType=overview&filter-app_name=sample-app'
        + '&filter-service_name=sample-service&from=now-1h&to=now';
      const denied = setup({ url, response: basic(id, 'denied') });
      const original = new URL(denied.location);
      denied.mount(shell);
      await flush();
      assert.deepEqual(denied.mounts, [pendingModule.default]);
      assert.deepEqual(denied.requests.map(r => [r.name, r.params.bk_biz_id, r.params.space_uid]), [['basic', requestedId, spaceUid]]);
      assert.deepEqual(denied.states, []);
      assert.equal(denied.location.href, original.href);

      const response = { ...basic(id), SPACE_LIST_PAGE_SUPPORTED: true };
      if (spaceUid) response.SPACE_LIST[0].space_uid = spaceUid;
      const reload = setup({ url: denied.location.href, response });
      reload.mount(shell);
      await flush();
      assert.deepEqual(reload.mounts, ['app']);
      assert.deepEqual(reload.requests.map(r => [r.name, r.params.bk_biz_id, r.params.space_uid]), [
        ['basic', requestedId, spaceUid], ['extra', id, spaceUid],
      ]);
      if (spaceUid) original.searchParams.delete('bizId');
      assert.equal(reload.location.href, original.href);
    });
  }

  test(shell + ' keeps AIDev entry errors distinguishable from pending permission', async () => {
    const errors = [['error', '空间权限检查失败，请重试']];
    if (shell === 'monitor-pc') errors.push(['not_found', '空间不存在']);
    for (const [access, message] of errors) {
      const h = setup({ url: '?space_uid=missing&from=aidev#' + route, response: basic(-1, access) });
      h.mount(shell);
      await flush();
      assert.deepEqual(h.mounts, []);
      const title = h.root.children[0].children[0].children[1];
      assert.equal(title.role, 'alert');
      assert.equal(title.textContent, message);
      assert.deepEqual(h.requests.map(r => r.name), ['basic']);
    }
  });
}

test('AIDev monitor entry checks the explicit target on a legacy backend before any business redirect', async () => {
  for (const [target, path] of [['bizId=-12', '/apm/home'], ['space_uid=space__18&bizId=17', '/apm/application/add']]) {
    const url = '?' + target + '&from=aidev#' + path;
    const h = setup({ url, response: { BK_BIZ_ID: 17, SPACE_LIST: [space(17)] } });
    h.mount('monitor-pc');
    await flush();
    assert.deepEqual(h.mounts, [pendingModule.default]);
    assert.deepEqual(h.requests.map(r => r.name), ['basic']);
    assert.equal(h.location.search + h.location.hash, url);
  }
});

test('monitor only waits for AIDev APM links with an explicit denied target', async () => {
  for (const url of ['?bizId=17#/apm/service?from=aidev', '?bizId=17&from=other#/apm/home',
    '?bizId=17&from=aidev#/settings', '?bizId=17&from=aidev#/apm-other', '?from=aidev#/apm/service']) {
    const h = setup({ url, response: basic(17, 'denied') });
    h.mount('monitor-pc');
    await flush();
    assert.deepEqual(h.mounts, ['app'], url);
    assert.equal(h.location.hash, '#/no-business', url);
  }
});

test('AIDev monitor entry preserves public links and token admission', async () => {
  for (const [path, token] of [['/share/sample'], ['/trace/alarm-center/detail/sample'], ['/apm/home', 'sample']]) {
    const url = '?bizId=17&from=aidev#' + path;
    const h = setup({ url, token, response: basic(17, 'denied') });
    h.mount('monitor-pc');
    await flush();
    assert.deepEqual(h.mounts, ['app'], url);
    assert.equal(h.location.search + h.location.hash, url);
  }
});

test('APM child follows Vuex changes and detaches the subscription on unmount', () => {
  let notify, unmount, detached = false;
  const child = { getters: { bizList: [space(17)] }, watch(pick, callback) {
    notify = list => callback(pick({}, { bizList: list }));
    return () => { detached = true; };
  } };
  const h = setup({ child });
  h.window.__POWERED_BY_BK_WEWEB__ = true;
  h.window.rawWindow = { bk_biz_id: 17 };
  h.window.__BK_WEWEB_DATA__.setUnmountCallback = fn => { unmount = fn; };
  h.mount('apm');
  notify([space(17), space(18)]);
  assert.equal(h.states.at(-1).bizList.length, 2);
  unmount();
  assert.equal(detached, true);
  assert.deepEqual(h.requests, []);
});

for (const shell of ['monitor-pc', 'trace']) {
  test(shell + ' fills its store when a consumer retries the failed directory request', async () => {
    const h = setup();
    h.mount(shell);
    await flush();
    h.requests.find(r => r.name === 'directory').reject(new Error('unavailable'));
    await flush();
    assert.equal(h.window.space_list_state, 'deferred');
    assert.deepEqual(h.window.space_list.map(s => s.id), [17]);
    assert.deepEqual(h.messages, ['空间目录加载失败，请刷新页面重试']);
    const retry = h.window.loadSpaceDirectory();
    assert.deepEqual(h.requests.at(-1).params, { show_all: false, show_detail: false });
    h.requests.at(-1).resolve([space(17), space(18)]);
    const spaces = await retry;
    assert.equal(h.window.space_list_state, 'full');
    assert.deepEqual(spaces.map(s => s.id), [17, 18]);
    assert.deepEqual(shell === 'trace' ? h.pinia.bizList : h.states.at(-1).bizList, spaces);
  });
}

function mountDirectoryChild(host, shell = 'trace') {
  const child = setup();
  child.window.__POWERED_BY_BK_WEWEB__ = true;
  child.window.__BK_WEWEB_APP_KEY__ = shell;
  child.window.rawWindow = host.window;
  // bk-weweb forwards the sandbox's window event listeners to the raw window.
  child.window.addEventListener = host.window.addEventListener.bind(host.window);
  child.window.removeEventListener = host.window.removeEventListener.bind(host.window);
  child.window.space_list = child.pinia.bizList = host.window.space_list;
  child.window.space_list_state = host.window.space_list_state;
  if (shell === 'trace') child.window.__BK_WEWEB_DATA__.setUnmountCallback = callback => { child.unmount = callback; };
  child.mount(shell);
  return child;
}

for (const outcome of ['resolve', 'reject']) {
  test('unmounting Trace detaches only its own directory consumer before ' + outcome, async () => {
    const host = setup();
    host.mount('monitor-pc');
    await flush();
    const current = host.window.space_list;
    const departed = mountDirectoryChild(host);
    departed.unmount();
    const detached = mountDirectoryChild(host);
    detached.root.isConnected = false;
    const active = mountDirectoryChild(host);
    const directories = host.requests.filter(r => r.name === 'directory');
    assert.equal(directories.length, 1);
    if (outcome === 'resolve') directories[0].resolve([space(17), space(18)]);
    else directories[0].reject(new Error('unavailable'));
    await flush();
    for (const child of [departed, detached]) {
      assert.equal(child.window.space_list_state, 'deferred');
      assert.equal(child.window.space_list, current);
      assert.equal(child.pinia.bizList, current);
      assert.deepEqual(child.messages, []);
    }
    if (outcome === 'resolve') {
      assert.equal(active.window.space_list_state, 'full');
      assert.deepEqual(active.pinia.bizList.map(s => s.id), [17, 18]);
      assert.deepEqual(host.states.at(-1).bizList, active.pinia.bizList);
    } else {
      assert.deepEqual(host.messages, ['空间目录加载失败，请刷新页面重试']);
      assert.deepEqual(active.messages, []);
    }
  });
}

test('a host retry fills the host store and the still-mounted Trace consumers after a shared failure', async () => {
  const host = setup();
  host.mount('monitor-pc');
  await flush();
  const current = host.window.space_list;
  const active = mountDirectoryChild(host);
  const departed = mountDirectoryChild(host);
  const detached = mountDirectoryChild(host);
  host.requests.find(r => r.name === 'directory').reject(new Error('unavailable'));
  await flush();
  const retry = host.window.loadSpaceDirectory();
  departed.unmount();
  detached.root.isConnected = false;
  assert.equal(host.requests.filter(r => r.name === 'directory').length, 2);
  host.requests.at(-1).resolve([space(18), space(17)]);
  const spaces = await retry;
  assert.deepEqual(active.pinia.bizList, spaces);
  assert.equal(active.window.space_list_state, 'full');
  assert.deepEqual(host.states.at(-1).bizList, spaces);
  for (const child of [departed, detached]) {
    assert.equal(child.window.space_list_state, 'deferred');
    assert.equal(child.pinia.bizList, current);
    assert.deepEqual(child.messages, []);
  }
});

test('Trace accepts a successful directory promise from an older host', async () => {
  const host = setup();
  const current = [space(17)];
  const full = [...current, space(18)];
  host.window.space_list = current;
  host.window.space_list_state = 'deferred';
  host.window.loadSpaceDirectory = () => Promise.resolve(full);
  const trace = mountDirectoryChild(host);
  await flush();
  assert.deepEqual(trace.pinia.bizList, full);
  assert.equal(trace.window.space_list_state, 'full');
});

for (const outcome of ['success', 'retry']) {
  test('a detached FTA ignores a late directory ' + outcome + ' while the active FTA updates', async t => {
    const host = setup();
    host.mount('monitor-pc');
    await flush();
    const current = host.window.space_list;
    const departed = mountDirectoryChild(host, 'fta-solutions');
    const active = mountDirectoryChild(host, 'fta-solutions');
    // Vue2 replaces the mount placeholder with the rendered root.
    departed.root.isConnected = active.root.isConnected = false;
    departed.vue2Root.isConnected = false;
    const subscribe = t.mock.method(departed.window, 'addEventListener');
    const first = host.requests.find(r => r.name === 'directory');
    if (outcome === 'retry') {
      first.reject(new Error('unavailable'));
      await flush();
      assert.equal(subscribe.mock.callCount(), 0);
      assert.deepEqual(departed.messages, []);
      host.window.loadSpaceDirectory();
    }
    host.requests.filter(r => r.name === 'directory').at(-1).resolve([space(17), space(18)]);
    await flush();
    assert.equal(departed.window.space_list_state, 'deferred');
    assert.equal(departed.states.at(-1).bizList, current);
    assert.deepEqual(active.states.at(-1).bizList.map(s => s.id), [17, 18]);
    assert.deepEqual(host.states.at(-1).bizList, active.states.at(-1).bizList);
  });
}

for (const outcome of ['success', 'retry']) {
  test('embedded monitor-pc leaves its directory consumer before a late ' + outcome, async t => {
    const pc = setup();
    pc.window.__POWERED_BY_BK_WEWEB__ = true;
    pc.mount('monitor-pc');
    await flush();
    const current = pc.window.space_list;
    const active = mountDirectoryChild(pc);
    const subscribe = t.mock.method(pc.window, 'addEventListener');
    pc.vue2Root.isConnected = false;
    const first = pc.requests.find(r => r.name === 'directory');
    if (outcome === 'retry') {
      first.reject(new Error('unavailable'));
      await flush();
      assert.equal(subscribe.mock.callCount(), 0);
      assert.deepEqual(pc.messages, []);
      pc.window.loadSpaceDirectory();
    }
    pc.requests.filter(r => r.name === 'directory').at(-1).resolve([space(17), space(18)]);
    await flush();
    assert.equal(pc.states.at(-1).bizList, current);
    assert.deepEqual(active.pinia.bizList.map(s => s.id), [17, 18]);
  });
}

test('a business switch requests basic for the new target before committing it', async () => {
  const h = setup({ response: basic(18, 'denied') });
  h.start(basic(17));
  assert.equal(await h.entry.canSwitchSpace(17), true);
  assert.equal(h.requests.length, 0);
  assert.equal(await h.entry.canSwitchSpace(18), false);
  assert.equal(h.requests[0].params.bk_biz_id, 18);
  assert.equal(h.requests[0].params.context_type, 'basic');
  assert.equal(h.location.hash, '#/no-business');
});

test('Vue Router 3 redirects a denied public entry leaving for a protected page and retains the page on failure', async () => {
  const Router = require('vue-router');
  for (const status of ['denied', 'not_found', 'error', 'allowed']) {
    const h = setup({ url: '?bizId=17#/share', response: null });
    h.start(basic(17, 'denied'));
    const router = h.createRouter();
    await router.push('/share');
    const pending = router.push('/settings').catch(error => error);
    const request = h.requests.at(-1);
    assert.equal(request.params.bk_biz_id, 17);
    if (status === 'error') request.reject(new Error('unavailable'));
    else request.resolve(basic(17, status));
    const result = await pending;
    if (status === 'error') {
      assert.ok(Router.isNavigationFailure(result, Router.NavigationFailureType.aborted));
      assert.deepEqual(h.messages, ['空间权限检查失败，请重试']);
      assert.equal(router.currentRoute.name, 'share');
    } else if (status === 'allowed') {
      assert.equal(router.currentRoute.name, 'settings');
    } else {
      assert.ok(Router.isNavigationFailure(result, Router.NavigationFailureType.redirected));
      assert.equal(router.currentRoute.name, 'no-business');
    }
  }
});

test('Vue Router 3 discards a late admission when a newer public navigation finishes', async () => {
  const Router = require('vue-router');
  for (const status of ['denied', 'error', 'allowed']) {
    const h = setup({ url: '?bizId=17#/share', response: null });
    h.start(basic(17, 'denied'));
    const router = h.createRouter();
    await router.push('/share');
    const pending = router.push('/settings').catch(error => error);
    await router.push('/event-center');
    h.requests.at(-1).resolve(basic(17, status));
    assert.ok(Router.isNavigationFailure(await pending, Router.NavigationFailureType.cancelled));
    assert.equal(router.currentRoute.name, 'event-center');
    assert.deepEqual(h.messages, []);
  }
});

// Exercise Vue Router's installed HashHistory, including its native popstate listener.
function createHashRouter(h) {
  const entries = [h.location.href];
  const events = new EventTarget();
  let index = 0;
  h.window.navigator = { userAgent: 'test' };
  h.window.addEventListener = events.addEventListener.bind(events);
  h.window.removeEventListener = events.removeEventListener.bind(events);
  h.window.history = {
    get length() { return entries.length; },
    pushState(_state, _title, href) {
      h.location.href = href;
      entries.splice(++index, Infinity, h.location.href);
    },
    replaceState(_state, _title, href) {
      h.location.href = href;
      entries[index] = h.location.href;
    },
    go(offset) {
      if (index + offset < 0 || index + offset >= entries.length) return;
      index += offset;
      h.location.href = entries[index];
      events.dispatchEvent(new Event('popstate'));
    },
  };
  const module = { exports: {} };
  const script = fs.readFileSync(require.resolve('vue-router'), 'utf8');
  new Function('window', 'document', 'module', 'exports', script)(
    h.window, { querySelector: () => null }, module, module.exports
  );
  const Vue = require('vue');
  const localVue = Object.assign(Vue.extend(), { config: Vue.config });
  const router = h.createRouter(module.exports, localVue);
  assert.equal(router.mode, 'hash');
  router.history.setupListeners();
  return router;
}

for (const [path, childQuery] of [
  ['/share?filter=critical', ''],
  ['/trace/alarm-center?filter=critical', ''],
  ['/trace/alarm-center', '?from=now-7d&to=now&filterMode=ui&currentPage=2&bizIds=%5B19%5D'],
]) {
  test('Back restores the complete public URL after denied navigation from ' + path + childQuery, async () => {
    const h = setup({ url: '?bizId=17#/event-center', response: basic(17, 'denied') });
    h.start(basic(17, 'denied'));
    const router = createHashRouter(h);
    await router.push(path);
    if (childQuery) {
      // Trace writes filters directly to browser history, without updating the host route.
      h.window.history.replaceState(null, '', h.location.href + childQuery);
      assert.equal(router.currentRoute.fullPath, path);
    }
    const original = h.location.href;
    const length = h.window.history.length;
    await router.push('/settings').catch(() => {});
    assert.equal(router.currentRoute.name, 'no-business');
    assert.equal(h.window.history.length, length + 1);
    router.back();
    await flush();
    assert.equal(h.location.href, original);
    assert.equal(router.currentRoute.fullPath, path + childQuery);
  });
}

test('denial replaces a protected source instead of leaving a Back loop', async () => {
  const h = setup({ url: '?bizId=17#/event-center', response: basic(18, 'denied') });
  h.start(basic(17));
  const router = createHashRouter(h);
  await router.push('/event-center?filter=older');
  await router.push('/settings?tab=old');
  const url = new URL(h.location.href);
  url.searchParams.set('bizId', '18');
  h.window.history.replaceState(null, '', url.href);
  const length = h.window.history.length;
  await router.push('/settings?tab=new').catch(() => {});
  assert.equal(router.currentRoute.name, 'no-business');
  assert.equal(h.window.history.length, length);
  router.back();
  await flush();
  assert.equal(router.currentRoute.fullPath, '/event-center?filter=older');
});

test('Back onto a now-denied target replaces that entry and preserves forward history', async () => {
  const h = setup({ url: '?bizId=17#/event-center', response: basic(17, 'denied') });
  h.start(basic(17));
  const router = createHashRouter(h);
  await router.push('/event-center?filter=older');
  await router.push('/settings');
  await router.push('/share?filter=current');
  h.start(basic(17, 'denied'));
  const length = h.window.history.length;
  router.back();
  await flush();
  assert.equal(router.currentRoute.name, 'no-business');
  assert.equal(h.window.history.length, length);
  router.back();
  await flush();
  assert.equal(router.currentRoute.fullPath, '/event-center?filter=older');
  router.forward();
  await flush();
  router.forward();
  await flush();
  assert.equal(router.currentRoute.fullPath, '/share?filter=current');
});

test('a space UID and a conflicting business ID always use the space UID and preserve the route', () => {
  for (const data of [basic(17), { BK_BIZ_ID: 17, SPACE_LIST: [space(17), space(18)] }]) {
    const h = setup({ url: '/monitor/?space_uid=space__17&bizId=18&lang=en#/settings' });
    assert.equal(h.start(data), 17);
    assert.equal(h.location.pathname, '/monitor/');
    assert.equal(h.location.hash, '#/settings');
    assert.equal(h.location.searchParams.get('lang'), 'en');
    assert.equal(h.location.searchParams.get('space_uid'), 'space__17');
    assert.equal(h.location.searchParams.get('bizId'), null);
  }
});

function selectorMethods(vue3) {
  const file = vue3 ? 'trace/components/space-select/space-selector.tsx' : 'monitor-pc/components/space-select/space-select.tsx';
  const ast = ts.createSourceFile(file, fs.readFileSync(path.join(source, file), 'utf8'), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const methods = {};
  function visit(node) {
    if ((ts.isMethodDeclaration(node) || ts.isFunctionDeclaration(node)) && node.body) {
      methods[node.name.getText(ast)] = node.body.getText(ast);
    }
    if (ts.isCallExpression(node) && node.expression.getText(ast) === 'onUnmounted') {
      methods.destroyed = node.arguments[0].body.getText(ast);
    }
    ts.forEachChild(node, visit);
  }
  visit(ast);
  return methods;
}

for (const vue3 of [false, true]) {
  const methods = selectorMethods(vue3);
  const variant = vue3 ? 'Vue3' : 'Vue2';
  function legacySelector(extraProps = {}) {
    const sample = (id, name, type = 'bkcc') => ({
      ...space(id), id, space_name: name, space_type_id: type, type_name: type, space_id: String(id),
    });
    const rows = [sample(17, 'current'), sample(18, 'target one'), sample(19, 'other'), sample(20, 'target two', 'bkci')];
    const env = {
      window: { space_list_state: 'deferred' }, props: { spaceList: rows.slice(0, 1), value: [18, 19], multiple: true, ...extraProps },
      defaultRadioList: [], specialIds: [-1, -2], authorityBizId: -1, ETagsType: { BKCC: 'bkcc' }, SPACE_TYPE_MAP: { default: { light: {} } },
      t: key => key, triggerRef() {}, scrollHighlightIntoView() {}, isSameSpaceId: (a, b) => a === b,
      remote: null, pagination: { current: 1, limit: 20, data: [] },
    };
    const state = { isOpen: false, localValue: [], localSpaceList: [], localCurrentSpace: 17, searchValue: '',
      searchTypeId: '', valueStr: '', valueStrList: [], isErr: false, spaceTypeIdList: [], highlightId: null };
    const vm = { ...env, ...env.props, ...state, $t: env.t, $tc: env.t };
    for (const [key, value] of Object.entries(state)) env[key] = { value };
    const names = { initLocalSpaceList: '', getSpaceList: 'spaceList', getLocalValue: '', handleWatchValue: vue3 ? 'val' : 'v',
      selectOption: 'item, v', sortSpaceList: '', refreshLocalPage: '', applyLocalSearch: 'value',
      handleSearchChange: 'value', setPaginationData: 'isInit = false', resetHighlight: 'preferCurrent' };
    const functions = Object.entries(names).filter(([name]) => methods[name]).map(([name, args]) =>
      'function ' + name + '(' + args + ') ' + methods[name]);
    const code = ts.transpileModule(functions.join('\n'), { compilerOptions: { target: ts.ScriptTarget.ES2022 } }).outputText;
    const bound = new Function(...Object.keys(env), code + '\nreturn {' +
      Object.keys(names).filter(name => methods[name]).join(', ') + '}')(...Object.values(env));
    Object.assign(vm, bound);
    const set = (key, value) => { vm[key] = value; env[key].value = value; };
    const get = key => vue3 ? env[key].value : vm[key];
    vm.initLocalSpaceList();
    set('isOpen', true);
    function toggle(id, checked) {
      const item = get('localSpaceList').find(row => row.id === id);
      vm.selectOption(item, checked);
      vm.getLocalValue();
    }
    function hydrate() {
      env.window.space_list_state = 'full';
      vm.spaceList = env.props.spaceList = rows;
      vm.initLocalSpaceList();
    }
    return { vm, set, get, toggle, hydrate };
  }

  test(variant + ' keeps unloaded selections when toggling a visible business before hydration', () => {
    const s = legacySelector();
    s.toggle(17, true);
    assert.deepEqual([...s.get('localValue')].sort(), [17, 18, 19]);
    s.toggle(17, false);
    s.hydrate();
    assert.deepEqual(s.get('localValue'), [18, 19]);
    assert.deepEqual(s.get('localSpaceList').filter(row => row.isCheck).map(row => row.id).sort(), [18, 19]);
  });

  test(variant + ' restores both search constraints and keyboard highlight when the directory arrives', () => {
    const s = legacySelector();
    s.set('searchValue', 'target');
    s.set('searchTypeId', 'bkcc');
    s.hydrate();
    assert.deepEqual(s.vm.pagination.data.map(row => row.id), [18]);
    assert.equal(s.get('highlightId'), 18);
  });

  test(variant + ' retains exclusive virtual options and single selection before hydration', () => {
    const s = legacySelector({ needAuthorityOption: true });
    s.toggle(-1, true);
    assert.deepEqual(s.get('localValue'), [-1]);
    s.toggle(17, true);
    assert.deepEqual(s.get('localValue'), [17]);
    const single = legacySelector({ multiple: false });
    single.toggle(17, true);
    assert.deepEqual(single.get('localValue'), [17]);
  });

  test((vue3 ? 'Vue3' : 'Vue2') + ' directory hydration preserves edits in an open selector', () => {
    const spaces = [space(17), space(18)];
    const selected = [];
    const write = value => selected.push([...value]);
    const globals = {
      props: { value: [17], spaceList: spaces }, localValue: { value: [18] }, isOpen: { value: true },
      localSpaceList: { value: [] }, getSpaceList: list => [...list], handleWatchValue: write, refreshLocalPage() {},
      window: { space_list_state: 'full' },
    };
    const body = ts.transpileModule('function init() ' + methods.initLocalSpaceList, {
      compilerOptions: { target: ts.ScriptTarget.ES2022 },
    }).outputText;
    const run = new Function(...Object.keys(globals), body + '\nreturn init;')(...Object.values(globals));
    run.call({ ...globals, spaceList: spaces, value: [17], localValue: [18], isOpen: true });
    assert.deepEqual(selected, [[18]]);
  });

  test((vue3 ? 'Vue3' : 'Vue2') + ' only commits the selection from the latest closed popup', async () => {
    for (const interrupted of ['reopen', 'unmount']) {
      for (const status of ['allowed', 'denied', 'error']) {
        const h = setup({ response: null });
        h.start(basic(17));
        const emitted = [], updated = [];
        const emit = (_event, value) => emitted.push(value);
        const props = { currentSpace: 17, value: [17], isAutoSelectCurrentSpace: true };
        const noop = () => {};
        const list = { value: [] }, current = { value: 17 };
        const route = { fullPath: '/settings' };
        const history = { replaceState(_state, _title, href) { h.location.href = new URL(href, h.location.href).href; } };
        const vars = {
          props, emit, specialIds: [], canSwitchSpace: h.entry.canSwitchSpace, needCurSpace: { value: true },
          selectRef: {}, localValue: { value: [18] }, localSpaceList: list, localCurrentSpace: current, isOpen: { value: false },
          searchValue: {}, searchTypeId: {}, highlightId: {}, setTimeout: noop, useTippy: () => ({ hide: noop }),
          unbindKeyboard: noop, bindKeyboard: noop, sortSpaceList: noop, setPaginationData: noop, resetHighlight: noop,
          triggerRef: noop, route, history, window: h.window, appStore: { set bizId(id) { updated.push(id); } },
        };
        const ctx = { ...vars, ...props, selectionSession: 0, $bkPopover: () => ({}), localSpaceList: [],
          localCurrentSpace: 17, localValue: [18], isOpen: false, needCurSpace: true, $emit: emit,
          $store: { commit: (_mutation, id) => updated.push(id) }, $route: route };
        const code = `let selectionSession = 0, popInstance, controller;
          function isSameSpaceId(a, b) ${methods.isSameSpaceId}
          function open() ${methods.handleMousedown}
          async function close() ${methods.handlePopoverHidden}
          function unmount() ${methods.destroyed}
          function resetCurBiz(curSpace) ${methods.resetCurBiz}
          return { open, close, unmount, resetCurBiz };`;
        const controls = new Function(...Object.keys(vars), ts.transpile(code, { target: ts.ScriptTarget.ES2022 }))(...Object.values(vars));
        ctx.resetCurBiz = controls.resetCurBiz;
        controls.open.call(ctx);
        const pending = controls.close.call(ctx);
        assert.equal(h.requests.at(-1).params.bk_biz_id, 18);
        if (interrupted === 'unmount') controls.unmount.call(ctx);
        else {
          controls.open.call(ctx);
          ctx.localValue = vars.localValue.value = [19];
        }
        h.requests.at(-1).resolve(basic(18, status));
        await pending;
        assert.deepEqual(updated, []);
        assert.deepEqual(emitted, []);
        assert.deepEqual(h.messages, []);
        assert.equal(h.location.searchParams.get('bizId'), '17');
        assert.equal(h.location.hash, '#/settings');
        if (interrupted === 'reopen') {
          const latest = controls.close.call(ctx);
          assert.equal(h.requests.at(-1).params.bk_biz_id, 19);
          // A late directory update can reinitialize the closed popover from its props.
          ctx.localValue = vars.localValue.value = [17];
          h.requests.at(-1).resolve(basic(19));
          await latest;
          assert.deepEqual(updated, [19]);
          assert.equal(h.location.searchParams.get('bizId'), '19');
          assert.deepEqual(emitted, [[19]]);
        }
      }
    }
  });
}
