const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const vue = require(require.resolve('vue', { paths: [path.resolve(__dirname, '../src/trace')] }));

const dir = path.resolve(__dirname, '../src/trace/components/ai-whale');
const compiled = new Map();
function load(name, deps) {
  if (!compiled.has(name)) {
    const source = fs.readFileSync(path.join(dir, name + '.ts'), 'utf8');
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS },
    });
    compiled.set(name, new Function('exports', 'require', 'window', outputText));
  }
  const exports = {};
  compiled.get(name)(exports, id => {
    if (Object.hasOwn(deps, id)) return deps[id];
    if (id.startsWith('./')) return load(id.slice(2), deps);
    throw new Error('Unexpected dependency ' + id);
  }, {});
  return exports;
}

function deferred() {
  let resolve;
  const promise = new Promise(yes => { resolve = yes; });
  return { promise, resolve };
}

function setup(t, initialBiz = 12) {
  const biz = vue.shallowRef(initialBiz);
  const state = { calls: [], history: [], chats: [], helpers: [], pages: [], beforeList: null };
  let nonce = 0;
  const ref = vue.shallowRef;
  const sdk = {
    MessageRole: { Assistant: 'assistant', User: 'user', Interrupt: 'interrupt' },
    MessageStatus: { Complete: 'complete', Error: 'error', Pending: 'pending', Streaming: 'streaming' },
    resolveRequestValue: value => typeof value === 'function' ? value() : value,
    AGUIProtocol: class { constructor(callbacks) { Object.assign(this, callbacks); } },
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
        current: ref(null), list: ref([]), page: ref(0), hasMore: ref(false), isLoadingMore: ref(false), isListLoading: ref(false),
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
          await state.beforeCreate?.();
          session.current.value = item;
          session.list.value = [item, ...session.list.value];
          state.history.unshift(item);
        },
        async chooseSession(sessionCode) {
          agent.abortChat();
          session.current.value = session.list.value.find(item => item.sessionCode === sessionCode);
        },
        reset() { session.current.value = null; session.list.value = []; },
      };
      const message = {
        list: ref([]), isListLoading: ref(false), isDeleteLoading: ref(false),
        plusMessage(row) { message.list.value.push(row); },
        async createAndPlusMessage(row) {
          request('session_content/', { role: row.role, session_code: row.sessionCode }, 'POST');
          await state.beforeSave?.();
          message.plusMessage({ ...row, id: 'saved' });
        },
        async getMessages(sessionCode) {
          request('session_content/', { session_code: sessionCode });
          message.list.value = [{ role: 'assistant', sessionCode }];
        },
        reset() { message.list.value = []; },
      };
      const agent = {
        info: ref(null), isChatting: ref(false),
        async getAgentInfo() { request('agent/info/'); await state.beforeConfig?.(); },
        async chat(content, sessionCode, _a, _b, property) {
          request('session_content/', { role: 'user', session_code: sessionCode }, 'POST');
          const bizId = request('chat_completion/', { session_code: sessionCode }, 'POST');
          state.chats.push({ bizId, sessionCode, content, property });
        },
        async streamRequest({ sessionCode }) {
          const { content, property } = message.list.value.at(-1);
          const bizId = request('chat_completion/', { session_code: sessionCode }, 'POST');
          state.chats.push({ bizId, sessionCode, content, property });
          if (state.startStream) return state.startStream(helper);
          protocol.onDone?.();
        },
        abortChat() { agent.isChatting.value = false; agent.aborted = true; },
        async stopChat() { agent.isChatting.value = false; agent.stopped = true; protocol.onDone?.(); },
      };
      const http = { fetchClient: { post: async (url, data) => {
        request(url, data, 'POST');
        return { suggestions: ['备用追问'] };
      } } };
      const helper = { agent, http, message, protocol, session, onError() {} };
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
    'vue-i18n': { useI18n: () => ({ t: (value, params) => value.replace('{alarmId}', params?.alarmId) }) },
    './shortcuts': {
      withPageDefaults: shortcut => shortcut,
      toChatShortcut: shortcut => shortcut,
      isTemporarySessionShortcut: shortcut => shortcut.temporary,
    },
  };
  const client = load('chat-client', deps);
  const { useAiWhaleChat } = load('use-ai-whale-chat', { ...deps, './chat-client': client });
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const chat = scope.run(() => useAiWhaleChat({ getBizId: () => biz.value, onError() {} }));
  return { chat, biz, state, client };
}

function alertFields(property) {
  return Object.assign({}, ...property.extra.context.map(({ __key, __value }) => ({ [__key]: __value })));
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

test('追问建议随告警会话切换失效', async t => {
  const { chat, state } = setup(t);
  const first = { alarmId: 'alert-a', bizId: 12 };
  await chat.ask('诊断 A', first);
  chat.setDockContext(first);
  chat.session.suggestions.value = ['查看详情'];
  await chat.session.sendSuggestion('查看详情');
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].bizId, 12);
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.deepEqual(alertFields(state.chats[1].property), { alert_id: 'alert-a', bk_biz_id: '12' });

  chat.setDockContext({ alarmId: 'alert-b', bizId: 12 });
  await chat.session.sendSuggestion('查看详情');
  assert.equal(state.chats.length, 2);
  await chat.session.send('诊断 B');
  assert.notEqual(state.chats[2].sessionCode, state.chats[0].sessionCode);
  assert.deepEqual(alertFields(state.chats[2].property), { alert_id: 'alert-b', bk_biz_id: '12' });
});

test('切空间后从空白会话开始，旧业务的历史记录不会被自动打开', async t => {
  const { biz, chat, state } = setup(t);
  chat.setDockContext({ alarmId: 'old', bizId: 12 });
  await chat.session.send('旧业务');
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
  assert.deepEqual(state.chats.map(item => item.content), ['当前问题']);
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
  const legacy = 'monitor-' + 'a'.repeat(32);
  const foreign = client.createSessionCode(-42);
  state.history.push({ sessionCode: foreign }, { sessionCode: legacy });
  await chat.session.init();
  assert.equal(chat.session.currentSessionCode.value, '');
  assert.deepEqual(chat.session.sessions.value.map(s => s.sessionCode), [legacy]);
  await chat.session.switchSession(foreign);
  assert.equal(chat.session.currentSessionCode.value, '');
  await chat.session.switchSession(legacy);
  assert.equal(chat.session.currentSessionCode.value, legacy);
  chat.session.suggestions.value = ['继续查看'];
  await chat.session.sendSuggestion('继续查看');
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

test('未展开只读配置，首次诊断不等待配置也不恢复旧会话，展开历史不切走当前诊断', async t => {
  const { chat, state, client } = setup(t);
  const [old] = seedHistory(state, client, [12]);
  const config = deferred();
  state.beforeConfig = () => config.promise;
  const warm = chat.session.warmup();
  assert.deepEqual(state.calls.map(call => call.url), ['agent/info/']);
  const target = { alarmId: '42', bizId: 12 };
  chat.setDockContext(target);
  const diagnosis = chat.ask('诊断', target);
  await settleWindow();
  assert.deepEqual(state.calls.map(call => call.url), ['agent/info/', 'session/', 'session_content/', 'chat_completion/']);
  assert.equal(state.calls[1].data.sessionName, '分析告警 42');
  const current = state.chats[0].sessionCode;
  assert.notEqual(current, old.sessionCode);
  config.resolve();
  await Promise.all([warm, diagnosis, chat.session.loadHistory(), chat.session.loadHistory()]);
  assert.deepEqual(state.pages, [1]);
  assert.equal(chat.session.currentSessionCode.value, current);
  assert.deepEqual(chat.session.sessions.value.map(row => row.sessionCode), [current, old.sessionCode]);
  await chat.session.switchSession(old.sessionCode);
  assert.equal(chat.session.currentSessionCode.value, old.sessionCode);
});

test('同一业务从历史进入诊断时独立命名，同告警复用，换告警建新会话', async t => {
  const { chat, state, client } = setup(t);
  const [recent, selected] = seedHistory(state, client, [12, 12]);
  await chat.session.init();
  assert.equal(chat.session.currentSessionCode.value, recent.sessionCode);
  await chat.session.switchSession(selected.sessionCode);
  const target = { alarmId: '42', bizId: 12 };
  await chat.ask('诊断', target);
  const first = state.chats[0].sessionCode;
  assert.notEqual(first, selected.sessionCode);
  assert.equal(chat.session.currentSession.value.sessionName, '分析告警 42');
  assert.equal(chat.session.messages.value.length, 0);
  await chat.ask('再次诊断', target);
  assert.equal(state.chats[1].sessionCode, first);
  await chat.ask('诊断', { alarmId: '43', bizId: 12 });
  assert.notEqual(state.chats[2].sessionCode, first);
  assert.equal(chat.session.currentSession.value.sessionName, '分析告警 43');
  assert.deepEqual(state.pages, [1]);
});

test('停靠后切到其他历史不附加当前告警，再点诊断不会写进该历史', async t => {
  const { chat, state, client } = setup(t);
  const [old] = seedHistory(state, client, [12]);
  const target = { alarmId: '42', bizId: 12 };
  await chat.session.init();
  chat.setDockContext(target);
  await chat.ask('诊断', target);
  assert.notEqual(state.chats[0].sessionCode, old.sessionCode);
  await chat.session.loadHistory();
  await chat.session.switchSession(old.sessionCode);
  await chat.session.send('普通提问');
  assert.equal(state.chats[1].sessionCode, old.sessionCode);
  assert.equal(state.chats[1].property?.extra?.context, undefined);
  await chat.ask('诊断', target);
  assert.notEqual(state.chats[2].sessionCode, old.sessionCode);
  assert.deepEqual(alertFields(state.chats[2].property), { alert_id: '42', bk_biz_id: '12' });
  await chat.session.send('追问');
  assert.deepEqual(alertFields(state.chats[3].property), { alert_id: '42', bk_biz_id: '12' });
});

test('普通会话恢复未完成也能直接诊断，迟到的历史不会替换结果', async t => {
  const { chat, state, client } = setup(t);
  const [old] = seedHistory(state, client, [12]);
  const gate = deferred();
  state.beforeList = () => gate.promise;
  const loading = chat.session.init();
  await settleWindow();
  const diagnosis = chat.ask('诊断', { alarmId: '42', bizId: 12 });
  await settleWindow();
  const code = chat.session.currentSessionCode.value;
  gate.resolve();
  await Promise.all([loading, diagnosis]);
  assert.ok(code && code !== old.sessionCode);
  assert.equal(chat.session.currentSessionCode.value, code);
  assert.equal(state.chats.length, 1);
  assert.equal(state.chats[0].sessionCode, code);
});

test('创建会话期间停止诊断，晚到的创建响应不能再触发消息和补全', async t => {
  const { chat, state } = setup(t);
  const started = deferred();
  const release = deferred();
  state.beforeCreate = () => { started.resolve(); return release.promise; };
  const target = { alarmId: '42', bizId: 12 };
  const diagnosis = chat.ask('诊断', target);
  await started.promise;
  await chat.session.stop();
  release.resolve();
  await diagnosis;
  assert.deepEqual(state.calls.map(call => call.url), ['agent/info/', 'session/']);
  await chat.ask('重新诊断', target);
  assert.deepEqual(state.chats.map(row => row.content), ['重新诊断']);
});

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
  assert.equal(chat.session.currentSessionCode.value, '');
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

for (const [candidateIndex, expectedPages] of [[20, [1, 1]], [21, [1, 1, 2]]]) {
  test('删除当前会话后，从最新分页恢复原第 ' + (candidateIndex + 1) + ' 条会话', async t => {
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
    '@blueking/ai-whale-cards/generative-ui/vue': { createWhaleCardsGenerativeUi: () => ({ registry: { 'alert.conclusion': {} } }) },
    'monitor-common/utils/timezone': { getTimezone() {} },
    './log-records-preview': { createLogPreview: component => component },
    './use-window-frame': { useWindowFrame: () => ({
      follow() {}, stopFollow() {}, fullScreen: vue.shallowRef(false),
      style: vue.shallowRef({}), animating: vue.shallowRef(false), compressed: vue.shallowRef(false),
    }) },
    './use-ai-whale-chat': { useAiWhaleChat: () => ({
      ...chat,
      get session() {
        const session = chat.session;
        return { ...session, openShortcut: () => shortcuts.push(session.bizId) };
      },
    }) },
  };
  const mod = {};
  class Element {}
  const location = new URL('https://example.org/app/?space=demo#/detail');
  // 复用上面的 TSX 转换结果，仅记录实际渲染出的交互入口。
  const bindings = {};
  const jsx = {
    createElement(_tag, props) {
      if (props?.onKeydownCapture) bindings.keydown = props.onKeydownCapture;
      if (props?.['v-slots']?.message) bindings.slot = props['v-slots'].message;
      if (props?.call) (bindings.calls ??= []).push(props.call);
      if (props?.message) bindings.renderedMessage = props.message;
      if (props?.['aria-keyshortcuts'] === 'Tab') bindings.click = props.onClick;
    },
  };
  new Function('exports', 'require', 'document', 'Element', 'location', 'HTMLElement', 'React', windowComponent)(
    mod, id => deps[id] || {}, { body: {} }, Element, location, Element, jsx
  );
  let handle;
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const view = scope.run(() => mod.default.setup({}, { emit() {}, expose(api) { handle = api; } }));
  const renderSuggestions = () => {
    mod.default.render.call(vue.proxyRefs(view));
    bindings.slot({ message: chat.session.displayMessages.value.at(-1) });
    return bindings;
  };
  return { chat, view, handle, state, biz, shortcuts, Element, location, renderSuggestions };
}

const settleWindow = () => new Promise(resolve => setImmediate(resolve));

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

test('手动停靠同业务普通会话只切换面板，正在生成的主回答不被中断', async t => {
  const { chat, handle, state } = setupWindow(t);
  await chat.session.send('普通提问');
  const original = chat.session;
  const agent = state.helpers[0].agent;
  agent.isChatting.value = true;
  const first = handle.dock({ alarmId: 'a', bizId: 12, el: { isConnected: true } });
  handle.dock({ alarmId: 'b', bizId: 12, el: { isConnected: true } });
  first.undock();
  assert.equal(chat.session, original);
  assert.equal(agent.isChatting.value, true);
  assert.equal(chat.session.alertContext.value.alarmId, 'b');
  agent.isChatting.value = false;
  await chat.session.send('普通追问');
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.equal(state.chats[1].property?.extra?.context, undefined);
  handle.diagnoseAlert({ alarmId: 'b', bizId: 12 });
  await settleWindow();
  assert.notEqual(state.chats[2].sessionCode, state.chats[0].sessionCode);
  assert.equal(alertFields(state.chats[2].property).alert_id, 'b');
});

for (const action of ['新建', '删除最后一个']) {
  test('告警停靠后' + action + '会话，普通提问不继承告警，再诊断时独立建会话', async t => {
    const { chat, state } = setup(t);
    const target = { alarmId: 'a', bizId: 12 };
    chat.setDockContext(target);
    await chat.ask('诊断', target);
    const session = chat.session;
    if (action === '新建') await session.newChat();
    else await session.deleteSession(session.currentSessionCode.value);
    assert.equal(session.currentSessionCode.value, '');
    assert.equal(session.canDiagnose(), false);
    chat.setDockContext({ ...target, alarmId: 'b' });
    assert.equal(chat.session, session);
    chat.setDockContext(target);
    await session.send('普通问题');
    assert.equal(state.chats.at(-1).property?.extra?.context, undefined);
    assert.equal(session.canDiagnose(), false);
    const ordinary = session.currentSessionCode.value;
    await chat.ask('重新诊断', target);
    assert.notEqual(chat.session.currentSessionCode.value, ordinary);
    assert.equal(chat.session.currentSession.value.sessionName, '分析告警 a');
    assert.equal(alertFields(state.chats.at(-1).property).alert_id, 'a');
  });
}

test('普通会话正在创建时停靠，晚到的创建结果不能变成诊断会话', async t => {
  const { chat, state } = setup(t);
  const pending = deferred();
  state.beforeCreate = () => pending.promise;
  const first = chat.session.send('普通提问');
  await settleWindow();
  const target = { alarmId: 'a', bizId: 12 };
  chat.setDockContext(target);
  pending.resolve();
  await first;
  await chat.ask('诊断', target);
  assert.equal(state.chats.length, 2);
  assert.notEqual(state.chats[1].sessionCode, state.chats[0].sessionCode);
});

test('切到普通历史后改停靠目标，切回旧诊断不会错绑新告警', async t => {
  const { chat, state, client } = setup(t);
  const [old] = seedHistory(state, client, [12]);
  await chat.ask('诊断', { alarmId: 'a', bizId: 12 });
  const first = chat.session.currentSessionCode.value;
  await chat.session.loadHistory();
  await chat.session.switchSession(old.sessionCode);
  chat.setDockContext({ alarmId: 'b', bizId: 12 });
  await chat.session.switchSession(first);
  await chat.session.send('继续');
  assert.equal(state.chats.at(-1).sessionCode, first);
  assert.equal(state.chats.at(-1).property?.extra?.context, undefined);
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
  const dock = handle.dock({ ...alert, el: { isConnected: true }, onClose: () => { closeRequests++; } });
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
  const marker = '\n\n[卡片上下文](#whale-context=' + 'a'.repeat(32) + '.0)';
  const rows = [
    { role: 'user', content: '追问' + marker, duration: 1.25 },
    { role: 'user', content: '例子' + marker + '结束' },
    { role: 'assistant', content: '说明' + marker },
  ];
  state.helpers.at(-1).message.list.value = rows;
  assert.deepEqual(chat.session.displayMessages.value.map(m => m.content), ['追问', rows[1].content, rows[2].content]);
  assert.equal(chat.session.messages.value[0].content, '追问' + marker);
});

test('工具与思考耗时只在展示时舍入，保留亚毫秒精度及原始消息', t => {
  const { chat, state } = setup(t);
  const durations = [1234.567, 59999.75, 0.123456, 25, undefined];
  const rows = durations.map((duration, i) => ({ role: i === 1 ? 'reasoning' : 'tool', duration }));
  state.helpers[0].message.list.value = rows;
  assert.deepEqual(chat.session.displayMessages.value.map(row => row.duration), [1235, 60000, 0.123, 25, undefined]);
  assert.deepEqual(chat.session.messages.value.map(row => row.duration), durations);
});

test('工具按原顺序渲染一次，分组挂载结果不影响原始会话，正文和附件继续交给 SDK', t => {
  const { chat, state, renderSuggestions, handle } = setupWindow(t);
  handle.dock({ alarmId: 'a', bizId: 12, el: { isConnected: true } });
  const toolCalls = ['first', 'second'].map(id => ({ id, function: { name: 'execute_tool' } }));
  const original = { role: 'assistant', status: 'complete', content: '说明', toolCalls, property: { artifacts: [] } };
  state.helpers[0].message.list.value = [original];
  const projected = chat.session.displayMessages.value[0];
  projected.status = 'error';
  projected.toolCalls[1].toolMessage = { error: true };
  const { renderedMessage, calls } = renderSuggestions();
  assert.equal(renderedMessage.content, original.content);
  assert.deepEqual(renderedMessage.property, original.property);
  assert.deepEqual(renderedMessage.toolCalls, []);
  assert.deepEqual(calls.map(call => call.id), ['first', 'second']);
  assert.equal(calls[1].toolMessage.error, true);
  assert.equal(original.status, 'complete');
  assert.equal(original.toolCalls[1].toolMessage, undefined);
});

test('非普通工具保留 SDK 原有渲染', t => {
  const { state, renderSuggestions, handle } = setupWindow(t);
  handle.dock({ alarmId: 'a', bizId: 12, el: { isConnected: true } });
  const toolCalls = [{ id: 'other', function: { name: 'example', function_type: 'skill' } }];
  state.helpers[0].message.list.value = [{ role: 'assistant', toolCalls }];
  const { renderedMessage, calls } = renderSuggestions();
  assert.deepEqual(renderedMessage.toolCalls, toolCalls);
  assert.equal(calls, undefined);
});

test('删除旧轮或删除失败后保留当前建议，删除最后一轮后清理建议', async t => {
  const { chat, state } = setup(t);
  const { message } = state.helpers.at(-1);
  const rows = [1, 2].flatMap(id => [{ role: 'user', id }, { role: 'assistant', id: id + 10 }]);
  message.list.value = rows;
  chat.session.suggestions.value = ['继续'];
  message.deleteMessages = async removed => { message.list.value = message.list.value.filter(m => !removed.includes(m)); };
  await chat.session.handleUserAction({ id: 'delete' }, rows[0]);
  assert.deepEqual(chat.session.suggestions.value, ['继续']);
  const remove = message.deleteMessages;
  message.deleteMessages = async () => { throw Error('failed'); };
  await chat.session.handleUserAction({ id: 'delete' }, rows[2]);
  assert.deepEqual(chat.session.suggestions.value, ['继续']);
  message.deleteMessages = remove;
  await chat.session.handleUserAction({ id: 'delete' }, rows[2]);
  assert.deepEqual(chat.session.suggestions.value, []);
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

test('聊天组件第三个参数不参与会话定位，普通输入仍能发送', async t => {
  const { chat, state } = setup(t);
  await chat.session.send('普通问题', undefined, {});
  assert.equal(state.chats[0].content, '普通问题');
});

test('点击建议直接在当前会话发送一次，保留告警上下文', async t => {
  const { chat, state } = setup(t);
  chat.setDockContext({ alarmId: 'example', bizId: 12 });
  await chat.session.send('查看详情');
  const session = chat.session;
  assert.equal(session.currentSession.value.sessionName, '分析告警 example');
  const code = session.currentSessionCode.value;
  session.suggestions.value = ['下一步'];
  await Promise.all([session.sendSuggestion('下一步'), session.sendSuggestion('下一步')]);
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].content, '下一步');
  assert.equal(state.chats[1].sessionCode, code);
  assert.deepEqual(alertFields(state.chats[1].property), { alert_id: 'example', bk_biz_id: '12' });
  assert.equal(session.inputValue.value, '');
});

test('推荐问题的 Tab 只填写，按钮双击只发一次且输入框不会闪现填充内容', async t => {
  const { chat, handle, state, Element, renderSuggestions } = setupWindow(t);
  handle.dock({ alarmId: 'a', bizId: 12, el: { isConnected: true } });
  await chat.session.send('提问');
  state.helpers[0].message.list.value = [{ role: 'assistant', content: '回答' }];
  chat.session.suggestions.value = ['追问'];
  const { keydown, click } = renderSuggestions();
  const target = new Element();
  target.matches = () => true;
  keydown({ key: 'Tab', target, preventDefault() {}, stopPropagation() {} });
  assert.equal(chat.session.inputValue.value, '追问');
  assert.equal(state.chats.length, 1);
  chat.session.inputValue.value = '';
  const drafts = [];
  const stop = vue.watch(chat.session.inputValue, text => drafts.push(text), { flush: 'sync' });
  await Promise.all([click(), click()]);
  stop();
  assert.deepEqual(drafts, []);
  assert.deepEqual(state.chats.map(call => call.content), ['提问', '追问']);
});

test('已有草稿或过期的追问按钮不会提交消息', async t => {
  const { chat, state } = setup(t);
  await chat.session.send('开始');
  chat.session.suggestions.value = ['新问题'];
  await chat.session.sendSuggestion('旧问题');
  chat.session.inputValue.value = '我的草稿';
  await chat.session.sendSuggestion('新问题');
  assert.equal(state.chats.length, 1);
  assert.equal(chat.session.inputValue.value, '我的草稿');
});

test('日志明细首屏只挂载三个样本，展开保留总数、交互、模式和原始数据', () => {
  const source = fs.readFileSync(path.join(dir, 'log-records-preview.tsx'), 'utf8');
  const output = ts.transpileModule(source, {
    fileName: 'log-records-preview.tsx',
    compilerOptions: { jsx: ts.JsxEmit.React, jsxFactory: 'create', module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  const { createI18n } = require(require.resolve('vue-i18n', { paths: [path.resolve(__dirname, '../src/trace')] }));
  const enUS = load('../../../monitor-pc/lang/trace', {}).default;
  const zhCN = Object.fromEntries(Object.keys(enUS).map(key => [key, key]));
  const i18n = createI18n({ legacy: false, locale: 'zhCN', messages: { zhCN, enUS } });
  new Function('exports', 'require', 'create', output)(mod, id => id === 'vue' ? vue : {
    useI18n: () => i18n.global,
  }, vue.h);
  const preview = mod.createLogPreview({ name: 'LogRecordsCard' });
  const samples = Array.from({ length: 5 }, (_, i) => [{ text: String(i) }]);
  const result = { matchCount: 36, pattern: [{ text: '*' }], samples, series: [] };
  const element = { props: { data: { result }, blockId: 'sample' } };
  const render = preview.setup({ element }, { attrs: { disabled: true }, slots: {} });
  const initial = render();
  assert.match(initial.props.class, /no-pattern/);
  assert.equal(initial.children[0].children, '共匹配到 36 条日志');
  assert.equal(initial.children[2].children, '展开其余 2 条样本');
  i18n.global.locale.value = 'enUS';
  assert.equal(render().children[0].children, 'Matched 36 logs');
  assert.equal(render().children[2].children, 'Show the remaining 2 samples');
  assert.equal(initial.children[1].props.element.props.data.result.samples.length, 3);
  assert.equal(initial.children[1].props.disabled, true);
  assert.equal(initial.children[1].props.element.props.blockId, 'sample');
  assert.equal(samples.length, 5);
  initial.children[2].props.onClick();
  const expanded = render();
  assert.equal(expanded.children[2].props['aria-expanded'], true);
  assert.equal(expanded.children[2].children, 'Collapse samples');
  assert.deepEqual(expanded.children[1].props.element.props.data.result, result);
  expanded.children[2].props.onClick();
  result.pattern = { tokens: [{ text: 'timeout' }] };
  assert.doesNotMatch(render().props.class, /no-pattern/);
  assert.equal(render().children[1].props.element.props.data.result.samples.length, 3);
});

for (const mode of ['current', 'empty', 'other-session', 'other-message', 'reconnected', 'legacy']) {
  test('即时追问仅复用本轮成功返回的建议 ' + mode, async t => {
    const { chat, state } = setup(t);
    await chat.ask('诊断', { alarmId: '42', bizId: 12 });
    const { agent, protocol, message } = state.helpers.at(-1);
    const threadId = chat.session.currentSessionCode.value;
    agent.isChatting.value = true;
    await vue.nextTick();
    message.list.value = [{ role: 'assistant', messageId: 'answer', status: 'complete' }];
    if (mode !== 'legacy') protocol.onMessage({
      type: 'CUSTOM', name: 'monitor.report_suggestions', value: {
        threadId: mode === 'other-session' ? 'other' : threadId,
        messageId: mode === 'other-message' ? 'other' : 'answer',
        questions: mode === 'empty' ? [] : ['即时追问', null, '', '长'.repeat(61)],
      },
    });
    if (mode === 'reconnected') protocol.onStart();
    protocol.onMessage({ type: 'RUN_FINISHED', threadId, outcome: { type: 'success' } });
    agent.isChatting.value = false;
    await settleWindow();
    if (mode === 'empty') {
      assert.deepEqual(chat.session.suggestions.value, []);
      assert.equal(state.calls.some(call => call.url === 'prompt_suggestion/'), false);
      return;
    }
    assert.deepEqual(chat.session.suggestions.value, [mode === 'current' ? '即时追问' : '备用追问']);
    assert.equal(state.calls.filter(call => call.url === 'prompt_suggestion/').length, mode === 'current' ? 0 : 1);
    await chat.session.sendSuggestion(chat.session.suggestions.value[0]);
    assert.equal(state.chats.length, 2);
    assert.equal(state.chats[1].sessionCode, threadId);
    assert.deepEqual(chat.session.suggestions.value, []);
  });
}

test('引用也是草稿，推荐问题不抢发，手动发送保留引用', async t => {
  const { chat, state } = setup(t);
  const { session } = chat;
  await session.send('开始');
  session.suggestions.value = ['下一步'];
  session.cite.value = '选中段落';
  assert.equal(session.canFillSuggestion.value, false);
  await session.sendSuggestion('下一步');
  assert.equal(state.chats.length, 1);
  await session.send('手动补充');
  assert.equal(state.chats[1].property.extra.cite, '选中段落');
  assert.equal(session.cite.value, '');
});

test('发送失败不覆盖等待时新选中的引用', async t => {
  const { chat, state } = setup(t);
  const { session } = chat;
  await session.send('开始');
  session.suggestions.value = ['下一步'];
  state.helpers.at(-1).agent.chat = async () => { throw Error('failed'); };
  const pending = session.sendSuggestion('下一步');
  session.cite.value = '新引用';
  await pending;
  assert.equal(session.cite.value, '新引用');
  assert.equal(session.inputValue.value, '');
});

test('编辑历史追问只保留原来绑定的卡片，清空正文不删除消息', async t => {
  const { chat, state } = setup(t);
  await chat.session.send('开始');
  const { message } = state.helpers.at(-1);
  const marker = '\n\n[卡片上下文](#whale-context=' + 'a'.repeat(32) + '.0)';
  const user = { id: 1, role: 'user', content: '追问' + marker, property: { turn_id: 'old' } };
  message.list.value = [user, { id: 2, role: 'assistant' }];
  message.deleteMessages = async removed => {
    assert.deepEqual(removed.map(row => row.id), [1, 2]);
    message.list.value = message.list.value.filter(row => !removed.includes(row));
  };
  const visible = chat.session.displayMessages.value[0];
  await chat.session.editMessage(visible, '  ');
  assert.equal(message.list.value.length, 2);
  await chat.session.editMessage(visible, '补充' + marker.replace('.0)', '.1)'));
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].content, '补充' + marker);
  assert.equal(state.chats[1].property.turn_id, undefined);
});

test('编辑期间切换会话，不删除新会话消息也不重发', async t => {
  const { chat, state } = setup(t);
  await chat.session.send('开始');
  const { message, session } = state.helpers.at(-1);
  const row = { role: 'user', content: '开始', id: 1 };
  message.list.value = [row];
  let deletes = 0;
  message.deleteMessages = async () => { deletes++; };
  const pending = chat.session.editMessage(row, '改写');
  session.current.value = { sessionCode: 'other' };
  await pending;
  assert.equal(deletes, 0);
  assert.equal(state.chats.length, 1);
});

test('历史追问不改写当前路由，不误拦普通链接或其他页面的锚点', t => {
  const { view, state, Element, location } = setupWindow(t);
  const hash = '#whale-followup=' + 'b'.repeat(32) + '.1';
  for (const [href, blocked] of [
    [hash, true],
    ['#whale-followup=old', true],
    ['#/detail', false],
    ['/other/' + hash, false],
    ['?space=other' + hash, false],
    ['https://example.net/app/' + hash, false],
  ]) {
    const target = new Element();
    target.closest = selector => selector === 'a[href]' ? new URL(href, location) : null;
    const event = new Event('click', { cancelable: true });
    Object.defineProperty(event, 'target', { value: target });
    view.handleLegacyFollowup(event);
    assert.equal(event.defaultPrevented, blocked, href);
    assert.equal(event.cancelBubble, blocked, href);
  }
  assert.equal(state.chats.length, 0);
});

for (const action of ['停止', '切换会话', '新建会话', '切换业务']) {
  test('编辑删除旧轮次期间' + action + '，新提问已保存在原会话，且不会串会话', async t => {
    const { chat, state, client, biz } = setup(t);
    const [source, other] = seedHistory(state, client, [12, 12]);
    await chat.session.init();
    const { message } = state.helpers[0];
    const user = { role: 'user', id: '1', content: '原问题' };
    message.list.value = [user, { role: 'assistant', id: '2' }, { role: 'user', id: '3' }, { role: 'assistant', id: '4' }];
    const release = deferred();
    let deleted;
    message.deleteMessages = async rows => {
      deleted = rows.map(row => row.id);
      message.list.value = message.list.value.filter(row => !rows.includes(row));
      await release.promise;
    };
    const edit = chat.session.editMessage(user, '改写');
    await settleWindow();
    assert.deepEqual(deleted, ['1', '2', '3', '4']);
    const saved = message.list.value[0];
    assert.equal(saved?.id, 'saved');
    let change;
    if (action === '停止') await chat.session.stop();
    if (action === '新建会话') change = chat.session.newChat();
    if (action === '切换会话') change = chat.session.switchSession(other.sessionCode);
    if (action === '切换业务') {
      biz.value = 13;
      chat.reset();
    }
    release.resolve();
    await Promise.all([edit, change]);
    assert.equal(saved?.content, '改写');
    assert.equal(saved.sessionCode, source.sessionCode);
    assert.equal(state.calls.filter(c => c.url === 'session_content/' && c.data.role === 'user').length, 1);
    assert.deepEqual(state.chats.map(c => c.sessionCode), action === '切换业务' ? [] : [source.sessionCode]);
    if (action === '切换会话') assert.deepEqual(chat.session.messages.value, [{ role: 'assistant', sessionCode: other.sessionCode }]);
    if (action === '切换业务' || action === '新建会话') assert.deepEqual(chat.session.messages.value, []);
  });
}

for (const action of ['保存失败', '提前停止']) {
  test('编辑' + action + '时保留原始轮次', async t => {
    const { chat, state, client } = setup(t);
    seedHistory(state, client, [12]);
    await chat.session.init();
    const { message } = state.helpers[0];
    const rows = [{ role: 'user', id: '1' }, { role: 'assistant', id: '2' }];
    message.list.value = rows.slice();
    let deletes = 0;
    message.deleteMessages = async () => { deletes++; };
    state.beforeSave = async () => { throw Error('failed'); };
    const edit = chat.session.editMessage(rows[0], '改写');
    if (action === '提前停止') await chat.session.stop();
    await edit;
    assert.equal(deletes, 0);
    assert.deepEqual(message.list.value, rows);
    assert.equal(state.chats.length, 0);
  });
}

test('删除旧轮次失败时保留原文与已保存的改写，不用混合历史请求补全', async t => {
  const { chat, state, client } = setup(t);
  seedHistory(state, client, [12]);
  await chat.session.init();
  const { message } = state.helpers[0];
  const user = { role: 'user', id: '1', content: '原文' };
  message.list.value = [user, { role: 'assistant', id: '2', content: '原回复' }];
  message.deleteMessages = async () => { throw Error('failed'); };
  await chat.session.editMessage(user, '改写');
  assert.deepEqual(message.list.value.slice(0, 3).map(row => row.content), ['原文', '原回复', '改写']);
  assert.equal(message.list.value.at(-1).status, 'error');
  assert.equal(state.chats.length, 0);
});

async function beginPendingEdit(t, reject = false) {
  const { chat, state, client } = setup(t);
  const [source, other] = seedHistory(state, client, [12, 12]);
  await chat.session.init();
  const main = state.helpers[0];
  const user = { id: '1', role: 'user', content: '原文' };
  main.message.list.value = [user, { id: '2', role: 'assistant' }];
  const release = deferred();
  main.message.deleteMessages = async rows => {
    main.message.list.value = main.message.list.value.filter(row => !rows.includes(row));
    await release.promise;
  };
  let stream;
  state.startStream = helper => {
    stream = helper;
    stream.agent.aborted = false;
    if (reject) throw Error('stream failed');
    stream.agent.isChatting.value = true;
  };
  const edit = chat.session.editMessage(user, '改写');
  await settleWindow();
  return { chat, state, source, other, main, edit, release, stream: () => stream };
}

for (const action of ['切换', '新建', '临时指令']) {
  test('编辑重发期间' + action + '不会中断原回答，迟到的消息和收尾只属于原会话', async t => {
    const { chat, state, other, main, edit, release, stream } = await beginPendingEdit(t);
    const move = action === '切换' ? chat.session.switchSession(other.sessionCode) :
      action === '新建' ? chat.session.newChat() :
      chat.session.openShortcut({ temporary: true, components: [{}] });
    await settleWindow();
    release.resolve();
    await Promise.all([edit, move]);
    const old = stream();
    assert.equal(old.agent.aborted, false);
    assert.equal(old.agent.stopped, undefined);
    const pending = { role: 'assistant', content: '新会话', status: 'pending' };
    main.message.list.value = [pending];
    const requests = state.calls.length;
    old.message.plusMessage({ role: 'assistant', content: '旧会话回答', status: 'complete' });
    old.agent.isChatting.value = false;
    old.protocol.onDone?.();
    await settleWindow();
    assert.deepEqual(chat.session.messages.value, [pending]);
    assert.equal(pending.status, 'pending');
    assert.equal(state.calls.length, requests);
    assert.deepEqual(chat.session.suggestions.value, []);
  });
}

test('手动停靠同业务普通会话不会中断编辑重发流', async t => {
  const { chat, source, edit, release, stream } = await beginPendingEdit(t);
  release.resolve();
  await edit;
  chat.setDockContext({ alarmId: 'a', bizId: 12 });
  assert.equal(chat.session.currentSessionCode.value, source.sessionCode);
  assert.equal(chat.session.messageStatus.value, 'streaming');
  assert.equal(stream().agent.aborted, false);
  stream().message.plusMessage({ role: 'assistant', content: '改写后的回答' });
  assert.equal(chat.session.messages.value.at(-1).content, '改写后的回答');
});

test('编辑流启动失败时封口，允许用户继续提问', async t => {
  const { chat, state, edit, release } = await beginPendingEdit(t, true);
  release.resolve();
  await edit;
  await settleWindow();
  assert.equal(chat.session.messages.value.at(-1).status, 'error');
  await chat.session.send('继续');
  assert.equal(state.chats.at(-1).content, '继续');
});

test('切回仍在重发的会话能看到进行中的回答，停止仅作用于该流', async t => {
  const { chat, main, source, other, edit, release, stream } = await beginPendingEdit(t);
  release.resolve();
  await edit;
  await chat.session.switchSession(other.sessionCode);
  stream().message.plusMessage({ role: 'assistant', status: 'streaming', content: '部分回答' });
  await chat.session.switchSession(source.sessionCode);
  assert.equal(chat.session.messages.value.at(-1).content, '部分回答');
  assert.equal(chat.session.messageStatus.value, 'streaming');
  await chat.session.stop();
  assert.equal(stream().agent.stopped, true);
  assert.equal(main.agent.stopped, undefined);
  assert.equal(chat.session.messageStatus.value, 'complete');
});

test('编辑流重连时会话失效且 SDK 未回调结束，清除生成态并允许继续发送', async t => {
  const { chat, state, edit, release, stream } = await beginPendingEdit(t);
  release.resolve();
  await edit;
  stream().session.current.value = null;
  stream().agent.isChatting.value = false;
  await settleWindow();
  assert.equal(chat.session.messageStatus.value, 'complete');
  assert.equal(chat.session.messages.value.at(-1).status, 'error');
  await chat.session.send('继续');
  assert.equal(state.chats.at(-1).content, '继续');
});

for (const [action, rate] of [['like', 5], ['unlike', 0]]) {
  test('切回重发中的会话后，反馈只提交当前显示的原始提问 ' + action, async t => {
    const { chat, main, source, other, edit, release, stream } = await beginPendingEdit(t);
    const feedback = [];
    main.session.postSessionFeedback = async data => feedback.push(data);
    release.resolve();
    await edit;
    await chat.session.switchSession(other.sessionCode);
    const previous = { role: 'assistant', id: 'previous-answer' };
    main.message.list.value = [{ role: 'user', id: 'previous-user' }, previous];
    await chat.session.switchSession(source.sessionCode);

    const answer = { id: 'answer', role: 'assistant', status: 'streaming' };
    const list = stream().message.list;
    if (action === 'like') {
      stream().message.plusMessage(answer);
    } else {
      // SDK 替换数组后，按原来的下标读取会拿到另一条提问。
      list.value = [{ ...list.value[0], id: 'updated' }, answer];
    }
    chat.session.handleAgentFeedback({ id: action }, [previous], [], '');
    chat.session.handleAgentFeedback({ id: action }, [{ ...answer }], [], '');
    assert.deepEqual(feedback, [{
      sessionCode: source.sessionCode, sessionContentIds: [action === 'like' ? 'saved' : 'updated'],
      rate, labels: [], comment: '',
    }]);
  });
}

test('反馈忽略会话归属不符的提问', async t => {
  const { chat, state, client } = setup(t);
  const [, other] = seedHistory(state, client, [12, 12]);
  await chat.session.init();
  const { session, message } = state.helpers[0];
  const feedback = [];
  session.postSessionFeedback = async data => feedback.push(data);
  const answer = { id: 'answer', role: 'assistant' };
  message.list.value = [{ role: 'user', id: 'user', sessionCode: other.sessionCode }, answer];
  chat.session.handleAgentFeedback({ id: 'like' }, [answer], [], '');
  assert.deepEqual(feedback, []);
});

test('指标卡保留计数原值，纵轴不强制使用百分比', async () => {
  const { MetricSeriesCard } = await import(require.resolve('@blueking/ai-whale-cards', { paths: [dir] }));
  const series = [{ key: 'sample', alias: 'count', datapoints: [[7, 1000], [12, 2000]] }];
  const data = { result: { title: 'count', dimensions: [], series } };
  const render = vue.createApp({}).runWithContext(() => MetricSeriesCard.setup({ data }, { emit() {} }));
  function findChart(node) {
    if (node?.props?.spec?.series) return node.props.spec;
    if (Array.isArray(node?.children)) {
      for (const child of node.children) {
        const chart = findChart(child);
        if (chart) return chart;
      }
    }
  }
  const spec = findChart(render());
  assert.deepEqual(spec.series[0].datapoints, series[0].datapoints);
  assert.notEqual(spec.yAxis?.formatter, 'percent');
});
