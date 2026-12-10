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
  const state = { calls: [], history: [], chats: [], helpers: [], beforeList: null };
  let nonce = 0;
  const ref = vue.shallowRef;
  const sdk = {
    MessageRole: { Assistant: 'assistant', User: 'user', Interrupt: 'interrupt' },
    MessageStatus: { Error: 'error', Pending: 'pending', Streaming: 'streaming' },
    resolveRequestValue: value => typeof value === 'function' ? value() : value,
    useChatHelper({ interceptors }) {
      function request(url, data, method = 'GET') {
        const config = interceptors.request({ url, method, data });
        const bizId = config.params.bk_biz_id;
        state.calls.push({ url, bizId, data });
        return bizId;
      }
      const session = {
        current: ref(null), list: ref([]), hasMore: ref(false), isLoadingMore: ref(false),
        async getSessions() {
          const bizId = request('session/');
          await state.beforeList?.(bizId);
          // The real history endpoint lists sessions by user, including sessions from other spaces.
          session.list.value = state.history.slice();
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
        reset() { session.current.value = null; session.list.value = []; },
      };
      const message = {
        list: ref([]), isListLoading: ref(false),
        async getMessages(sessionCode) {
          request('session_content/', { session_code: sessionCode });
          message.list.value = [{ role: 'assistant', sessionCode }];
        },
        reset() { message.list.value = []; },
      };
      const agent = {
        info: ref(null), isChatting: ref(false),
        async getAgentInfo() { request('agent/info/'); },
        async chat(content, sessionCode, _a, _b, property) {
          request('session_content/', { role: 'user', session_code: sessionCode }, 'POST');
          const bizId = request('chat_completion/', { session_code: sessionCode }, 'POST');
          state.chats.push({ bizId, sessionCode, content, property });
        },
        abortChat() { agent.isChatting.value = false; },
        async stopChat() { agent.isChatting.value = false; },
      };
      const helper = { agent, message, session, onError() {} };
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

test('卡片追问沿用原会话且不注入停靠告警，同业务换告警会新开会话', async t => {
  const { chat, state } = setup(t);
  const first = { alarmId: 'alert-a', bizId: 12 };
  await chat.ask('诊断 A', first);
  chat.setDockContext(first);
  await chat.session.sendCardFollowup('查看这张卡片');
  assert.equal(state.chats.length, 2);
  assert.equal(state.chats[1].bizId, 12);
  assert.equal(state.chats[1].sessionCode, state.chats[0].sessionCode);
  assert.equal(state.chats[1].property?.extra?.context, undefined);

  chat.setDockContext({ alarmId: 'alert-b', bizId: 12 });
  await chat.session.sendCardFollowup('不存在的上一张卡片');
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
