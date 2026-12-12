const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

function load(file, mocks, window, document) {
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    fileName: file,
    compilerOptions: { jsx: ts.JsxEmit.React, jsxFactory: 'create', module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, experimentalDecorators: true },
  }).outputText;
  const exports = {};
  new Function('exports', 'require', 'window', 'document', 'create', code)(exports, id => {
    assert.ok(id in mocks, id);
    return mocks[id];
  }, window, document, mocks.vue?.h);
  return exports;
}

const flush = () => new Promise(resolve => setImmediate(resolve));
function bridge() {
  const calls = [];
  const instance = { diagnoseAlert: () => calls.push('diagnose'), setEntryEnabled() {} };
  const deps = {
    '../../store/modules/ai-whale': { default: { enableAiAssistant: true } },
    '../../store/store': { default: { watch() {} } },
    './types': {}, './ai-whale-bridge.scss': {},
    '@blueking/apm-vue3-for-vue2/index.css': {},
    '@blueking/apm-vue3-for-vue2/ai-whale': { mountAiWhale: () => (calls.push('mount'), instance) },
  };
  const window = { requestIdleCallback() {} };
  const document = { body: { appendChild() {} }, createElement: () => ({}) };
  const api = load('monitor-pc/components/ai-whale/ai-whale-bridge.ts', deps, window, document);
  return { ...api, calls, handle: window.__MONITOR_AI_WHALE__, store: deps['../../store/modules/ai-whale'].default };
}

test('宿主关闭时旧句柄不能加载小鲸或发起诊断', async () => {
  const { handle, calls } = bridge();
  handle.diagnoseAlert({ alarmId: 'a', bizId: 1 });
  await flush();
  assert.deepEqual(calls, []);
});

test('模块加载期间关闭开关会取消待执行的诊断，重新启用后可发送', async () => {
  const { handle, calls, setAiWhaleEntryEnabled } = bridge();
  setAiWhaleEntryEnabled(true);
  handle.diagnoseAlert({ alarmId: 'a', bizId: 1 });
  setAiWhaleEntryEnabled(false);
  await flush();
  assert.ok(!calls.includes('diagnose'));
  setAiWhaleEntryEnabled(true);
  handle.diagnoseAlert({ alarmId: 'b', bizId: 2 });
  await flush();
  assert.deepEqual(calls.filter(call => call === 'diagnose'), ['diagnose']);
});

test('Vuex 名单已关闭但旧入口仍可见时，拒绝所有打开和发送操作', async () => {
  const { handle, calls, setAiWhaleEntryEnabled, store } = bridge();
  setAiWhaleEntryEnabled(true);
  store.enableAiAssistant = false;
  handle.sendMessage('hello');
  handle.sendShortcut({});
  handle.open();
  handle.toggle();
  handle.dock({ alarmId: 'a', bizId: 1 });
  handle.diagnoseAlert({ alarmId: 'a', bizId: 1 });
  await flush();
  assert.deepEqual(calls, []);
});

test('宿主主动通知跨 Vue 版本的详情页更新按钮，卸载后停止通知', () => {
  const { handle, setAiWhaleEntryEnabled } = bridge();
  const states = [];
  const stop = handle.subscribeEntryEnabled(enabled => states.push(enabled));
  setAiWhaleEntryEnabled(true);
  setAiWhaleEntryEnabled(false);
  stop();
  setAiWhaleEntryEnabled(true);
  assert.deepEqual(states, [false, true, false]);
});

function access(window, listGlobalConfig) {
  return load('monitor-common/utils/ai-whale-access.ts', { 'monitor-api/modules/model': { listGlobalConfig } }, window);
}

function config(lists) {
  return async ({ key }) => key in lists ? [{ key, value: JSON.stringify(lists[key]) }] : [];
}

function standalone(window, api, mount = () => { throw new Error('unexpected mount'); }) {
  const document = {
    body: { appendChild(el) { el.isConnected = true; } },
    createElement: () => ({ isConnected: false, remove() { this.isConnected = false; } }),
  };
  return load('trace/components/ai-whale/handle.ts', {
    'monitor-common/utils/ai-whale-access': api, './mount-ai-whale': { mountAiWhale: mount },
  }, window, document);
}

function watchEntry(handle) {
  const states = [];
  const stop = handle.subscribeAiWhaleEntryEnabled(enabled => states.push(enabled));
  return { states, stop };
}

test('独立详情在开关为空、false 或未知值时关闭，无名单请求也不挂载', async () => {
  for (const flag of [false, 'false', '', undefined, 'enabled', 1]) {
    const window = { enable_ai_assistant: flag, cc_biz_id: 2 };
    const api = access(window, assert.fail);
    const handle = standalone(window, api);
    const { states } = watchEntry(handle);
    assert.equal(await handle.getAiWhale(), null);
    assert.deepEqual(states, [false]);
  }
});

test('主站与独立详情的准入接受布尔或字符串 true，名单匹配或两份都空时开放', async () => {
  for (const [flag, lists, allowed] of [
    [true, { AI_BIZ_LIST: ['2'], AI_USER_LIST: ['other'] }, true],
    ['true', { AI_BIZ_LIST: [3], AI_USER_LIST: ['viewer'] }, true],
    ['true', { AI_BIZ_LIST: [3], AI_USER_LIST: ['other'] }, false],
    [true, { AI_BIZ_LIST: [], AI_USER_LIST: [] }, true],
    ['true', {}, true],
  ]) {
    const window = { enable_ai_assistant: flag, cc_biz_id: 2, user_name: 'viewer' };
    const api = access(window, config(lists));
    const instance = { unmount() {} };
    const handle = standalone(window, api, () => instance);
    const { states } = watchEntry(handle);
    assert.deepEqual(states, [false]);
    assert.equal(await handle.getAiWhale(), allowed ? instance : null);
    assert.deepEqual(states, allowed ? [false, true] : [false]);
  }
});

test('名单查询失败或数据损坏时关闭且可重试，空业务不查名单', async () => {
  for (const invalid of [new Error('lookup failed'), null, {}, [{ key: 'AI_USER_LIST', value: '{}' }]]) {
    const window = { enable_ai_assistant: 'true', cc_biz_id: 2 };
    let fail = true;
    const api = access(window, async () => {
      if (fail && invalid instanceof Error) throw invalid;
      return fail ? invalid : [];
    });
    const context = api.getAiWhaleAccessContext(2);
    assert.equal(await api.resolveAiWhaleAccess(context), false);
    fail = false;
    assert.equal(await api.resolveAiWhaleAccess(context), true);
    for (const invalidBiz of ['', null, -1, '02x', 0]) {
      assert.equal(api.getAiWhaleAccessContext(invalidBiz), null);
    }
  }
});

test('独立详情名单返回前切换空间或卸载时不显示旧入口，不挂载旧空间实例', async () => {
  for (const unmount of [false, true]) {
    const window = { enable_ai_assistant: true, cc_biz_id: 2 };
    let resolve;
    const pending = new Promise(done => { resolve = done; });
    const api = access(window, () => pending);
    const handle = standalone(window, api);
    const { states, stop } = watchEntry(handle);
    if (unmount) stop();
    const result = unmount ? null : handle.getAiWhale();
    if (!unmount) window.cc_biz_id = 3;
    resolve([]);
    assert.equal(await result, null);
    await flush();
    assert.deepEqual(states, [false]);
  }
});

test('Vuex 在切空间时立即停止使用旧结果，慢请求无法重新打开已切走空间的入口', async () => {
  const window = { enable_ai_assistant: true, username: 'viewer' };
  const getters = { bizId: 2 };
  let resolve;
  const pending = new Promise(done => { resolve = done; });
  const api = access(window, async ({ bk_biz_id }) => bk_biz_id === 2 ? pending : []);
  const Store = load('monitor-pc/store/modules/ai-whale.ts', {
    'vuex-module-decorators': { VuexModule: class {}, Action() {}, Mutation() {}, Module: () => () => {}, getModule: store => store },
    'monitor-common/utils/ai-whale-access': api, '../store': { default: { getters } },
  }, window).default;
  const store = new Store();
  store.context = { rootGetters: getters, commit: (key, value) => store[key](value) };
  const previous = store.setEnableAiAssistantAction();
  getters.bizId = 3;
  await store.setEnableAiAssistantAction();
  assert.equal(store.enableAiAssistant, true);
  resolve([]);
  await previous;
  assert.equal(store.enableAiAssistant, true);
  getters.bizId = 4;
  assert.equal(store.enableAiAssistant, false);
  window.enable_ai_assistant = 'false';
  await store.setEnableAiAssistantAction();
  assert.equal(store.enableAiAssistant, false);
});

test('缺少宿主句柄的微前端不会退回独立挂载', async () => {
  const window = { __POWERED_BY_BK_WEWEB__: true, enable_ai_assistant: true, cc_biz_id: 2 };
  const handle = standalone(window, access(window, assert.fail));
  const { states } = watchEntry(handle);
  assert.equal(await handle.getAiWhale(), null);
  assert.deepEqual(states, [false]);
});

test('详情诊断等待占位组件停靠，关闭还原浮窗，加载中关闭不发送', async () => {
  const vue = require(require.resolve('vue', { paths: [path.resolve(__dirname, '../src/trace')] }));
  const dir = 'trace/pages/alarm-center/alarm-detail/components/diagnostic-analysis/';
  const renderer = vue.createRenderer({
    createElement: () => ({}), createComment: () => ({}), insert() {}, remove() {}, patchProp() {},
    setElementText() {}, parentNode: () => null, nextSibling: () => null,
  });
  for (const mode of ['wide', 'narrow', 'cancel', 'failed']) {
    const actions = [];
    let visible = false;
    const handle = {
      registerSidebar: () => ({ unregister() {} }),
      dock() {
        actions.push('dock');
        const previous = visible;
        return { undock() { visible = previous; } };
      },
      diagnoseAlert() { actions.push('diagnose'); visible = true; },
    };
    let resolveWhale;
    const pending = new Promise(resolve => { resolveWhale = resolve; });
    const store = { alarmId: vue.ref('sample'), bizId: vue.ref(7) };
    const deps = {
      vue,
      pinia: { storeToRefs: value => value },
      'vue-i18n': { useI18n: () => ({ t: key => key }) },
      './diagnostic-analysis.scss': {},
      '@/components/ai-whale/handle': {
        getAiWhale: async () => handle,
        getExistingAiWhale: () => Promise.resolve(handle),
        subscribeAiWhaleEntryEnabled(notify) { notify(true); },
      },
      '@/store/modules/alarm-center-detail': { useAlarmCenterDetailStore: () => store },
    };
    const { useAiWhaleSidebar } = load(dir + 'use-ai-whale-sidebar.ts', deps, {
      matchMedia: () => ({ matches: mode !== 'narrow' }),
    });
    const Panel = load(dir + 'diagnostic-analysis.tsx', {
      ...deps, '@/components/ai-whale/handle': { getAiWhale: () => pending },
    }).default;
    let sidebar;
    const app = renderer.createApp({
      setup() {
        sidebar = useAiWhaleSidebar(true);
        return () => sidebar.docked.value && vue.h(Panel, {
          onClose: sidebar.closeSidebar, onDocked: sidebar.onDocked,
        });
      },
    });
    app.mount({});
    await flush();
    const diagnosis = sidebar.diagnose();
    await flush();
    assert.deepEqual(actions, mode === 'narrow' ? ['diagnose'] : []);
    if (mode === 'cancel') app.unmount();
    resolveWhale(mode === 'failed' ? null : handle);
    await diagnosis;
    if (mode === 'cancel' || mode === 'failed') assert.deepEqual(actions, []);
    if (mode === 'wide') assert.deepEqual(actions, ['dock', 'diagnose']);
    if (mode !== 'cancel') app.unmount();
    assert.equal(visible, mode === 'narrow');
  }
});
