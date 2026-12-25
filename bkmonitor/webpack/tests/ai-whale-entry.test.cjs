const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

function load(file, mocks, window, document) {
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, experimentalDecorators: true },
  }).outputText;
  const exports = {};
  new Function('exports', 'require', 'window', 'document', code)(
    exports,
    id => {
      assert.ok(id in mocks, id);
      return mocks[id];
    },
    window,
    document
  );
  return exports;
}

const flush = () => new Promise(resolve => setImmediate(resolve));
function bridge(fetchRobotInfo = async () => ({ link: [] })) {
  const calls = [];
  let switchBiz;
  let preload;
  const getters = { bizId: 12 };
  let options;
  const instance = {
    diagnoseAlert: () => calls.push('diagnose'),
    setEntryEnabled() {},
    setAssistantLink: link => calls.push(['assistant', link]),
    reset: () => calls.push('reset'),
    updateAgentInfo: () => Promise.resolve({ agentName: '当前空间' }),
    setInputContent: text => calls.push(['draft', text]),
    setCiteText: text => calls.push(['cite', text]),
    focusInput: () => calls.push('focus'),
    open: settings => calls.push(['open', settings]),
    registerSelectionAction: action => {
      calls.push(['register', action.id]);
      return () => calls.push(['unregister', action.id]);
    },
  };
  const deps = {
    'monitor-api/modules/commons': { fetchRobotInfo },
    '../../store/modules/ai-whale': {
      default: {
        enableAiAssistant: true,
        setShowAIBlueking(visible) {
          this.showAIBlueking = visible;
        },
      },
    },
    '../../store/store': {
      default: {
        getters,
        watch(_get, callback) {
          switchBiz = callback;
        },
      },
    },
    './types': {},
    './ai-whale-bridge.scss': {},
    '@blueking/apm-vue3-for-vue2/index.css': {},
    '@blueking/apm-vue3-for-vue2/ai-whale': {
      mountAiWhale: (_el, config) => {
        options = config;
        calls.push('mount');
        return instance;
      },
    },
  };
  const window = {
    requestIdleCallback(callback) {
      preload = callback;
    },
  };
  const document = { body: { appendChild() {} }, createElement: () => ({}) };
  const api = load('monitor-pc/components/ai-whale/ai-whale-bridge.ts', deps, window, document);
  return {
    ...api,
    calls,
    handle: window.__MONITOR_AI_WHALE__,
    store: deps['../../store/modules/ai-whale'].default,
    preload: () => preload(),
    switchBiz: (bizId = 34) => {
      getters.bizId = bizId;
      switchBiz();
    },
    publish: event => options.onEvent(event),
    getOptions: () => options,
  };
}

test('主站空闲预加载不请求客服或预留旧入口空间，首次可见时才获取，重开和并发打开只查一次', async () => {
  const requests = [];
  const host = bridge((params, options) => new Promise(resolve => requests.push({ params, options, resolve })));
  assert.equal(host.handle.setAssistantLink, undefined);
  host.setAiWhaleEntryEnabled(true);
  host.preload();
  await flush();
  const options = host.getOptions();
  assert.equal(options.settings?.nimbusPosition, undefined);
  options.onVisibleChange(false);
  assert.equal(requests.length, 0);
  options.onVisibleChange(true);
  assert.equal(host.store.showAIBlueking, true);
  options.onVisibleChange(false);
  assert.equal(host.store.showAIBlueking, false);
  options.onVisibleChange(true);
  assert.equal(requests.length, 1);
  assert.deepEqual(requests[0].params, { bk_biz_id: 12 });
  assert.deepEqual(requests[0].options, { needMessage: false, reject403: true });
  requests[0].resolve({
    link: [
      { name: '蓝鲸助手', icon_name: 'icon-book', link: 'https://example.com/docs' },
      { name: 'Contact us', icon_name: 'icon-kefu', link: 'wxwork://message?uin=123456' },
    ],
  });
  await flush();
  assert.deepEqual(host.calls.at(-1), ['assistant', 'wxwork://message?uin=123456']);
  options.onVisibleChange(false);
  options.onVisibleChange(true);
  await flush();
  assert.equal(requests.length, 1);
});

test('切换业务时按需重新获取客服，迟到的旧请求不能覆盖当前链接，离开时清空链接', async () => {
  const requests = [];
  const host = bridge(({ bk_biz_id }) => new Promise(resolve => requests.push({ bk_biz_id, resolve })));
  host.setAiWhaleEntryEnabled(true);
  await host.handle.open();
  const { onVisibleChange } = host.getOptions();
  onVisibleChange(true);
  host.switchBiz(34);
  assert.equal(requests.length, 1);
  onVisibleChange(true);
  assert.deepEqual(
    requests.map(request => request.bk_biz_id),
    [12, 34]
  );
  requests[1].resolve({ link: [{ icon_name: 'icon-kefu', link: 'https://example.com/current' }] });
  await flush();
  requests[0].resolve({ link: [{ icon_name: 'icon-kefu', link: 'https://example.com/old' }] });
  await flush();
  assert.deepEqual(host.calls.at(-1), ['assistant', 'https://example.com/current']);
  host.switchBiz(56);
  assert.deepEqual(host.calls.slice(-2), [['assistant', ''], 'reset']);
  assert.equal(requests.length, 2);
});

test('客服配置缺失时不影响会话，同一业务重开不重复拉取', async () => {
  for (const result of [null, { link: {} }, { link: [null, { icon_name: 'icon-book' }] }]) {
    let count = 0;
    const host = bridge(async () => {
      count++;
      return result;
    });
    host.setAiWhaleEntryEnabled(true);
    await host.handle.open();
    const { onVisibleChange } = host.getOptions();
    onVisibleChange(true);
    await flush();
    onVisibleChange(false);
    onVisibleChange(true);
    await flush();
    assert.equal(count, 1);
    assert.deepEqual(host.calls, ['mount', ['open', undefined]]);
    assert.equal(host.store.showAIBlueking, true);
  }
});

test('客服请求失败不影响会话，下次打开才重试，成功后继续复用', async () => {
  let count = 0;
  const host = bridge(async () => {
    count++;
    if (count === 1) throw new Error('unavailable');
    return { link: [{ icon_name: 'icon-kefu', link: 'https://example.com/support' }] };
  });
  host.setAiWhaleEntryEnabled(true);
  await host.handle.open();
  const { onVisibleChange } = host.getOptions();
  onVisibleChange(true);
  await flush();
  assert.equal(count, 1);
  assert.deepEqual(host.calls, ['mount', ['open', undefined]]);
  assert.equal(host.store.showAIBlueking, true);
  onVisibleChange(false);
  onVisibleChange(true);
  await flush();
  assert.equal(count, 2);
  assert.deepEqual(host.calls.at(-1), ['assistant', 'https://example.com/support']);
  onVisibleChange(false);
  onVisibleChange(true);
  await flush();
  assert.equal(count, 2);
});

test('旧业务客服请求迟到的失败不会清除当前业务的请求', async () => {
  const requests = [];
  const host = bridge(() => new Promise((resolve, reject) => requests.push({ resolve, reject })));
  host.setAiWhaleEntryEnabled(true);
  await host.handle.open();
  const { onVisibleChange } = host.getOptions();
  onVisibleChange(true);
  host.switchBiz(34);
  onVisibleChange(true);
  requests[0].reject(new Error('unavailable'));
  await flush();
  onVisibleChange(false);
  onVisibleChange(true);
  assert.equal(requests.length, 2);
  requests[1].resolve({ link: [{ icon_name: 'icon-kefu', link: 'https://example.com/current' }] });
  await flush();
  assert.deepEqual(host.calls.at(-1), ['assistant', 'https://example.com/current']);
});

test('主站路由随页面读取，停用时不下发返回的客服配置或触发新请求', async () => {
  let resolve;
  let count = 0;
  const host = bridge(
    () =>
      new Promise(done => {
        count++;
        resolve = done;
      })
  );
  let route = 'home';
  host.setAiWhaleRouteNameGetter(() => route);
  host.setAiWhaleEntryEnabled(true);
  await host.handle.open();
  const { getRouteName, onVisibleChange } = host.getOptions();
  assert.equal(getRouteName(), 'home');
  route = 'alarm-center';
  assert.equal(getRouteName(), 'alarm-center');
  onVisibleChange(true);
  host.setAiWhaleEntryEnabled(false);
  host.setAiWhaleRouteNameGetter();
  assert.equal(getRouteName(), '');
  resolve({ link: [{ icon_name: 'icon-kefu', link: 'https://example.com/current' }] });
  await flush();
  assert.deepEqual(host.calls, ['mount', ['open', undefined]]);
  host.switchBiz();
  onVisibleChange(true);
  assert.equal(count, 1);
});

test('刷新配置期间切业务或撤销后重开入口都不交付旧结果', async () => {
  const { handle, setAiWhaleEntryEnabled, switchBiz } = bridge();
  assert.equal(await handle.updateAgentInfo(), null);
  setAiWhaleEntryEnabled(true);
  assert.deepEqual(await handle.updateAgentInfo(), { agentName: '当前空间' });
  const stale = handle.updateAgentInfo();
  switchBiz();
  assert.equal(await stale, null);
  const revoked = handle.updateAgentInfo();
  setAiWhaleEntryEnabled(false);
  setAiWhaleEntryEnabled(true);
  assert.equal(await revoked, null);
  assert.deepEqual(await handle.updateAgentInfo(), { agentName: '当前空间' });
});

test('宿主加载时切业务丢弃原草稿，已就绪的新调用按序透传，不触发发送', async () => {
  const { handle, calls, switchBiz, setAiWhaleEntryEnabled } = bridge();
  setAiWhaleEntryEnabled(true);
  handle.setInputContent('旧草稿');
  handle.setCiteText('旧引用');
  switchBiz();
  await flush();
  assert.deepEqual(calls, ['mount']);
  await handle.open({ initialSessionCode: 'example' });
  handle.setInputContent('新草稿');
  handle.setCiteText('新引用');
  handle.focusInput();
  assert.deepEqual(calls, [
    'mount',
    ['open', { initialSessionCode: 'example' }],
    ['draft', '新草稿'],
    ['cite', '新引用'],
    'focus',
  ]);
});

test('订阅无需提前挂载，关闭入口和解除订阅后不通知，操作注册支持提前取消', async () => {
  const { handle, calls, setAiWhaleEntryEnabled, publish } = bridge();
  const received = [];
  const stop = handle.subscribe(event => received.push(event.type));
  assert.deepEqual(calls, []);
  setAiWhaleEntryEnabled(true);
  const cancel = handle.registerSelectionAction({ id: 'early' });
  cancel();
  await flush();
  publish({ type: 'ready' });
  const unregister = handle.registerSelectionAction({ id: 'later' });
  unregister();
  setAiWhaleEntryEnabled(false);
  publish({ type: 'stop' });
  stop();
  setAiWhaleEntryEnabled(true);
  publish({ type: 'receive-end' });
  assert.deepEqual(received, ['ready']);
  assert.deepEqual(calls, ['mount', ['register', 'later'], ['unregister', 'later']]);
});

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
  assert.deepEqual(
    calls.filter(call => call === 'diagnose'),
    ['diagnose']
  );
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
  return async ({ key }) => (key in lists ? [{ key, value: JSON.stringify(lists[key]) }] : []);
}

function standalone(
  window,
  api,
  mount = () => {
    throw new Error('unexpected mount');
  }
) {
  const document = {
    body: {
      appendChild(el) {
        el.isConnected = true;
      },
    },
    createElement: () => ({
      isConnected: false,
      remove() {
        this.isConnected = false;
      },
    }),
  };
  return load(
    'trace/components/ai-whale/handle.ts',
    {
      'monitor-common/utils/ai-whale-access': api,
      './mount-ai-whale': { mountAiWhale: mount },
    },
    window,
    document
  );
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
    const pending = new Promise(done => {
      resolve = done;
    });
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

test('独立详情准入后即启用划词，多个入口与首次诊断共用一个实例，最后一个入口退出时释放', async () => {
  const window = { enable_ai_assistant: true, cc_biz_id: 2 };
  const mounts = [];
  let disposed = 0;
  const instance = { unmount: () => disposed++ };
  const handle = standalone(window, access(window, config({})), (_, options) => {
    mounts.push(options);
    return instance;
  });
  const first = watchEntry(handle);
  const second = watchEntry(handle);
  await flush();
  assert.deepEqual(first.states, [false, true]);
  assert.deepEqual(second.states, first.states);
  assert.equal(mounts.length, 1);
  assert.equal(mounts[0].standalone, true);
  assert.equal(mounts[0].entryEnabled, true);
  assert.equal(mounts[0].canToggle(), true);
  assert.equal(mounts[0].getBizId(), 2);
  assert.equal(await handle.getExistingAiWhale(), instance);
  first.stop();
  assert.equal(await handle.getAiWhale(), instance);
  assert.equal(disposed, 0);
  second.stop();
  await flush();
  assert.equal(disposed, 1);
  assert.equal(mounts[0].canToggle(), false);
  assert.equal(handle.getExistingAiWhale(), null);
});

test('微前端的划词完全交给宿主，宿主未提供入口时也不会挂载独立小鲸', async () => {
  for (const host of [undefined, { subscribeEntryEnabled: listener => listener(true) }]) {
    const window = { __POWERED_BY_BK_WEWEB__: true, __BK_WEWEB_DATA__: { aiWhale: host } };
    const handle = standalone(window, { getAiWhaleAccessContext: assert.fail }, assert.fail);
    assert.deepEqual(watchEntry(handle).states, [Boolean(host)]);
    assert.equal(await handle.getAiWhale(), host ?? null);
  }
});

test('Vuex 在切空间时立即停止使用旧结果，慢请求无法重新打开已切走空间的入口', async () => {
  const window = { enable_ai_assistant: true, username: 'viewer' };
  const getters = { bizId: 2 };
  let resolve;
  const pending = new Promise(done => {
    resolve = done;
  });
  const api = access(window, async ({ bk_biz_id }) => (bk_biz_id === 2 ? pending : []));
  const Store = load(
    'monitor-pc/store/modules/ai-whale.ts',
    {
      'vuex-module-decorators': {
        VuexModule: class {},
        Action() {},
        Mutation() {},
        Module: () => () => {},
        getModule: store => store,
      },
      'monitor-common/utils/ai-whale-access': api,
      '../store': { default: { getters } },
    },
    window
  ).default;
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
