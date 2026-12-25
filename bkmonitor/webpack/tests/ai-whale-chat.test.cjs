const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const vue = require(require.resolve('vue', { paths: [path.resolve(__dirname, '../src/trace')] }));

const dir = path.resolve(__dirname, '../src/trace/components/ai-whale');
const compiled = new Map();
function alertFields(property) {
  return Object.assign({}, ...property.extra.context.map(({ __key, __value }) => ({ [__key]: __value })));
}

function deferred() {
  let resolve;
  const promise = new Promise(yes => {
    resolve = yes;
  });
  return { promise, resolve };
}

function load(name, deps) {
  if (!compiled.has(name)) {
    const source = fs.readFileSync(path.join(dir, `${name}.ts`), 'utf8');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
    });
    compiled.set(name, new Function('exports', 'require', 'window', outputText));
  }
  const exports = {};
  compiled.get(name)(
    exports,
    id => {
      if (Object.hasOwn(deps, id)) return deps[id];
      if (id.startsWith('./')) return load(id.slice(2), deps);
      throw new Error(`Unexpected dependency ${id}`);
    },
    {}
  );
  return exports;
}

function setup(t, initialBiz = 12) {
  const biz = vue.shallowRef(initialBiz);
  const state = { calls: [], history: [], chats: [], helpers: [], pages: [], beforeList: null };
  let nonce = 0;
  const ref = vue.shallowRef;
  const sdk = {
    AGUIProtocol: class {
      constructor(callbacks) {
        Object.assign(this, callbacks);
      }
    },
    MessageRole: { Assistant: 'assistant', User: 'user', Interrupt: 'interrupt' },
    MessageStatus: { Error: 'error', Pending: 'pending', Streaming: 'streaming' },
    resolveRequestValue: value => (typeof value === 'function' ? value() : value),
    useChatHelper({ interceptors, protocol }) {
      function request(url, data, method = 'GET') {
        const config = interceptors.request({ url, method, data });
        const bizId = config.params.bk_biz_id;
        state.calls.push({ url, bizId, data });
        return bizId;
      }
      // 与 SDK 一致：第一页替换列表，其余页按会话号去重追加。服务端先按用户分页。
      const pageSize = 20;
      const readPage = async page => {
        const bizId = request('session/');
        state.pages.push(page);
        await state.beforeList?.(bizId, page);
        const rows = state.history.slice((page - 1) * pageSize, page * pageSize);
        session.page.value = page;
        session.hasMore.value = state.history.length > page * pageSize;
        return rows;
      };
      const session = {
        current: ref(null),
        list: ref([]),
        page: ref(0),
        hasMore: ref(false),
        isLoadingMore: ref(false),
        async getSessions() {
          session.list.value = await readPage(1);
        },
        async loadMoreSessions() {
          if (!session.hasMore.value || session.isLoadingMore.value) return;
          session.isLoadingMore.value = true;
          try {
            const rows = await readPage(session.page.value + 1);
            const codes = new Set(session.list.value.map(row => row.sessionCode));
            session.list.value = [...session.list.value, ...rows.filter(row => !codes.has(row.sessionCode))];
          } finally {
            session.isLoadingMore.value = false;
          }
        },
        async deleteSession(code) {
          state.history = state.history.filter(row => row.sessionCode !== code);
          session.list.value = session.list.value.filter(row => row.sessionCode !== code);
        },
        async createSession(item) {
          request('session/', item, 'POST');
          session.current.value = item;
          session.list.value = [item, ...session.list.value];
          state.history.unshift(item);
        },
        async chooseSession(sessionCode) {
          session.current.value = session.list.value.find(item => item.sessionCode === sessionCode);
        },
        reset() {
          session.current.value = null;
          session.list.value = [];
        },
      };
      const message = {
        list: ref([]),
        isListLoading: ref(false),
        isDeleteLoading: ref(false),
        async getMessages(sessionCode) {
          request('session_content/', { session_code: sessionCode });
          message.list.value = [{ role: 'assistant', sessionCode }];
        },
        reset() {
          message.list.value = [];
        },
      };
      const agent = {
        info: ref(null),
        models: ref([]),
        pendingSteers: ref([]),
        async getLlms() { return []; },
        isChatting: ref(false),
        async getAgentInfo() {
          request('agent/info/');
        },
        async chat(content, sessionCode, _a, _b, property) {
          request('session_content/', { role: 'user', session_code: sessionCode }, 'POST');
          const bizId = request('chat_completion/', { session_code: sessionCode }, 'POST');
          state.chats.push({ bizId, sessionCode, content, property });
        },
        abortChat() {
          agent.isChatting.value = false;
        },
        async stopChat() {
          agent.isChatting.value = false;
        },
      };
      const helper = {
        agent,
        message,
        session,
        protocol,
        onError(handler) {
          this.handleError = handler;
        },
      };
      state.helpers.push(helper);
      return helper;
    },
  };
  const deps = {
    vue,
    '@blueking/chat-helper': sdk,
    '@blueking/chat-x': { MessageStatus: { Complete: 'complete', Pending: 'pending', Streaming: 'streaming' } },
    'monitor-common/utils/utils': {
      getCookie: () => '',
      random: length => (++nonce).toString(16).padStart(length, '0'),
    },
    'monitor-pc/components/ai-whale/types': { AI_BLUEKING_SHORTCUTS: [] },
    'vue-i18n': { useI18n: () => ({ t: value => value }) },
    './shortcuts': {},
  };
  const client = load('chat-client', deps);
  const { useAiWhaleChat } = load('use-ai-whale-chat', { ...deps, './chat-client': client });
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const chat = scope.run(() => useAiWhaleChat({ getBizId: () => biz.value, onError() {} }));
  return { chat, biz, state, client };
}

test('浮窗跨业务诊断使用告警业务创建新会话，消息与补全业务一致', async t => {
  const { chat, state } = setup(t);
  await chat.session.send('主站提问');
  const original = state.chats[0];
  const start = state.calls.length;
  await chat.ask('诊断', { alarmId: 'alert-x', bizId: '-42' });
  const diagnosis = state.chats[1];
  assert.notEqual(diagnosis.sessionCode, original.sessionCode);
  assert.deepEqual(alertFields(diagnosis.property), { alert_id: 'alert-x', bk_biz_id: '-42' });
  assert.equal(diagnosis.bizId, -42);
  assert.ok(state.calls.slice(start).every(call => call.bizId === -42));
});

test('同一目标生成期间暂存诊断草稿，手工发送后仍有告警上下文', async t => {
  const { chat, state } = setup(t);
  const target = { alarmId: 'alert-x', bizId: 12 };
  await chat.ask('首问', target);
  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  await chat.ask('继续诊断', target);
  assert.equal(chat.session.inputValue.value, '继续诊断');
  assert.equal(state.chats.length, 1);
  stream.value = false;
  await vue.nextTick();
  await chat.session.send(chat.session.inputValue.value);
  assert.deepEqual(alertFields(state.chats[1].property), { alert_id: 'alert-x', bk_biz_id: '12' });
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
});

test('同业务切换告警时诊断和卡片追问沿用当前会话，告警上下文只属于各自的诊断消息', async t => {
  const { chat, state, handle } = setupWindow(t);
  const first = { alarmId: 'alert-a', bizId: 12 };
  await chat.ask('诊断 A', first);
  handle.dock({ ...first, el: { isConnected: true } });
  await chat.session.sendCardFollowup('查看这张卡片');
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].bizId, 12);
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.equal(state.chats[1].property?.extra?.context, undefined);

  await chat.ask('诊断 B', { alarmId: 'alert-b', bizId: 12 });
  assert.equal(state.chats[2].sessionCode, state.chats[0].sessionCode);
  assert.deepEqual(alertFields(state.chats[0].property), { alert_id: 'alert-a', bk_biz_id: '12' });
  assert.deepEqual(alertFields(state.chats[2].property), { alert_id: 'alert-b', bk_biz_id: '12' });
  assert.equal(state.history.length, 1);
});

test('同业务诊断下一条告警不打断正在生成的回复，手工发送草稿只带新告警', async t => {
  const { chat, state } = setup(t);
  await chat.ask('诊断 A', { alarmId: 'alert-a', bizId: 12 });
  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  await chat.ask('诊断 B', { alarmId: 'alert-b', bizId: '12' });
  assert.equal(stream.value, true);
  assert.equal(state.chats.length, 1);
  assert.equal(chat.session.inputValue.value, '诊断 B');

  stream.value = false;
  await vue.nextTick();
  await chat.session.send(chat.session.inputValue.value);
  await chat.session.send('继续提问');
  assert.deepEqual(alertFields(state.chats[1].property), { alert_id: 'alert-b', bk_biz_id: '12' });
  assert.equal(state.chats[2].property?.extra?.context, undefined);
  assert.ok(state.chats.every(item => item.sessionCode === state.chats[0].sessionCode));
});

test('切空间后从空白会话开始，旧业务的历史记录不会被自动打开', async t => {
  const { biz, chat, state } = setup(t);
  await chat.ask('旧业务', { alarmId: 'old', bizId: 12 });
  biz.value = 24;
  chat.reset();
  const start = state.calls.length;
  await chat.session.init();
  assert.equal(chat.session.currentSessionCode.value, '');
  assert.ok(state.calls.slice(start).every(call => call.bizId === 24));
  await chat.session.send('新业务');
  assert.equal(state.chats[1].bizId, 24);
  assert.notEqual(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.equal(state.chats[1].property?.extra?.context, undefined);
});

test('旧业务历史请求迟到，不能覆盖新会话或继续发送排队的旧问题', async t => {
  const { biz, chat, state } = setup(t);
  const started = deferred();
  const release = deferred();
  state.beforeList = id => {
    if (id !== 12) return;
    started.resolve();
    return release.promise;
  };
  const old = chat.session.send('已退出版面的提问');
  await started.promise;
  biz.value = 24;
  chat.reset();
  await chat.session.send('当前问题');
  const current = chat.session.currentSessionCode.value;
  release.resolve();
  await old;
  assert.deepEqual(
    state.chats.map(item => item.content),
    ['当前问题']
  );
  assert.equal(chat.session.currentSessionCode.value, current);
  assert.equal(chat.session.inputValue.value, '');
});

test('没有有效业务时不发会话请求，恢复有效业务后可发起诊断', async t => {
  const { biz, chat, state } = setup(t, '');
  await chat.session.init();
  await chat.session.send('无业务');
  assert.equal(state.calls.length, 0);
  biz.value = 24;
  chat.reset();
  await chat.ask('诊断', { alarmId: 'alert', bizId: 24 });
  assert.equal(state.chats.length, 1);
  assert.equal(state.chats[0].bizId, 24);
});

test('历史列表隐藏明确属于其他业务的会话，旧版历史在手工选择后才加载', async t => {
  const { chat, state, client } = setup(t);
  const legacy = `monitor-${'a'.repeat(32)}`;
  const foreign = client.createSessionCode(-42);
  state.history.push({ sessionCode: foreign }, { sessionCode: legacy });
  await chat.session.init();
  const blank = chat.session.currentSessionCode.value;
  assert.equal(client.getSessionBizId(blank), 12);
  assert.deepEqual(
    chat.session.sessions.value.map(s => s.sessionCode),
    [blank, legacy]
  );
  assert.equal(
    state.calls.some(call => call.url === 'session_content/'),
    false
  );
  await chat.session.switchSession(foreign);
  assert.equal(chat.session.currentSessionCode.value, blank);
  await chat.session.switchSession(legacy);
  assert.equal(chat.session.currentSessionCode.value, legacy);
  await chat.session.sendCardFollowup('追问回放时通过鉴权的卡片');
  assert.equal(state.chats[0].sessionCode, legacy);
  assert.equal(state.chats[0].bizId, 12);
});

test('用户清空浮窗诊断草稿后，新的普通问题不会附加原告警', async t => {
  const { chat, state } = setup(t);
  const target = { alarmId: 'alert-x', bizId: 12 };
  await chat.ask('首问', target);
  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  await chat.ask('待发诊断', target);
  assert.equal(chat.session.inputValue.value, '待发诊断');
  chat.session.inputValue.value = [];
  chat.session.inputValue.value = '普通问题';
  stream.value = false;
  await vue.nextTick();
  await chat.session.send('普通问题');
  assert.equal(state.chats.at(-1).content, '普通问题');
  assert.equal(state.chats.at(-1).property?.extra?.context, undefined);
});

function seedHistory(state, client, bizIds) {
  const rows = bizIds.map(id => ({ sessionCode: client.createSessionCode(id) }));
  state.history.push(...rows);
  return rows;
}

test('自动恢复跨页查找，找到本业务会话后不再翻页', async t => {
  const { chat, state, client } = setup(t);
  const rows = seedHistory(state, client, [...Array(20).fill(-42), 12, ...Array(20).fill(-42)]);
  await chat.session.init();
  assert.deepEqual(state.pages, [1, 2]);
  assert.equal(chat.session.currentSessionCode.value, rows[20].sessionCode);
});

test('自动恢复最多追加五页，用户可继续加载并手工选择', async t => {
  const { chat, state, client } = setup(t);
  const rows = seedHistory(state, client, [...Array(120).fill(-42), 12]);
  await chat.session.init();
  assert.deepEqual(state.pages, [1, 2, 3, 4, 5, 6]);
  assert.equal(client.getSessionBizId(chat.session.currentSessionCode.value), 12);
  assert.notEqual(chat.session.currentSessionCode.value, rows[120].sessionCode);
  assert.equal(
    state.calls.some(call => call.url === 'session_content/'),
    false
  );
  await chat.session.loadMoreSessions();
  assert.deepEqual(state.pages, [1, 2, 3, 4, 5, 6, 7]);
  await chat.session.switchSession(rows[120].sessionCode);
  assert.equal(chat.session.currentSessionCode.value, rows[120].sessionCode);
});

test('切换空间时保持空白，不触发跨页恢复', async t => {
  const { biz, chat, state, client } = setup(t);
  seedHistory(state, client, [...Array(20).fill(12), -42]);
  biz.value = -42;
  chat.reset();
  await chat.session.init();
  assert.deepEqual(state.pages, [1]);
  assert.equal(chat.session.currentSessionCode.value, '');
});

for (const [candidateIndex, expectedPages] of [
  [20, [1, 1]],
  [21, [1, 1, 2]],
]) {
  test(`删除当前会话后，从最新分页恢复原第 ${candidateIndex + 1} 条会话`, async t => {
    const { chat, state, client } = setup(t);
    const rows = seedHistory(state, client, [12, ...Array(candidateIndex - 1).fill(-42), 12]);
    await chat.session.init();
    await chat.session.deleteSession(rows[0].sessionCode);
    assert.deepEqual(state.pages, expectedPages);
    assert.equal(chat.session.currentSessionCode.value, rows[candidateIndex].sessionCode);
  });
}

test('恢复过程中业务切换，迟到的分页不会触发后续请求', async t => {
  const { biz, chat, state, client } = setup(t);
  seedHistory(state, client, [...Array(40).fill(-42), 12]);
  const started = deferred();
  const release = deferred();
  state.beforeList = (id, page) => {
    if (id !== 12 || page !== 2) return;
    started.resolve();
    return release.promise;
  };
  const init = chat.session.init();
  await started.promise;
  biz.value = -42;
  chat.reset();
  await chat.session.init();
  release.resolve();
  await init;
  assert.deepEqual(state.pages, [1, 2, 1]);
  assert.equal(chat.session.currentSessionCode.value, '');
});

const windowComponent = ts.transpileModule(fs.readFileSync(path.join(dir, 'ai-whale.tsx'), 'utf8'), {
  fileName: 'ai-whale.tsx',
  compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText;

function setupWindow(t) {
  const { chat, state, biz } = setup(t);
  const shortcuts = [];
  const deps = {
    vue: { ...vue, provide() {}, onMounted() {}, onBeforeUnmount() {} },
    'vue-i18n': { useI18n: () => ({ t: (text, params) => text.replace('{alarmId}', params?.alarmId) }) },
    '@blueking/ai-whale-cards': { createDefaultServices: () => ({}), createFormatTime() {} },
    '@blueking/ai-whale-cards/generative-ui/vue': {
      createWhaleCardsGenerativeUi: () => ({ registry: { 'alert.conclusion': {} } }),
    },
    'monitor-common/utils/timezone': { getTimezone() {} },
    '@blueking/chat-x': { useToastContainerProvider() {}, showToast() {} },
    './window-preferences': { createAsideFullscreen: () => ({ close() {}, restore() {} }) },
    './use-window-frame': {
      useWindowFrame: () => ({
        follow() {},
        stopFollow() {},
        hide() {},
        restore() {},
        fullScreen: vue.shallowRef(false),
      }),
    },
    './use-ai-whale-chat': {
      useAiWhaleChat: () => ({
        ...chat,
        get session() {
          const session = chat.session;
          return { ...session, openShortcut: () => shortcuts.push(session.bizId) };
        },
      }),
    },
  };
  deps['./diagnosis-cards'] = load('diagnosis-cards', deps);
  deps['./use-ai-selection'] = load('use-ai-selection', deps);
  const mod = {};
  new Function('exports', 'require', 'document', windowComponent)(mod, id => deps[id] || {}, { body: {} });
  let handle;
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const view = scope.run(() =>
    mod.default.setup(
      {},
      {
        emit() {},
        expose(api) {
          handle = api;
        },
      }
    )
  );
  return { chat, view, handle, state, biz, shortcuts };
}

const settleWindow = () => new Promise(resolve => setImmediate(resolve));

test('独立详情首次加载小鲸先注册再诊断，切告警时保留停靠且不自动提问', async t => {
  const { handle, view, state } = setupWindow(t);
  const store = { alarmId: vue.shallowRef('a'), bizId: vue.shallowRef(12) };
  const enabled = vue.shallowRef(true);
  let unmount;
  const { useAiWhaleSidebar } = load('../../pages/alarm-center/alarm-detail/components/diagnostic-analysis/use-ai-whale-sidebar', {
    vue: { ...vue, onBeforeUnmount: cb => { unmount = cb; } },
    pinia: { storeToRefs: store => store },
    '@/store/modules/alarm-center-detail': { useAlarmCenterDetailStore: () => store },
    '@/components/ai-whale/handle': {
      getExistingAiWhale: () => view.visible.value ? Promise.resolve(handle) : null,
      getAiWhale: async () => handle,
      subscribeAiWhaleEntryEnabled: listener => listener(true),
    },
  });
  const scope = vue.effectScope();
  const sidebar = scope.run(() => useAiWhaleSidebar(enabled));
  t.after(() => { unmount(); scope.stop(); });
  assert.equal(sidebar.docked.value, false);
  assert.equal(view.sidebarAvailable.value, false);
  await sidebar.diagnose();
  assert.equal(sidebar.docked.value, true);
  handle.dock({ alarmId: 'a', bizId: 12, el: { isConnected: true }, onClose: sidebar.closeSidebar });
  await settleWindow();
  store.alarmId.value = 'b';
  await settleWindow();
  assert.equal(sidebar.docked.value, true);
  assert.equal(state.chats.length, 1);
  view.switchMode('float');
  assert.equal(sidebar.docked.value, false);
  await sidebar.diagnose();
  await settleWindow();
  assert.equal(sidebar.docked.value, true);
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.deepEqual(alertFields(state.chats.at(-1).property), { alert_id: 'b', bk_biz_id: '12' });
  enabled.value = false;
  await vue.nextTick();
  await sidebar.diagnose();
  assert.equal(sidebar.docked.value, false);
  assert.equal(view.sidebarAvailable.value, false);
  assert.equal(state.chats.length, 2);
});

test('告警详情首次诊断等占位节点就绪后直接停靠，生成中再点只填草稿，不重复停靠', async t => {
  const { handle, view, chat, state } = setupWindow(t);
  const alert = { alarmId: 'a', bizId: 12 };
  let opens = 0;
  handle.registerSidebar({ ...alert, onOpen: () => opens++ });
  handle.diagnoseAlert({ ...alert, openInSidebar: true });
  assert.equal(opens, 1);
  assert.equal(view.visible.value, false);
  const dock = handle.dock({ ...alert, el: { isConnected: true } });
  await settleWindow();
  assert.equal(view.visible.value, true);
  assert.equal(view.windowMode.value, 'sidebar');
  assert.equal(state.chats.length, 1);
  assert.deepEqual(alertFields(state.chats[0].property), { alert_id: 'a', bk_biz_id: '12' });

  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  handle.diagnoseAlert({ ...alert, openInSidebar: true });
  await settleWindow();
  assert.equal(opens, 1);
  assert.equal(stream.value, true);
  assert.equal(chat.session.inputValue.value, '帮我分析告警ID为a的告警事件');
  assert.equal(state.chats.length, 1);
  dock.undock();
  assert.equal(view.visible.value, false);
});

test('加载期间详情关闭或切换告警、业务时丢弃过期的侧栏诊断，普通调用仍按原模式打开', async t => {
  const { handle, view, state } = setupWindow(t);
  const alert = { alarmId: 'a', bizId: 12 };
  const diagnose = () => handle.diagnoseAlert({ ...alert, openInSidebar: true });
  diagnose();
  handle.registerSidebar({ ...alert, alarmId: 'b', onOpen: assert.fail });
  diagnose();
  handle.registerSidebar({ ...alert, bizId: 34, onOpen: assert.fail });
  diagnose();
  await settleWindow();
  assert.equal(view.visible.value, false);
  assert.equal(state.chats.length, 0);
  handle.registerSidebar({ ...alert, onOpen: assert.fail });
  handle.diagnoseAlert(alert);
  await settleWindow();
  assert.equal(view.windowMode.value, 'float');
  assert.equal(view.visible.value, true);
  assert.equal(state.chats.length, 1);
});

test('普通提问和页面消息在浮窗、停靠和全屏都不附加告警，停靠不改变当前诊断目标', async t => {
  const { handle, view, chat, state } = setupWindow(t);
  const target = { alarmId: 'a', bizId: 12 };
  await handle.open();
  await chat.ask('诊断 A', target);
  const originalCode = chat.session.currentSessionCode.value;
  handle.dock({ alarmId: 'b', bizId: 12, el: { isConnected: true } });
  assert.equal(chat.session.currentSessionCode.value, originalCode);
  await chat.session.send('侧边栏提问');
  await handle.sendMessage('页面提问');
  view.switchMode('fullScreen');
  await chat.session.send('全屏提问');
  view.switchMode('float');
  await chat.session.send('浮窗提问');
  await chat.ask('再次诊断 A', target);
  assert.equal(state.chats.length, 6);
  assert.ok(state.chats.every(item => item.sessionCode === state.chats[0].sessionCode));
  for (const item of state.chats.slice(1, -1)) assert.equal(item.property?.extra?.context, undefined);
  assert.deepEqual(alertFields(state.chats.at(-1).property), { alert_id: 'a', bk_biz_id: '12' });
});

test('告警草稿跟随原会话跨模式保留，只在发送对应草稿时携带一次告警', async t => {
  const { handle, view, chat, state } = setupWindow(t);
  const target = { alarmId: 'a', bizId: 12 };
  const dock = () => handle.dock({ ...target, el: { isConnected: true } });
  await handle.open();
  dock();
  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  handle.diagnoseAlert(target);
  await settleWindow();
  const draft = chat.session.inputValue.value;
  assert.equal(draft, '帮我分析告警ID为a的告警事件');
  view.switchMode('float');
  assert.equal(chat.session.inputValue.value, draft);
  assert.equal(stream.value, true);
  assert.equal(state.chats.length, 0);
  stream.value = false;
  await chat.session.send(draft);
  assert.deepEqual(alertFields(state.chats[0].property), { alert_id: 'a', bk_biz_id: '12' });
  dock();
  await chat.session.send('普通追问');
  assert.equal(state.chats[1].property?.extra?.context, undefined);
});

test('跨业务直接停靠使用目标业务，普通提问不附带告警或沿用原业务会话', async t => {
  const { handle, chat, state } = setupWindow(t);
  await handle.open();
  await chat.session.send('原业务');
  handle.dock({ alarmId: 'x', bizId: -42, el: { isConnected: true } });
  await chat.session.send('目标业务');
  const [first, next] = state.chats;
  assert.notEqual(next.sessionCode, first.sessionCode);
  assert.equal(next.bizId, -42);
  assert.equal(next.property?.extra?.context, undefined);
});

test('跨空间浮窗关闭后回到宿主，重新打开并从首页提问不会使用告警空间', async t => {
  const { chat, view, handle, state } = setupWindow(t);
  handle.diagnoseAlert({ alarmId: 'x', bizId: -42 });
  await settleWindow();
  assert.equal(state.chats.at(-1).bizId, -42);
  assert.equal(state.chats.at(-1).content, '帮我分析告警ID为x的告警事件');
  assert.deepEqual(alertFields(state.chats.at(-1).property), { alert_id: 'x', bk_biz_id: '-42' });
  handle.close();
  assert.equal(view.visible.value, false);
  assert.equal(chat.session.bizId, 12);
  handle.open();
  handle.sendMessage('首页提问');
  await settleWindow();
  assert.equal(state.chats.at(-1).bizId, 12);
  assert.equal(state.chats.at(-1).property, undefined);
});

test('离开停靠仍可见时保留跨空间诊断和流，最终关闭后恢复宿主', async t => {
  const { chat, view, handle, state } = setupWindow(t);
  handle.diagnoseAlert({ alarmId: 'x', bizId: -42 });
  await settleWindow();
  const original = chat.session;
  const stream = state.helpers.at(-1).agent.isChatting;
  stream.value = true;
  handle.dock({ alarmId: 'x', bizId: -42, el: { isConnected: true } });
  view.switchMode('fullScreen');
  assert.equal(view.visible.value, true);
  assert.equal(chat.session, original);
  assert.equal(stream.value, true);
  handle.close();
  assert.equal(stream.value, false);
  assert.equal(chat.session.bizId, 12);
});

test('隐藏状态直接停靠再卸载时恢复实时宿主业务，过期解除停靠不影响新面板', async t => {
  const { chat, view, handle, biz } = setupWindow(t);
  const target = { alarmId: 'a', bizId: -42, el: { isConnected: true } };
  const first = handle.dock(target);
  const current = handle.dock({ ...target, alarmId: 'b' });
  first.undock();
  assert.equal(chat.session.bizId, -42);
  assert.equal(view.visible.value, true);
  biz.value = 15;
  current.undock();
  assert.equal(view.visible.value, false);
  assert.equal(chat.session.bizId, 15);
});

test('外部页面消息和快捷指令从跨空间诊断主动切回宿主，迟到的侧栏卸载不关闭新浮窗', async t => {
  const { chat, view, handle, state, shortcuts } = setupWindow(t);
  const alert = { alarmId: 'x', bizId: -42 };
  let closeRequests = 0;
  const dock = handle.dock({
    ...alert,
    el: { isConnected: true },
    onClose: () => {
      closeRequests++;
    },
  });
  handle.sendMessage('页面提问');
  await settleWindow();
  assert.equal(closeRequests, 1);
  assert.equal(state.chats.at(-1).bizId, 12);
  assert.equal(state.chats.at(-1).property, undefined);
  dock.undock();
  assert.equal(view.visible.value, true);
  handle.diagnoseAlert(alert);
  await settleWindow();
  assert.equal(chat.session.bizId, -42);
  handle.sendShortcut({ id: 'page-shortcut' });
  assert.deepEqual(shortcuts, [12]);
});

test('关闭停靠后立即诊断另一业务，旧详情稍后卸载时不能隐藏新窗口', async t => {
  const { chat, view, handle } = setupWindow(t);
  const old = handle.dock({ alarmId: 'a', bizId: -42, el: { isConnected: true }, onClose() {} });
  handle.close();
  handle.diagnoseAlert({ alarmId: 'b', bizId: 8 });
  old.undock();
  await settleWindow();
  assert.equal(view.visible.value, true);
  assert.equal(chat.session.bizId, 8);
});

test('卡片追问只隐藏用户消息末尾的协议标记，原文可重发', t => {
  const { chat, state } = setup(t);
  const marker = `\n\n[卡片上下文](#whale-context=${'a'.repeat(32)}.0)`;
  const rows = [
    { role: 'user', content: `追问${marker}` },
    { role: 'user', content: `例子${marker}结束` },
    { role: 'assistant', content: `说明${marker}` },
  ];
  state.helpers.at(-1).message.list.value = rows;
  assert.deepEqual(
    chat.session.displayMessages.value.map(m => m.content),
    ['追问', rows[1].content, rows[2].content]
  );
  assert.equal(chat.session.messages.value[0].content, `追问${marker}`);
});

test('删除旧轮或删除失败后保留其余问答，删除最后一轮后会话变空', async t => {
  const { chat, state } = setup(t);
  await chat.session.init();
  const { message } = state.helpers.at(-1);
  const rows = [1, 2].flatMap(id => [
    { role: 'user', id },
    { role: 'assistant', id: id + 10 },
  ]);
  message.list.value = rows;
  message.deleteMessages = async removed => {
    message.list.value = message.list.value.filter(m => !removed.includes(m));
  };
  await chat.session.handleUserAction({ id: 'delete' }, rows[0]);
  assert.deepEqual(chat.session.messages.value, rows.slice(2));
  const remove = message.deleteMessages;
  message.deleteMessages = async () => {
    throw Error('failed');
  };
  await chat.session.handleUserAction({ id: 'delete' }, rows[2]);
  assert.deepEqual(chat.session.messages.value, rows.slice(2));
  message.deleteMessages = remove;
  await chat.session.handleUserAction({ id: 'delete' }, rows[2]);
  assert.equal(chat.session.hasContents.value, false);
});

test('结论卡按服务名展示故障实体，保留原始引用和交互参数', t => {
  const { view } = setupWindow(t);
  const render = view.generativeUi.registry['alert.conclusion'];
  const action = { type: 'link', target: '/example' };
  const fields = [
    { value: '${APMService:service-a} / ${Strategy:42}' },
    { value: { content: '${BcsPod:pod-a}', interaction: action } },
    { value: '${custom:verbatim}' },
  ];
  const element = { props: { data: { variant: 'linked', fields } } };
  const output = render({ element }, { attrs: {}, slots: {} }).props.element.props.data;
  assert.equal(output.fields[0].value, 'service-a / 42');
  assert.deepEqual(output.fields[1].value, { content: 'pod-a', interaction: action });
  assert.equal(output.fields[2].value, fields[2].value);
  assert.equal(element.props.data.fields[0].value, '${APMService:service-a} / ${Strategy:42}');
});
