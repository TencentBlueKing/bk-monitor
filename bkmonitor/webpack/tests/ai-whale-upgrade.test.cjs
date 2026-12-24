const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const root = path.resolve(__dirname, '../src/trace');
const sdk = require(require.resolve('@blueking/chat-helper', { paths: [root] }));
// chat-x 的输入框额外区分禁用和停止请求尚未结束的状态。
const chatStatus = { ...sdk.MessageStatus, Disabled: 'disabled', StopLoading: 'stop-loading' };
const vue = require(require.resolve('vue', { paths: [root] }));
const dir = path.join(root, 'components/ai-whale');
const compiled = new Map();
const tick = () => new Promise(resolve => setImmediate(resolve));
const codeOf = (n, biz = 12) => `monitor-${biz}-${String(n).padStart(32, '0')}`;
const session = (n, count = 0, biz = 12) => ({
  session_code: codeOf(n, biz),
  session_content_count: count,
  session_name: `会话${n}`,
  status: 'running',
});
const user = (id, code, content = '问题') => ({
  id,
  session_code: code,
  content,
  role: 'user',
  message_id: `user-${id}`,
  status: 'complete',
});
const answer = (id, code, content = '回答') => ({
  id,
  session_code: code,
  content,
  role: 'assistant',
  message_id: `answer-${id}`,
  status: 'complete',
});
const response = data => Response.json({ code: 0, data });
const failure = (message = '保存失败') => Response.json({ code: 400, message });
const stream = events =>
  new Response(events.map(value => `data: ${JSON.stringify(value)}\n\n`).join(''), {
    headers: { 'Content-Type': 'text/event-stream' },
  });
const reply = (text = '回答', id = 'reply-1') =>
  stream([
    { type: 'RUN_STARTED' },
    { type: 'TEXT_MESSAGE_START', role: 'assistant', messageId: id },
    { type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta: text },
    { type: 'TEXT_MESSAGE_END', messageId: id },
    { type: 'RUN_FINISHED' },
  ]);

const runningStream = req => {
  if (req.url !== 'chat_completion/') return;
  return new Response(
    new ReadableStream({
      start(controller) {
        controller.enqueue(new TextEncoder().encode('data: {"type":"RUN_STARTED"}\n\n'));
      },
    }),
    { headers: { 'Content-Type': 'text/event-stream' } }
  );
};

// Node 中运行真实 Vue 响应式状态、chat-helper 请求拦截器、历史列表控制器和 AG-UI 解析器。
function setup(t, options = {}) {
  let nextId = 100;
  const errors = [],
    events = [],
    helpers = [],
    requests = [],
    unexpected = [];
  const list = options.sessions?.slice() || [];
  const state = { intercept: undefined, hash: {}, bizId: 12 };
  const rows = new Map();
  const calls = (url, method) => requests.filter(req => req.url === url && (!method || req.method === method));
  t.mock.method(globalThis, 'fetch', async (url, config) => {
    const parsed = new URL(url, 'http://localhost');
    const request = {
      url: parsed.pathname.replace(/^\/ai_whale\/chat\//, ''),
      params: Object.fromEntries(parsed.searchParams),
      method: config.method,
      data: config.body ? JSON.parse(config.body) : undefined,
    };
    requests.push(request);
    const result = state.intercept?.(request);
    if (result !== undefined) return result;
    const { url: endpoint, data, method, params } = request;
    if (endpoint === 'agent/info/')
      return response({ agent_type: 'ordinary', conversation_settings: { commands: [] } });
    if (endpoint === 'session/' && method === 'GET') return response(list);
    if (endpoint === 'session/' && method === 'POST') {
      list.unshift({ ...data, session_content_count: 0 });
      return response(list[0]);
    }
    if (endpoint.startsWith('session/')) {
      const code = endpoint.split('/')[1];
      if (method === 'PUT' || endpoint.endsWith('/ai_rename/')) return response({ session_code: code });
      const item = list.find(row => row.session_code === code);
      return item ? response(item) : failure('无权访问');
    }
    if (endpoint === 'session_content/content/') return response(rows.get(params.session_code) || []);
    if (endpoint === 'session_content/') {
      const id = nextId++;
      rows.set(data.session_code, [...(rows.get(data.session_code) || []), { ...data, id }]);
      return response({ id });
    }
    if (endpoint === 'session_content/stop/') return response({ stopped: true });
    if (endpoint === 'session_content/batch_delete/') return response(1);
    if (endpoint === 'chat_completion/') return reply();
    unexpected.push(endpoint);
    return failure('未覆盖的请求');
  });
  const storage = new Map();
  const window = {
    i18n: { t: text => text },
    bk_biz_id: 12,
    username: 'user-a',
    sessionStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
  };
  globalThis.window = { TextDecoderStream };
  t.after(() => {
    delete globalThis.window;
  });
  const deps = {
    vue,
    '@blueking/chat-helper': {
      ...sdk,
      useChatHelper(config) {
        const helper = sdk.useChatHelper(config);
        helpers.push(helper);
        return helper;
      },
    },
    '@blueking/chat-x': { MessageStatus: chatStatus },
    'vue-i18n': { useI18n: () => ({ t: text => text }) },
    'monitor-common/utils/utils': {
      getCookie: () => '',
      random: length => (++nextId).toString(16).padStart(length, '0'),
    },
    'monitor-common/utils/url': { getUrlHashValue: key => state.hash[key] },
    'monitor-pc/i18n/lang': { isEn: false },
    'monitor-pc/utils/promql-detector': { isPromQL: () => true },
  };
  function load(id) {
    if (Object.hasOwn(deps, id)) return deps[id];
    const file =
      id === 'monitor-pc/components/ai-whale/types'
        ? path.resolve(root, '../monitor-pc/components/ai-whale/types.ts')
        : path.join(dir, `${id}.ts`);
    if (!compiled.has(file)) {
      const result = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
      });
      compiled.set(file, new Function('exports', 'require', 'window', result.outputText));
    }
    const exports = {};
    compiled.get(file)(exports, load, window);
    deps[id] = exports;
    return exports;
  }
  const { useAiWhaleChat } = load('./use-ai-whale-chat');
  let scope = vue.effectScope();
  const mount = () => scope.run(() =>
    useAiWhaleChat({
      getBizId: () => state.bizId,
      onEvent: event => events.push(event),
      onError: message => errors.push(message),
      settings: options.settings,
    })
  );
  const chat = mount();
  // 重建整个聊天实例，只保留本标签页的存储和服务端数据。
  const reload = () => {
    scope.stop();
    scope = vue.effectScope();
    return mount();
  };
  t.after(() => {
    scope.stop();
    assert.deepEqual(unexpected, []);
    assert.equal(calls('share/').length, 0);
  });
  return { chat, state, requests, calls, rows, errors, events, helpers, load, list, window, storage, reload };
}

test('默认并发打开只读取一次本业务最近会话，手动新建仍复用空会话并支持强制新建', async t => {
  const { chat, calls, events, rows } = setup(t, { sessions: [session(1, 0, -42), session(2, 6)] });
  rows.set(codeOf(2), [user(1, codeOf(2)), answer(2, codeOf(2))]);
  await Promise.all([chat.session.init(), chat.session.init()]);
  assert.equal(chat.session.currentSessionCode.value, codeOf(2));
  assert.equal(chat.session.messages.value.at(-1).content, '回答');
  assert.equal(calls('session/', 'POST').length, 0);
  assert.equal(calls('session_content/content/').length, 1);
  await chat.session.newChat();
  const code = chat.session.currentSessionCode.value;
  assert.match(code, /^monitor-12-/);
  assert.notEqual(code, codeOf(2));
  assert.equal(calls('session/', 'POST').length, 1);
  await chat.session.newChat();
  assert.equal(chat.session.currentSessionCode.value, code);
  await chat.session.init({ alwaysCreateNewSession: true });
  assert.notEqual(chat.session.currentSessionCode.value, code);
  assert.deepEqual(
    events.map(event => event.type),
    [
      'session-change',
      'session-initialized',
      'ready',
      'new-chat',
      'new-chat-created',
      'session-change',
      'new-chat',
      'new-chat-created',
      'session-change',
    ]
  );
});

test('刷新恢复最后手选的普通会话，临时分析不覆盖，计数滞后仍读取历史且不自动发送', async t => {
  const { chat, reload, calls, rows, storage } = setup(t, { sessions: [session(1), session(2)] });
  const code = codeOf(2);
  rows.set(code, [user(1, code, '一条不应缓存的问题'), answer(2, code, '服务端最新回复')]);
  await chat.session.init();
  await chat.session.switchSession(code);
  await chat.session.newChat({ isTemporary: true });
  assert.notEqual(chat.session.currentSessionCode.value, code);
  const fresh = reload().session;
  await fresh.init();
  assert.equal(fresh.currentSessionCode.value, code);
  assert.equal(fresh.messages.value.at(-1).content, '服务端最新回复');
  assert.equal(calls('session/', 'POST').length, 1);
  assert.equal(calls('chat_completion/').length, 0);
  assert.doesNotMatch(JSON.stringify([...storage]), /不应缓存|服务端最新回复/);
});

test('恢复记录隔离账号和空间，未识别账号、存储被禁用时回到当前业务最近会话', async t => {
  const { chat, window, reload, state, calls, storage } = setup(t, {
    sessions: [session(3, 0, -42), session(1), session(2)],
  });
  await chat.session.init({ initialSessionCode: codeOf(2) });
  const restored = async () => {
    const current = reload().session;
    await current.init();
    return current.currentSessionCode.value;
  };
  state.bizId = -42;
  assert.equal(await restored(), codeOf(3, -42));
  state.bizId = 12;
  window.username = 'user-b';
  assert.equal(await restored(), codeOf(1));
  window.username = '';
  assert.equal(await restored(), codeOf(1));
  window.user_name = 'user-a';
  assert.equal(await restored(), codeOf(2));
  assert.equal(storage.size, 3);
  Object.defineProperty(window, 'sessionStorage', { get() { throw new Error('blocked'); } });
  assert.equal(await restored(), codeOf(1));
  assert.equal(calls('session/', 'POST').length, 0);
});

test('缓存编号不能绕过空间归属或恢复临时会话，损坏数据不影响启动', async t => {
  const { chat, storage, calls, reload } = setup(t, {
    sessions: [session(3, 3, -42), { ...session(2, 1), is_temporary: true }, session(1)],
  });
  await chat.session.init();
  const [[key, saved]] = storage;
  for (const value of ['{', ...[codeOf(3, -42), codeOf(2), 'legacy'].map(code => saved.replace(codeOf(1), code))]) {
    storage.set(key, value);
    const fresh = reload().session;
    await fresh.init();
    assert.equal(fresh.currentSessionCode.value, codeOf(1));
  }
  assert.equal(calls('session_content/content/').length, 0);
});

test('缓存会话不在第一页时按编号校验详情，不为定位它逐页扫描', async t => {
  const { chat, reload, state, rows, calls } = setup(t, { sessions: [session(1), session(2, 2)] });
  const code = codeOf(2);
  rows.set(code, [user(1, code), answer(2, code)]);
  await chat.session.init({ initialSessionCode: code });
  state.intercept = req => req.url === 'session/' && req.method === 'GET'
    ? response({ count: 200, num_pages: 10, page: 1, results: [session(1)] })
    : undefined;
  const fresh = reload().session;
  await fresh.init();
  assert.equal(fresh.currentSessionCode.value, code);
  assert.equal(fresh.messages.value.at(-1).content, '回答');
  assert.equal(calls('session/' + code + '/').length, 1);
  assert.equal(calls('session/', 'GET').length, 2);
});

test('会话被删除或失去权限时跳过失效项，临时网络故障保留定位供重试', async t => {
  const { chat, reload, state, calls, list, errors, rows } = setup(t, {
    sessions: [session(1, 2), session(2, 2), session(3, 2)],
  });
  for (const n of [1, 2, 3]) rows.set(codeOf(n), [user(n, codeOf(n)), answer(n + 3, codeOf(n))]);
  await chat.session.init({ initialSessionCode: codeOf(3) });
  list.pop();
  state.intercept = req => req.params.session_code === codeOf(1)
    ? Response.json({ message: '会话不存在或无权访问' }, { status: 404 })
    : undefined;
  const fresh = reload().session;
  await fresh.init();
  await tick();
  assert.equal(fresh.currentSessionCode.value, codeOf(2));
  assert.deepEqual(errors, []);
  state.intercept = req => req.url === 'session_content/content/' ? failure('网络暂时不可用') : undefined;
  const retry = reload().session;
  await retry.init();
  assert.equal(retry.initFailed.value, true);
  assert.equal(retry.currentSessionCode.value, '');
  state.intercept = undefined;
  await retry.init();
  assert.equal(retry.currentSessionCode.value, codeOf(2));
  assert.deepEqual(errors, ['网络暂时不可用']);
  assert.equal(calls('session/', 'POST').length, 0);
});

test('历史连续拒绝访问时停止自动尝试，不逐个请求整个列表或新建空会话', async t => {
  const { chat, state, errors, calls } = setup(t, { sessions: Array.from({ length: 20 }, (_, n) => session(n, 2)) });
  state.intercept = req => req.url === 'session_content/content/'
    ? Response.json({ code: 403, message: '无权读取' })
    : undefined;
  await chat.session.init();
  await tick();
  assert.equal(chat.session.initFailed.value, true);
  assert.equal(calls('session_content/content/').length, 3);
  assert.equal(calls('session/', 'POST').length, 0);
  assert.deepEqual(errors, ['无权读取']);
});

test('指定编号、关闭自动加载和强制新建优先于恢复记录，新建的空会话也能刷新恢复', async t => {
  const { chat, reload, calls, list } = setup(t, { sessions: [session(1), session(2)] });
  await chat.session.init({ initialSessionCode: codeOf(2) });
  const disabled = reload().session;
  await disabled.init({ loadRecentSessionOnMount: false });
  assert.equal(disabled.currentSessionCode.value, '');
  const explicit = reload().session;
  await explicit.init({ initialSessionCode: codeOf(1) });
  assert.equal(explicit.currentSessionCode.value, codeOf(1));
  const forced = reload().session;
  await forced.init({ alwaysCreateNewSession: true });
  const created = forced.currentSessionCode.value;
  assert.notEqual(created, codeOf(1));
  list.unshift(session(4));
  const fresh = reload().session;
  await fresh.init();
  assert.equal(fresh.currentSessionCode.value, created);
  assert.equal(calls('session/', 'POST').length, 1);
});

for (const forceNew of [false, true]) {
  test('恢复请求迟到且失败，仍执行后来指定的' + (forceNew ? '强制新建' : '会话定位'), async t => {
    const { chat, state, reload, calls, errors, rows } = setup(t, { sessions: [session(1, 2), session(2, 2)] });
    rows.set(codeOf(2), [user(1, codeOf(2)), answer(2, codeOf(2))]);
    const wait = Promise.withResolvers();
    state.intercept = req => req.params.session_code === codeOf(1) ? wait.promise : undefined;
    const loading = chat.session.init();
    await tick();
    assert.equal(calls('session_content/content/').length, 1);
    const choice = chat.session.init(forceNew ? { alwaysCreateNewSession: true } : { initialSessionCode: codeOf(2) });
    wait.resolve(failure('过期请求失败'));
    await Promise.all([loading, choice]);
    const selected = chat.session.currentSessionCode.value;
    assert.equal(chat.session.initialized.value, true);
    assert.equal(calls('session/', 'POST').length, forceNew ? 1 : 0);
    if (forceNew) assert.ok(selected && ![codeOf(1), codeOf(2)].includes(selected));
    else assert.equal(selected, codeOf(2));
    state.intercept = undefined;
    const fresh = reload().session;
    await fresh.init();
    assert.equal(fresh.currentSessionCode.value, selected);
    assert.deepEqual(errors, []);
  });
}

test('删除最后一个普通会话时清除对应定位，删除其他会话不影响当前记录', async t => {
  const { chat, storage } = setup(t, { sessions: [session(1), session(2)] });
  await chat.session.init({ initialSessionCode: codeOf(2) });
  await chat.session.deleteSession(codeOf(1));
  assert.ok([...storage.values()][0].includes(codeOf(2)));
  await chat.session.deleteSession(codeOf(2));
  assert.equal(chat.session.currentSessionCode.value, '');
  assert.equal(storage.size, 0);
});

test('显式编号优先于强制新建，拒绝跨空间和无法判定归属的旧编号，不续传', async t => {
  const { chat, calls, rows, requests, events } = setup(t, { sessions: [session(1), session(2, 2)] });
  rows.set(codeOf(2), [user(2, codeOf(2)), answer(3, codeOf(2))]);
  await chat.session.init({ initialSessionCode: codeOf(2), alwaysCreateNewSession: true });
  assert.equal(chat.session.currentSessionCode.value, codeOf(2));
  assert.equal(chat.session.messages.value.length, 2);
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(calls('session/', 'POST').length, 0);
  const count = requests.length;
  await chat.session.init({ initialSessionCode: codeOf(2, -42) });
  await chat.session.init({ initialSessionCode: 'legacy' });
  assert.equal(chat.session.currentSessionCode.value, codeOf(2));
  assert.equal(requests.length, count);
  assert.equal(events.filter(item => item.type === 'sdk-error' && item.action === 'switchSession').length, 2);
});

test('关闭自动加载后只预取配置和列表，发送才创建，回执与流使用相同逻辑消息 ID', async t => {
  const { chat, events, calls, requests, errors } = setup(t, { settings: { loadRecentSessionOnMount: false } });
  await chat.session.init();
  assert.equal(chat.session.currentSessionCode.value, '');
  assert.equal(calls('session/', 'POST').length, 0);
  await chat.session.send('只在当前业务提问');
  await tick();
  assert.deepEqual(errors, []);
  assert.equal(calls('session/', 'POST').length, 1);
  const saved = calls('session_content/')[0].data;
  assert.ok(saved.message_id);
  assert.equal(calls('chat_completion/')[0].data.messageId, saved.message_id);
  assert.equal(chat.session.messages.value[0].content, '只在当前业务提问');
  assert.equal(chat.session.messages.value.at(-1).content, '回答');
  assert.ok(requests.every(req => req.params.bk_biz_id === '12'));
  assert.deepEqual(
    events.filter(event => /receive-|send-message/.test(event.type)).map(event => event.type),
    ['send-message', 'receive-start', 'receive-text', 'receive-end']
  );
  assert.doesNotMatch(JSON.stringify(events), /只在当前业务提问|回答/);
});

test('保存期间取消，迟到回执只释放本会话预占，下一问仍可正常发送', async t => {
  const { chat, state, calls, errors } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const saved = Promise.withResolvers(),
    started = Promise.withResolvers();
  state.intercept = req => {
    if (req.url === 'session_content/') {
      started.resolve();
      return saved.promise;
    }
  };
  const first = chat.session.send('不应生成');
  await started.promise;
  assert.equal(chat.session.toolsDisabled.value, true);
  const stop = chat.session.stop();
  const again = chat.session.stop();
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(calls('session_content/stop/').length, 0);
  saved.resolve(response({ id: 1 }));
  await Promise.all([first, stop, again]);
  assert.equal(calls('session_content/stop/').length, 1);
  assert.equal(calls('session_content/stop/')[0].data.session_code, codeOf(1));
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(chat.session.toolsDisabled.value, false);
  state.intercept = undefined;
  await chat.session.send('继续发送');
  await tick();
  assert.equal(calls('chat_completion/').length, 1);
  assert.equal(calls('chat_completion/')[0].data.messageId, calls('session_content/')[1].data.message_id);
  assert.deepEqual(errors, []);
});

test('A → B → A 的较早历史请求最后返回，不覆盖最新 A，也不触发历史续传', async t => {
  const { chat, state, calls, errors } = setup(t, { sessions: [session(1, 2), session(2, 2)] });
  await chat.session.init({ loadRecentSessionOnMount: false });
  const reads = [];
  state.intercept = req => {
    if (req.url !== 'session_content/content/') return;
    const deferred = Promise.withResolvers();
    reads.push({ ...deferred, code: req.params.session_code });
    return deferred.promise;
  };
  const go = id => chat.session.switchSession(codeOf(id));
  const a = go(1);
  await tick();
  const b = go(2);
  await tick();
  const final = go(1);
  await tick();
  assert.deepEqual(
    reads.map(r => r.code),
    [codeOf(1), codeOf(2), codeOf(1)]
  );
  reads[2].resolve(response([user(5, codeOf(1), '最新问题'), answer(6, codeOf(1), '最新 A')]));
  await final;
  assert.equal(chat.session.loading.value, false);
  reads[1].resolve(response([answer(2, codeOf(2), '迟到 B')]));
  reads[0].resolve(response([answer(1, codeOf(1), '迟到 A')]));
  await Promise.all([a, b]);
  assert.equal(chat.session.currentSessionCode.value, codeOf(1));
  assert.deepEqual(
    chat.session.messages.value.map(m => m.content),
    ['最新问题', '最新 A']
  );
  assert.equal(calls('chat_completion/').length, 0);
  assert.deepEqual(errors, []);
});

test('打开已完成会话和删除末轮后直接展示已有回答，不额外请求推荐问题', async t => {
  const { chat, rows, requests } = setup(t, { sessions: [session(1, 4)] });
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(2, code, '第一轮'), user(3, code), answer(4, code, '第二轮')]);
  await chat.session.init({ initialSessionCode: code });
  assert.equal(chat.session.displayMessages.value.at(-1).content, '第二轮');
  const beforeDelete = requests.length;
  await chat.session.handleUserAction({ id: 'delete' }, chat.session.messages.value[2]);
  await tick();
  assert.equal(chat.session.displayMessages.value.at(-1).content, '第一轮');
  assert.deepEqual(
    requests.slice(beforeDelete).map(req => req.url),
    ['session_content/batch_delete/']
  );
});

test('批删整轮使用持久用户 ID，删除回滚不会覆盖新回复，切会话后不回写', async t => {
  const { chat, state, calls, rows, errors } = setup(t, { sessions: [session(1, 4), session(2, 1)] });
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(2, code), user(3, code), answer(4, code)]);
  rows.set(codeOf(2), [answer(10, codeOf(2), '另一个会话')]);
  await chat.session.init({ initialSessionCode: code });
  let pending = Promise.withResolvers();
  state.intercept = req => (req.url === 'session_content/batch_delete/' ? pending.promise : undefined);
  const remove = () => chat.session.handleUserAction({ id: 'delete' }, chat.session.messages.value[0]);
  const first = remove();
  await tick();
  assert.deepEqual(calls('session_content/batch_delete/')[0].data.ids.map(Number), [1]);
  assert.deepEqual(
    chat.session.messages.value.map(m => m.id),
    [3, 4]
  );
  await chat.session.send('删除期间的追问');
  await tick();
  pending.resolve(failure('删除失败'));
  await first;
  assert.deepEqual(
    chat.session.messages.value.slice(0, 4).map(m => m.id),
    [1, 2, 3, 4]
  );
  assert.deepEqual(
    chat.session.messages.value.slice(-2).map(m => m.content),
    ['删除期间的追问', '回答']
  );
  assert.deepEqual(errors, ['删除失败']);
  pending = Promise.withResolvers();
  const second = remove();
  await tick();
  await chat.session.switchSession(codeOf(2));
  pending.resolve(failure('旧列表删除失败'));
  await second;
  assert.deepEqual(
    chat.session.messages.value.map(m => m.id),
    [10]
  );
  assert.deepEqual(errors, ['删除失败']);
});

test('补 ID 只更新请求时的行，后加入的同名行以及重新打开的同一会话不会被更新', async t => {
  const { chat, state, helpers, rows } = setup(t, { sessions: [session(1, 2), session(2, 1)] });
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(undefined, code)]);
  await chat.session.init({ initialSessionCode: code });
  const { message } = helpers[0];
  const read = Promise.withResolvers();
  state.intercept = req => (req.url === 'session_content/content/' ? read.promise : undefined);
  const sync = message.syncMessageIds(code);
  message.plusMessage({ role: 'assistant', content: '新行', messageId: 'other', sessionCode: code });
  read.resolve(
    response([
      { ...answer(5, code), message_id: 'answer-undefined' },
      { ...answer(6, code), message_id: 'other' },
    ])
  );
  await sync;
  assert.deepEqual(
    message.list.value.map(m => m.id),
    [1, 5, undefined]
  );
  const late = Promise.withResolvers();
  state.intercept = req => (req.url === 'session_content/content/' ? late.promise : undefined);
  const second = message.syncMessageIds(code);
  state.intercept = undefined;
  await chat.session.switchSession(codeOf(2));
  await chat.session.switchSession(code);
  late.resolve(response([{ ...answer(7, code), message_id: 'answer-undefined' }]));
  await second;
  assert.deepEqual(
    message.list.value.map(m => m.id),
    [1, undefined]
  );
});

test('流中的其他会话快照不会污染当前用户提问或覆盖后续正常回答', async t => {
  const { chat, state, errors } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  state.intercept = req =>
    req.url === 'chat_completion/'
      ? stream([
          { type: 'RUN_STARTED' },
          { type: 'MESSAGES_SNAPSHOT', messages: [user(71, codeOf(2), '其他会话')] },
          { type: 'TEXT_MESSAGE_START', messageId: 'answer-1', role: 'assistant' },
          { type: 'TEXT_MESSAGE_CONTENT', messageId: 'answer-1', delta: '正确回复' },
          { type: 'TEXT_MESSAGE_END', messageId: 'answer-1' },
          { type: 'RUN_FINISHED' },
        ])
      : undefined;
  await chat.session.send('当前问题');
  await tick();
  assert.deepEqual(
    chat.session.messages.value.map(m => m.content),
    ['当前问题', '正确回复']
  );
  assert.deepEqual(errors, []);
});

test('Trace 指令仅在应用上下文可用，保存失败恢复用户填写值，重试复用临时会话', async t => {
  const { chat, state, calls, errors, events } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const ids = () => chat.session.inputShortcuts().map(item => item.id);
  assert.deepEqual(ids(), ['explanation', 'promql_helper']);
  state.hash = { app_name: 'demo', trace_id: '001' };
  assert.deepEqual(ids(), ['explanation', 'promql_helper', 'tracing_analysis']);
  await chat.session.selectShortcut({ id: 'tracing_analysis' });
  const form = () => chat.session.selectedShortcut.value;
  assert.deepEqual(form().formModel, { trace_id: '001' });
  state.intercept = req => (req.url === 'session_content/' ? failure() : undefined);
  await chat.session.submitShortcut({ trace_id: 'edited', bk_biz_id: -42, app_name: 'wrong' });
  await tick();
  assert.deepEqual(form().formModel, { trace_id: 'edited' });
  assert.deepEqual(chat.session.displayMessages.value, []);
  assert.equal(form().components[0].props.modelValue, 'edited');
  assert.deepEqual(errors, ['保存失败']);
  const failures = events.filter(item => item.type === 'sdk-error');
  assert.equal(failures.length, 1);
  assert.equal(failures[0].action, 'send');
  assert.equal(failures[0].source, 'http');
  assert.equal(calls('chat_completion/').length, 0);
  state.intercept = undefined;
  await chat.session.submitShortcut({ trace_id: 'edited', bk_biz_id: -42, app_name: 'wrong' });
  await tick();
  const created = calls('session/', 'POST');
  assert.equal(created.length, 1);
  assert.equal(created[0].data.is_temporary, true);
  const extra = calls('session_content/')[1].data.property.extra;
  assert.equal(extra.command, 'tracing_analysis');
  assert.deepEqual(
    extra.context.map(c => [c.__key, c.__value]),
    [
      ['trace_id', 'edited'],
      ['app_name', 'demo'],
      ['bk_biz_id', 12],
    ]
  );
  assert.deepEqual(
    extra.cite.data.map(item => item.value),
    ['edited']
  );
  assert.equal(form(), null);
  assert.deepEqual(
    chat.session.messages.value.map(m => m.role),
    ['user', 'assistant']
  );
  assert.equal(calls('chat_completion/').length, 1);
});

test('第一次建会话尚未完成即停止时，既不写用户消息也不发停止接口', async t => {
  const { chat, state, calls } = setup(t, { settings: { loadRecentSessionOnMount: false } });
  const saved = Promise.withResolvers(),
    started = Promise.withResolvers();
  state.intercept = req => {
    if (req.url === 'session/' && req.method === 'POST') {
      started.resolve(req.data);
      return saved.promise;
    }
  };
  const send = chat.session.send('取消测试');
  const item = await started.promise;
  const stop = chat.session.stop();
  saved.resolve(response(item));
  await Promise.all([stop, send]);
  assert.equal(calls('session_content/').length, 0);
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(calls('session_content/stop/').length, 0);
  assert.equal(chat.session.toolsDisabled.value, false);
});

test('中途切换时取消待启动的旧轮次，等待释放预占后再切换，不把迟到内容写入新会话', async t => {
  const { chat, state, rows, calls } = setup(t, { sessions: [session(1), session(2, 1)] });
  rows.set(codeOf(2), [answer(2, codeOf(2), '目标历史')]);
  await chat.session.init();
  const saved = Promise.withResolvers(),
    started = Promise.withResolvers();
  state.intercept = req => {
    if (req.url === 'session_content/') {
      started.resolve();
      return saved.promise;
    }
  };
  const first = chat.session.send('旧问题');
  await started.promise;
  const change = chat.session.switchSession(codeOf(2));
  saved.resolve(response({ id: 1 }));
  await Promise.all([first, change]);
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(calls('session_content/stop/').length, 1);
  assert.equal(chat.session.currentSessionCode.value, codeOf(2));
  assert.deepEqual(
    chat.session.messages.value.map(item => item.content),
    ['目标历史']
  );
});

test('用户在等待期间另写草稿或切空间，迟到的失败不会恢复旧表单和引用', async t => {
  const { chat, state, errors } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  for (const changeSpace of [false, true]) {
    const pending = Promise.withResolvers(),
      started = Promise.withResolvers();
    state.intercept = req => {
      if (req.url === 'session_content/') {
        started.resolve();
        return pending.promise;
      }
    };
    await chat.session.selectShortcut({ id: 'promql_helper' });
    const first = chat.session.submitShortcut({ promql: 'sum(up)', user_demand: '看看这段' });
    await started.promise;
    if (changeSpace) {
      state.bizId = -42;
      chat.reset();
    }
    chat.session.setInputContent('另一个草稿');
    chat.session.cite.value = '新的引用';
    pending.resolve(failure());
    await first;
    assert.equal(chat.session.inputValue.value, '另一个草稿');
    assert.equal(chat.session.cite.value, '新的引用');
    assert.equal(chat.session.selectedShortcut.value, null);
  }
  assert.deepEqual(errors, ['保存失败']);
});

test('已保存的指令遇到流错误只显示一次，不恢复表单，不产生第二次发送', async t => {
  const { chat, state, errors, events, calls } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  state.intercept = req =>
    req.url === 'chat_completion/'
      ? stream([{ type: 'RUN_STARTED' }, { type: 'RUN_ERROR', message: '模型不可用' }])
      : undefined;
  await chat.session.selectShortcut({ id: 'explanation' });
  await chat.session.submitShortcut({ content: '帮我看看' });
  await tick();
  assert.equal(chat.session.messages.value.at(-1).content, '模型不可用');
  assert.equal(chat.session.selectedShortcut.value, null);
  assert.deepEqual(errors, []);
  const failures = events.filter(e => e.type === 'sdk-error');
  assert.deepEqual(
    failures.map(e => [e.source, e.action]),
    [['protocol', 'send']]
  );
  assert.doesNotMatch(JSON.stringify(failures), /模型不可用|帮我看看/);
  assert.equal(calls('session_content/').length, 1);
  assert.equal(calls('chat_completion/').length, 1);
});

test('无宿主指令时回退智能体，刷新配置后更新工具和指令，Claw 拦截删除、编辑和重新生成', async t => {
  const { chat, calls, state, load, rows } = setup(t, { settings: { shortcuts: [] }, sessions: [session(1, 2)] });
  const info = type =>
    response({
      agent_type: type,
      conversation_settings: { commands: [{ id: type, name: type }] },
    });
  let type = 'chat';
  state.intercept = req => (req.url === 'agent/info/' ? info(type) : undefined);
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(2, code)]);
  await chat.session.init({ initialSessionCode: code });
  assert.deepEqual(
    chat.session.inputShortcuts().map(item => item.id),
    ['chat']
  );
  assert.equal(chat.session.isClaw.value, false);
  type = 'claw';
  await chat.session.updateAgentInfo();
  assert.deepEqual(
    chat.session.inputShortcuts().map(item => item.id),
    ['claw']
  );
  assert.equal(chat.session.isClaw.value, true);
  const { getMessageTools } = load('./selection-tools');
  const tools = getMessageTools(chat.session.features.value, []);
  assert.deepEqual(
    tools.userMessageTools.map(item => item.id),
    ['edit', 'delete']
  );
  assert.deepEqual(
    tools.updateTools.map(item => item.id),
    ['delete']
  );
  assert.deepEqual(
    tools.messageTools.filter(item => item.hidden).map(item => item.id),
    ['share', 'fork', 'rebuild']
  );
  const [question, result] = chat.session.messages.value;
  await chat.session.editMessage(question, '改写');
  await chat.session.handleAgentAction({ id: 'rebuild' }, [result]);
  await chat.session.handleUserAction({ id: 'delete' }, question);
  assert.equal(calls('session_content/batch_delete/').length, 0);
  assert.equal(calls('session_content/').length, 0);
});

test('默认合并站点指令，同 ID 监控优先，缺必填回到表单，带默认值可直发', async t => {
  const { chat, calls, state } = setup(t, { sessions: [session(1)] });
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          conversation_settings: {
            commands: [
              { id: 'remote-only', name: 'site' },
              { id: 'explanation', name: '冲突指令' },
            ],
          },
        })
      : undefined;
  await chat.session.init();
  const [shortcut] = chat.session.inputShortcuts();
  assert.equal(shortcut.id, 'explanation');
  assert.notEqual(shortcut.name, '冲突指令');
  assert.deepEqual(
    chat.session.inputShortcuts().map(item => item.id),
    ['explanation', 'promql_helper', 'remote-only']
  );
  await chat.session.openShortcut(shortcut, true);
  assert.equal(chat.session.selectedShortcut.value.id, shortcut.id);
  assert.equal(calls('session_content/').length, 0);
  await chat.session.openShortcut({ ...shortcut, components: [{ ...shortcut.components[0], default: 'CPU' }] }, true);
  await tick();
  assert.equal(chat.session.selectedShortcut.value, null);
  assert.equal(calls('session_content/')[0].data.property.extra.cite.data[0].value, 'CPU');
});

test('初始化失败可单独静默，重试成功后正常接收回答', async t => {
  const { chat, state, events, errors } = setup(t, {
    settings: { errorToast: false, ignoreErrors: ['updateAgentInfo'] },
    sessions: [session(1)],
  });
  state.intercept = req => (req.url === 'agent/info/' ? failure('配置失败') : undefined);
  await chat.session.init();
  assert.equal(chat.session.initFailed.value, true);
  assert.equal(chat.session.toolsDisabled.value, true);
  assert.equal(
    events.some(event => event.type === 'ready'),
    false
  );
  assert.equal(await chat.session.updateAgentInfo(), null);
  state.intercept = undefined;
  await chat.session.init();
  assert.equal(chat.session.initFailed.value, false);
  assert.equal(events.filter(event => event.type === 'ready').length, 1);
  await chat.session.send('你好');
  await tick();
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.deepEqual(
    events.filter(item => item.type === 'sdk-error').map(item => item.action),
    ['init']
  );
  assert.deepEqual(errors, []);
  assert.equal(chat.session.messages.value.at(-1).content, '回答');
});

const traceId = 'a'.repeat(32);
const traceUrl = 'https://monitor.example.test/?bizId=12#/trace/home?app_name=whale&sceneMode=trace&search_type=accurate&trace_id=' + traceId + '&incident_query=%7B%7D';
const traceFooter = '[查看小鲸执行链路 ↗](' + traceUrl + ')';
const traceIdFooter = '小鲸执行链路 ID：`' + traceId + '`';

test('提交、流式输出和回填 ID 时复用历史展示行，普通增量不重建消息列表', async t => {
  const { chat, helpers, rows } = setup(t, { sessions: [session(1, 4)] });
  const code = codeOf(1);
  const shortcut = { id: 'query', name: '查询', components: [{ key: 'q', type: 'input', name: '条件' }] };
  rows.set(code, [
    user(1, code, '追问\n\n[卡片上下文](#whale-context=' + traceId + '.1)'),
    answer(2, code, '结论\n\n' + traceFooter),
    { ...user(3, code), property: { extra: { shortcut, command: shortcut.id } } },
    answer(4, code, '分析\n\n' + traceIdFooter),
  ]);
  await chat.session.init();
  const { displayMessages, messages } = chat.session;
  const history = displayMessages.value;
  // chat-x 首次分组时写入 uid，后续以它作为单条消息的渲染 key。
  history.forEach(row => { row.uid = 'view-' + row.id; });
  const checkHistory = () => {
    for (const [index, row] of history.entries()) {
      assert.equal(displayMessages.value[index], row);
      assert.equal(row.uid, 'view-' + row.id);
    }
  };
  const { message } = helpers[0];
  message.plusMessage({ role: 'user', content: '继续', id: 5, sessionCode: code });
  checkHistory();
  message.plusMessage({ role: 'assistant', content: '', messageId: 'reply', status: 'streaming', sessionCode: code });
  const streaming = displayMessages.value;
  streaming.at(-1).uid = 'live';
  const raw = messages.value.at(-1);
  raw.content += '第一段';
  assert.equal(displayMessages.value, streaming);
  assert.equal(streaming.at(-1).content, '第一段');
  raw.content += '第二段\n\n' + traceFooter;
  assert.equal(displayMessages.value.at(-1).content, '第一段第二段');
  raw.status = 'complete';
  raw.id = 6;
  checkHistory();
  assert.equal(displayMessages.value.at(-1).uid, 'live');
  assert.equal(displayMessages.value.at(-1).id, 6);
  assert.equal(displayMessages.value.at(-1).status, 'complete');
  assert.equal(raw.content, '第一段第二段\n\n' + traceFooter);
});

test('保存回执沿用当前提问的渲染标识，连续发送相同内容仍是两条消息', async t => {
  const { chat, state } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const { displayMessages } = chat.session;
  for (const id of [1, 2]) {
    const saved = Promise.withResolvers();
    state.intercept = req => {
      if (req.url === 'session_content/') return saved.promise;
      if (req.url === 'chat_completion/') return reply('回答', 'answer-' + id);
    };
    const sending = chat.session.send('同一提问');
    await tick();
    const question = displayMessages.value.at(-1);
    assert.match(question.id, /^temp_/);
    question.uid = 'pending-' + id;
    saved.resolve(response({ id }));
    await sending;
    await tick();
  }
  assert.deepEqual(
    displayMessages.value.filter(row => row.role === 'user').map(row => [row.id, row.uid]),
    [[1, 'pending-1'], [2, 'pending-2']]
  );
});

test('先过滤后分配 uid 的历史行更新时保留渲染标识，切换会话不复用同名消息', async t => {
  const { chat, rows } = setup(t, { sessions: [session(1, 2), session(2, 2)] });
  for (const id of [1, 2]) {
    rows.set(codeOf(id), [user(1, codeOf(id)), answer(2, codeOf(id), '回答' + id + '\n\n' + traceFooter)]);
  }
  await chat.session.init({ initialSessionCode: codeOf(1) });
  const { displayMessages, messages } = chat.session;
  const old = displayMessages.value.at(-1);
  old.uid = 'first-view';
  const raw = messages.value.at(-1);
  raw.content = '修正\n\n' + traceIdFooter;
  assert.equal(displayMessages.value.at(-1).content, '修正');
  assert.equal(displayMessages.value.at(-1).uid, 'first-view');
  raw.content = '修正后的正文';
  assert.equal(displayMessages.value.at(-1).uid, 'first-view');
  assert.equal(displayMessages.value.at(-1).content, raw.content);
  await chat.session.switchSession(codeOf(2));
  assert.equal(displayMessages.value.at(-1).content, '回答2');
  assert.notEqual(displayMessages.value.at(-1).uid, 'first-view');
});

test('SSE 分段追加的执行链路不进入可见正文，保留卡片和正常业务链接', async t => {
  const { chat, state, calls } = setup(t, { sessions: [session(1)] });
  const body = '[查看业务 Trace](' + traceUrl + ')\n\n```generative_ui\n{"title":"分析结果"}\n```';
  const messageId = 'reply-1';
  state.intercept = req => req.url === 'chat_completion/' ? stream([
    { type: 'RUN_STARTED' },
    { type: 'TEXT_MESSAGE_START', role: 'assistant', messageId },
    { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: body },
    { type: 'TEXT_MESSAGE_CONTENT', messageId, delta: '\n\n' + traceFooter },
    { type: 'TEXT_MESSAGE_END', messageId },
    { type: 'RUN_FINISHED' },
  ]) : undefined;
  await chat.session.send('查看诊断');
  await tick();
  assert.equal(chat.session.displayMessages.value.at(-1).content, body);
  assert.equal(chat.session.messages.value.at(-1).content, body + '\n\n' + traceFooter);
  assert.equal(calls('chat_completion/').length, 1);
});

test('历史回放只移除助手末尾的固定链接或 ID，保留引用、同名文档、原始消息和工具定位', async t => {
  const { chat, rows, calls, load } = setup(t, { sessions: [session(1, 8)] });
  const code = codeOf(1);
  const quoted = '正文\n\n' + traceFooter + '\n\n继续说明';
  const documentLink = '[查看小鲸执行链路 ↗](https://docs.example.test/guide)';
  const original = [
    user(1, code, traceFooter), answer(2, code, quoted),
    user(3, code), answer(4, code, documentLink),
    user(5, code), answer(6, code, '排查结果\r\n\r\n' + traceIdFooter + '\r\n'),
    user(7, code), answer(8, code, '结论\n\n' + traceFooter),
  ];
  rows.set(code, original);
  await chat.session.init();
  const visible = chat.session.displayMessages.value;
  assert.deepEqual(visible.map(row => row.content), [traceFooter, quoted, '问题', documentLink, '问题', '排查结果', '问题', '结论']);
  assert.equal(chat.session.messages.value.at(-1).content, original.at(-1).content);
  assert.deepEqual(load('./selection-tools').collectVisibleTurns(visible, [visible[6]]), [{ question: '问题', answer: '结论' }]);
  await chat.session.handleAgentAction({ id: 'delete' }, [visible[7]]);
  assert.deepEqual(calls('session_content/batch_delete/')[0].data.ids, [7]);
  assert.equal(calls('chat_completion/').length, 0);
});

test('多选只提取当前可见问答，移除卡片协议与内部标记，保持原对话顺序', t => {
  const { load } = setup(t);
  const { collectVisibleTurns, getMessageTools, resolveMessageFeatures } = load('./selection-tools');
  const fence = String.fromCharCode(96).repeat(3);
  const items = [
    { id: 1, role: 'user', content: '首问\n\n[卡片上下文](#whale-context=secret)' },
    { role: 'reasoning', content: '私有推理' },
    { role: 'tool', content: '原始数据' },
    { role: 'assistant', content: `首答\n${fence}generative_ui\n{"token":"private"}\n${fence}` },
    { role: 'assistant', content: '[继续](#whale-followup=private)' },
    { id: 2, role: 'user', content: '跳过' },
    { role: 'assistant', content: '跳过这段' },
    { id: 3, role: 'user', content: '末问' },
    { role: 'assistant', content: '末答<!-- hidden -->' },
  ];
  assert.deepEqual(
    collectVisibleTurns(items, [items.find(item => item.id === 3), { ...items[0], content: '伪造文字' }]),
    [
      { question: '首问', answer: '首答\n继续' },
      { question: '末问', answer: '末答' },
    ]
  );
  const tools = getMessageTools(resolveMessageFeatures(false, {}), [{ id: 'export', name: '导出' }]);
  assert.deepEqual(
    tools.messageTools.filter(x => x.triggerSelection).map(x => x.id),
    ['whale-selection-export']
  );
  assert.equal(tools.userMessageTools, undefined);
});

test('多选清除嵌套、拼接及未闭合注释，保留正文、引用和普通箭头', t => {
  const { load } = setup(t);
  const { collectVisibleTurns } = load('./selection-tools');
  const question = {
    id: 1,
    role: 'user',
    content: [{ type: 'text', text: '前<!--外层<!--内层-->隐藏-->后' }],
    property: { extra: { cite: '引用<!--<!-- -->-->内容' } },
  };
  const items = [
    question,
    { role: 'assistant', content: '开始<!<!--注释-->--隐藏-->结束' },
    { role: 'assistant', content: '**A** --> B，x < y<!--未闭合\n隐藏' },
    { id: 2, role: 'user', content: '<!--仅注释' },
    { role: 'assistant', content: '不应归入上一轮' },
  ];
  assert.deepEqual(collectVisibleTurns(items, [question, items[3]]), [
    { question: '前后\n引用内容', answer: '开始结束\n**A** --> B，x < y' },
  ]);
});

test('分页外显式定位核对详情编号，错回其他空间时保留原会话且不加载其历史', async t => {
  const { chat, state, calls, rows, errors } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const target = codeOf(9);
  let detail = session(9, 1, -42);
  state.intercept = req => (req.method === 'GET' && req.url === `session/${target}/` ? response(detail) : undefined);
  await chat.session.switchSession(target, true);
  assert.equal(chat.session.currentSessionCode.value, codeOf(1));
  assert.equal(calls('session_content/content/').length, 0);
  assert.deepEqual(errors, ['返回的会话与当前请求不一致，请重新打开']);
  detail = session(9, 1);
  rows.set(target, [answer(8, target, '同业务会话')]);
  await chat.session.switchSession(target, true);
  assert.equal(chat.session.currentSessionCode.value, target);
  assert.equal(chat.session.messages.value[0].content, '同业务会话');
  await chat.session.renameSession(target, '改名', true);
  assert.equal(chat.session.currentSession.value.sessionName, '改名');
  await chat.session.renameSession(codeOf(9, -42), '拒绝', true);
  assert.equal(calls(`session/${codeOf(9, -42)}/`, 'PUT').length, 0);
});

const renderModule = ts.transpileModule(fs.readFileSync(path.join(dir, 'ai-whale.tsx'), 'utf8'), {
  fileName: 'ai-whale.tsx',
  compilerOptions: {
    module: ts.ModuleKind.CommonJS,
    target: ts.ScriptTarget.ES2022,
    jsx: ts.JsxEmit.React,
  },
}).outputText;

function headerActions(tree) {
  const header = tree()
    .children.flatMap(node => node?.children || [])
    .find(node => node?.type === 'header');
  return header.children.find(node => node?.props?.class === 'ai-whale-header__actions').children.filter(Boolean);
}

// 通过组件实际的 setup/render 检查传给 chat-x 的属性，不需要启动服务或浏览器。
function setupPanel(t, settings, realFrame = false) {
  const fixture = setup(t, { sessions: [session(1)], settings });
  const { chat, load, state } = fixture;
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const beforeUnmount = [],
    hooks = [],
    notifications = [],
    opened = [];
  const listeners = new Map();
  const window = Object.assign(fixture.window, {
    clearTimeout,
    setTimeout,
    innerWidth: 1600,
    innerHeight: 900,
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    getComputedStyle: () => ({ zIndex: 3 }),
    addEventListener(name, fn) {
      listeners.set(name, fn);
    },
    removeEventListener(name, fn) {
      if (listeners.get(name) === fn) listeners.delete(name);
    },
  });
  const document = Object.assign(new EventTarget(), { body: {}, querySelector: () => null });
  const fullscreen = {
    restores: 0,
    closes: 0,
    close() {
      this.closes++;
    },
    restore() {
      this.restores++;
    },
    start() {},
    dispose() {},
  };
  let timezone = 'Asia/Shanghai';
  let allowed = true;
  const frame = {
    fullScreen: vue.shallowRef(false),
    style: vue.shallowRef({}),
    restore() {},
    hide() {},
    resizeProps: vue.shallowRef({ initialDivide: 560 }),
    animating: vue.shallowRef(false),
    updateFrame: value => opened.push(value),
  };
  const deps = {
    vue: { ...vue, provide() {}, onMounted: fn => hooks.push(fn), onBeforeUnmount: fn => beforeUnmount.push(fn) },
    'vue-i18n': { useI18n: () => ({ t: (key, values) => key.replace('{text}', values?.text), te: () => false }) },
    'monitor-common/utils/timezone': { getTimezone: () => timezone },
    '@blueking/ai-whale-cards': { createDefaultServices: () => ({}), createFormatTime: () => String },
    '@blueking/ai-whale-cards/generative-ui/vue': { createWhaleCardsGenerativeUi: () => ({ registry: {} }) },
    './nimbus': { default: 'Nimbus' },
    '@blueking/chat-x': {
      useToastContainerProvider() {},
      showToast: item => notifications.push(item),
      ChatContainer: 'ChatContainer',
      AiSelection: 'AiSelection',
      MessageRender: { name: 'MessageRender' },
      MessageStatus: chatStatus,
      MessageToolsStatus: { Disabled: 'disabled' },
    },
    'bkui-vue': { Message: item => notifications.push(item) },
    './selection-tools': load('./selection-tools'),
    './shortcuts': load('./shortcuts'),
    './use-ai-whale-chat': { useAiWhaleChat: () => chat },
    './use-window-frame': realFrame
      ? load('./use-window-frame')
      : { RESIZE_EDGES: ['left'], useWindowFrame: () => frame },
    './window-preferences': {
      createAsideFullscreen: () => fullscreen,
      isWhaleShortcut: e => e.key === 'i',
    },
  };
  const React = { createElement: (type, props, ...children) => ({ type, props, children }) };
  const mod = {};
  new Function('exports', 'require', 'window', 'document', 'React', renderModule)(
    mod,
    id => deps[id] || {},
    window,
    document,
    React
  );
  let handle;
  const vm = vue.proxyRefs(
    scope.run(() =>
      mod.default.setup(
        { entryEnabled: true, settings, getBizId: () => state.bizId, canToggle: () => allowed },
        {
          expose: value => {
            handle = value;
          },
          emit() {},
        }
      )
    )
  );
  Object.assign(vm, { settings, getBizId: () => state.bizId });
  hooks.forEach(fn => fn());
  const dispose = () => beforeUnmount.splice(0).forEach(fn => fn());
  t.after(dispose);
  const findNode = (node, type) =>
    node?.type === type
      ? node.props
      : (Array.isArray(node) ? node : node?.children)?.map(item => findNode(item, type)).find(Boolean);
  return {
    ...fixture,
    vm,
    notifications,
    opened,
    listeners,
    document,
    handle,
    dispose,
    state,
    fullscreen,
    render: (type = 'ChatContainer') => findNode(mod.default.render.call(vm), type),
    tree: () => mod.default.render.call(vm),
    setTimezone: value => {
      timezone = value;
    },
    allow: value => {
      allowed = value;
    },
  };
}

test('蓝鲸助手支持机器人按 uin、告警页按 username 打开的企业微信会话，隐藏无效入口', async t => {
  const { handle, window, tree } = setupPanel(t);
  const tabs = [];
  window.open = (...args) => tabs.push(args);
  await handle.open();
  const contact = () => headerActions(tree).find(node => node.props?.['aria-label'] === '联系蓝鲸助手');
  for (const link of [
    'wxwork://message?uin=123456',
    'wxwork://message/?username=BK助手',
    'wxwork://message?username=service',
  ]) {
    handle.setAssistantLink(link);
    assert.ok(contact(), '配置企业微信客服链接后应显示按钮');
    contact().props.onClick();
    assert.deepEqual(tabs.at(-1), [link, '_blank', 'noopener,noreferrer']);
  }
  for (const link of [
    'wxwork://message/',
    'wxwork://message?uin=%20',
    'wxwork://open?uin=123456',
    'wxwork://message/?username=%20',
    'wxwork://open/?username=service',
    'wxwork://message/other?username=service',
    'wxwork://other@message/?username=service',
    'other://message/?username=service',
  ]) {
    handle.setAssistantLink(link);
    assert.equal(contact(), undefined);
  }
});

test('标题栏按配置在分隔线和侧栏之间显示蓝鲸助手，直接打开链接并保留草稿及会话', async t => {
  const { handle, tree, window, vm, render, chat } = setupPanel(t, undefined, true);
  const tabs = [];
  window.open = (...args) => tabs.push(args);
  await handle.open();
  const session = chat.session;
  handle.setInputContent('保留草稿');
  const draft = render().modelValue;
  const contact = () => headerActions(tree).find(node => node.props?.['aria-label'] === '联系蓝鲸助手');
  assert.equal(contact(), undefined);
  for (const link of [' ', 'javascript:alert(1)', 'https://', '/relative', '//example.com/test']) {
    handle.setAssistantLink(link);
    assert.equal(contact(), undefined);
  }
  const url = 'https://example.com/help?from=robot#assistant';
  handle.setAssistantLink(`  ${url}  `);
  const buttons = headerActions(tree);
  assert.equal(
    buttons.some(node => ['缩小高度', '恢复默认尺寸'].includes(node.props?.['aria-label'])),
    false
  );
  assert.equal(buttons.at(-3).props.class, 'ai-whale-header__divider');
  assert.equal(buttons.at(-2).props['aria-label'], '联系蓝鲸助手');
  assert.equal(buttons.at(-1).props['aria-label'], '展开侧栏');
  const button = contact();
  assert.equal(button.type, 'button');
  assert.equal(button.props['v-tippy'].content, '联系蓝鲸助手');
  assert.equal(button.props['v-tippy'].placement, 'bottom');
  assert.equal(button.props['v-tippy'].arrow, false);
  button.props.onClick();
  assert.deepEqual(tabs, [[url, '_blank', 'noopener,noreferrer']]);
  assert.equal(vm.visible, true);
  assert.equal(chat.session, session);
  assert.deepEqual(render().modelValue, draft);
  vm.switchMode('fullScreen');
  assert.ok(contact());
  const el = {
    style: {},
    isConnected: true,
    getRootNode: () => ({}),
    getBoundingClientRect: () => ({ left: 1100, top: 30, width: 500, height: 800 }),
  };
  const dock = handle.dock({ el, alarmId: 'alert', bizId: 12 });
  assert.ok(contact());
  handle.setAssistantLink('');
  assert.equal(contact(), undefined);
  dock.undock();
});

test('聊天容器实收快捷指令、工具限制、草稿和时区，填写或聚焦不会打断或发送', async t => {
  const { chat, helpers, calls, state, handle, vm, render, setTimezone, opened, listeners } = setupPanel(t);
  await handle.open();
  await vue.nextTick();
  assert.deepEqual(
    render().shortcuts.map(x => x.id),
    ['explanation', 'promql_helper']
  );
  assert.equal(render().timezone, 'Asia/Shanghai');
  assert.equal(render().messageToolsStatus, undefined);
  assert.equal(render().supportUpload, false);
  // 未注册业务扩展时，只关闭监控没有接口的按钮，其余顺序和图标全部交给 chat-x。
  assert.deepEqual(render().messageTools, [{ id: 'share', hidden: true }, { id: 'fork', hidden: true }]);
  assert.equal(render().updateTools, undefined);
  assert.equal(render().userMessageTools, undefined);
  state.hash.app_name = 'test';
  listeners.get('hashchange')();
  assert.equal(render().shortcuts.at(-1).id, 'tracing_analysis');
  setTimezone('America/Los_Angeles');
  handle.close();
  await vue.nextTick();
  await handle.open();
  await vue.nextTick();
  assert.equal(render().timezone, 'America/Los_Angeles');
  const agent = helpers[0].agent;
  agent.isChatting.value = true;
  assert.equal(render().messageToolsStatus, 'disabled');
  let focus = 0;
  vm.windowRef = { querySelector: () => ({ focus: () => focus++ }) };
  handle.setCiteText('先保留引用');
  const draft = [[{ type: 'text', text: '可编辑的图表问题' }]];
  handle.setInputContent(draft);
  await handle.focusInput();
  assert.equal(focus, 1);
  assert.equal(render().cite, '先保留引用');
  assert.deepEqual(render().modelValue, draft);
  assert.equal(agent.isChatting.value, true);
  assert.equal(calls('session_content/').length, 0);
  assert.equal(calls('session_content/stop/').length, 0);
  agent.isChatting.value = false;
  assert.equal(chat.session.toolsDisabled.value, false);
  handle.updatePosition(40, 90);
  handle.updateSize(360, 480);
  handle.updatePositionAndSize(0, 60, 450, 550);
  assert.deepEqual(opened, [
    { left: 40, top: 90 },
    { width: 360, height: 480 },
    { left: 0, top: 60, width: 450, height: 550 },
  ]);
});

test('宿主快捷键准入及卸载，只有已注册的业务多选工具能触发回调', async t => {
  const { helpers, handle, chat, listeners, vm, allow, render, dispose } = setupPanel(t);
  const seen = [],
    selected = [];
  const unsubscribe = handle.subscribe(event => seen.push(event.type));
  const event = { key: 'i', preventDefault() {} };
  allow(false);
  listeners.get('keydown')(event);
  assert.equal(vm.visible, false);
  allow(true);
  listeners.get('keydown')(event);
  await chat.session.init();
  await vue.nextTick();
  assert.equal(vm.visible, true);
  const message = helpers[0].message;
  message.plusMessage({
    role: 'user',
    id: 1,
    content: '问题',
    sessionCode: codeOf(1),
    property: {
      extra: {
        cite: { type: 'structured', data: [{ key: '可见参数', value: 'test' }] },
        context: [{ hidden: '不可见参数' }],
      },
    },
  });
  message.plusMessage({ role: 'assistant', id: 2, content: '内容', sessionCode: codeOf(1) });
  const unregister = handle.registerSelectionAction({
    id: 'collect',
    name: '整理',
    onConfirm: rows => selected.push(rows),
  });
  const props = render();
  const custom = props.messageTools.find(item => item.triggerSelection);
  assert.equal(custom.id, 'whale-selection-collect');
  const picked = [props.messages[0]];
  await props.onConfirmShare(picked, { id: 'share', triggerSelection: true });
  assert.equal(selected.length, 0);
  await props.onConfirmShare(picked, custom);
  unregister();
  assert.ok(!render().messageTools.some(item => item.triggerSelection));
  await props.onConfirmShare(picked, custom);
  assert.deepEqual(selected, [[{ question: '问题\n可见参数 test', answer: '内容' }]]);
  assert.deepEqual(seen, ['visible-change', 'selection']);
  unsubscribe();
  listeners.get('keydown')(event);
  await vue.nextTick();
  assert.equal(vm.visible, false);
  assert.equal(seen.length, 2);
  dispose();
  assert.equal(listeners.size, 0);
});

test('流接口 HTTP 失败即使 SDK 按已结束处理也只通知一次，失败正文不进宿主事件', async t => {
  const { chat, state, calls, errors, events } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  state.intercept = req =>
    req.url === 'chat_completion/'
      ? Response.json({ code: 503, message: '测试上游不可用' }, { status: 503 })
      : undefined;
  await chat.session.send('检查失败通知');
  await tick();
  const failures = events.filter(event => event.type === 'sdk-error');
  assert.deepEqual(
    failures.map(event => [event.action, event.source]),
    [['send', 'http']]
  );
  assert.doesNotMatch(JSON.stringify(failures), /测试上游不可用/);
  assert.equal(chat.session.messages.value.at(-1).status, 'error');
  assert.equal(calls('chat_completion/').length, 1);
  assert.deepEqual(errors, []);
});

test('跨业务诊断不显示宿主注册的多选工具，也不接受旧会话的确认事件', async t => {
  const { chat, handle, render } = setupPanel(t);
  await handle.open();
  handle.registerSelectionAction({ id: 'current-scope', name: '整理', onConfirm: assert.fail });
  const custom = render().messageTools.find(tool => tool.id.endsWith('current-scope'));
  assert.ok(custom);
  await chat.ask('跨业务告警', { alarmId: 'another', bizId: -42 });
  await tick();
  const props = render();
  assert.equal(
    props.messageTools.some(tool => tool.id === custom.id),
    false
  );
  assert.ok(!props.messageTools.some(tool => tool.triggerSelection));
  await props.onConfirmShare([props.messages[0]], custom);
});

test('预加载已经开始新建时，显式打开仍以最后一次有效定位为准，不重复建空会话', async t => {
  const { chat, state, rows, calls } = setup(t, { sessions: [session(1, 2), session(2, 1)] });
  const ready = Promise.withResolvers(),
    started = Promise.withResolvers();
  rows.set(codeOf(2), [answer(9, codeOf(2), '最后的会话')]);
  state.intercept = req => {
    if (req.url === 'session/' && req.method === 'POST') {
      started.resolve(req.data);
      return ready.promise;
    }
  };
  const preload = chat.session.init({ alwaysCreateNewSession: true });
  const created = await started.promise;
  const first = chat.session.init({ initialSessionCode: codeOf(1) });
  const last = chat.session.init({ initialSessionCode: codeOf(2) });
  ready.resolve(response(created));
  await Promise.all([preload, first, last]);
  assert.equal(chat.session.currentSessionCode.value, codeOf(2));
  assert.equal(chat.session.messages.value[0].content, '最后的会话');
  assert.equal(calls('session/', 'POST').length, 1);
  assert.equal(calls('session_content/content/').length, 1);
});

for (const [scenario, result, interrupted] of [
  ['仅保存了提问', [], true],
  ['保存了部分正文', [{ status: 'error', content: '已保存的部分内容' }], true],
  ['工具调用尚未返回', [{ status: 'complete', content: '', tool_calls: [{ id: 'tool-1', function: { name: 'query' } }] }], true],
  ['刷新前回复已落库', [{ status: 'complete', content: '完整答案' }], false],
  ['等待用户确认', [{ role: 'interrupt', status: 'pending' }], false],
  ['服务端明确停止', [{ status: 'stop', content: '停止前的正文' }], false],
]) {
  test('生成中刷新，' + scenario + '，不重发也不续传', async t => {
    const { chat, reload, calls, rows, state, storage, errors } = setup(t, { sessions: [session(1), session(2)] });
    const code = codeOf(2);
    await chat.session.init({ initialSessionCode: code });
    state.intercept = runningStream;
    await chat.session.send('本轮用户输入');
    await tick();
    assert.equal(chat.session.toolsDisabled.value, true);
    assert.doesNotMatch(JSON.stringify([...storage]), /本轮用户输入/);
    rows.get(code).push(...result.map(item => ({ ...answer(2, code), ...item })));
    const fresh = reload().session;
    await fresh.init();
    const messages = fresh.displayMessages.value;
    assert.equal(fresh.currentSessionCode.value, code);
    assert.equal(messages[0].content, '本轮用户输入');
    if (result.length) assert.equal(messages[1].content, result[0].content ?? '回答');
    assert.equal(messages.filter(row => row.content === '回复已中断，可重新提问').length, interrupted ? 1 : 0);
    if (interrupted) assert.equal(messages.at(-1).status, 'error');
    else assert.equal(messages.at(-1).status, result[0].status);
    if (result[0]?.tool_calls) assert.equal(messages[1].status, 'stop');
    if (result[0]?.status === 'error') assert.equal(messages[1].status, 'stop');
    assert.equal(fresh.toolsDisabled.value, false);
    assert.equal(calls('session_content/', 'POST').length, 1);
    assert.equal(calls('chat_completion/').length, 1);
    assert.equal(calls('session_content/stop/').length, 0);
    assert.deepEqual(errors, []);
  });
}

test('按后端保存的用户消息编号识别中断，连续刷新仍只提示一次，其他轮次的错误不误报', async t => {
  const { chat, state, rows, reload, calls } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  state.intercept = runningStream;
  await chat.session.send('提问');
  await tick();
  const code = codeOf(1);
  const history = rows.get(code);
  const [{ message_id }] = history;
  history[0].property = { builtin_property: { message_id } };
  delete history[0].message_id;
  history.push({ ...answer(2, code), status: 'error' });
  for (let attempt = 0; attempt < 2; attempt++) {
    const fresh = reload().session;
    await fresh.init();
    assert.deepEqual(fresh.displayMessages.value.map(row => row.content), ['提问', '回答', '回复已中断，可重新提问']);
  }
  history.push(user(3, code), { ...answer(4, code, '其他轮次的错误'), status: 'error' });
  const changed = reload().session;
  await changed.init();
  assert.equal(changed.displayMessages.value.at(-1).content, '其他轮次的错误');
  assert.equal(changed.displayMessages.value.at(-1).status, 'error');
  assert.equal(calls('chat_completion/').length, 1);
});

test('历史里的未完成正文可见，普通失败不误报中断', async t => {
  const { chat, rows, calls } = setup(t, { sessions: [session(1, 2), session(2, 2), session(3, 2)] });
  for (const [n, status] of [[1, 'streaming'], [2, 'pending'], [3, 'error']]) {
    const code = codeOf(n);
    rows.set(code, [user(1, code), { ...answer(2, code, '已有正文'), status }]);
  }
  await chat.session.init();
  for (const n of [1, 2, 3]) {
    await chat.session.switchSession(codeOf(n));
    const messages = chat.session.displayMessages.value;
    assert.equal(messages[1].content, '已有正文');
    assert.ok(!['pending', 'streaming'].includes(messages[1].status));
    assert.equal(messages.length, n === 3 ? 2 : 3);
  }
  assert.equal(calls('chat_completion/').length, 0);
});

test('流已开始后停止只发一次停止请求，并结束接收、恢复工具状态', async t => {
  const { chat, state, events, calls, reload, rows } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  state.intercept = runningStream;
  await chat.session.send('正在生成');
  await tick();
  assert.equal(chat.session.toolsDisabled.value, true);
  assert.equal(events.filter(event => event.type === 'receive-start').length, 1);
  await Promise.all([chat.session.stop(), chat.session.stop()]);
  await tick();
  assert.equal(calls('session_content/stop/').length, 1);
  assert.equal(calls('chat_completion/').length, 1);
  assert.equal(events.filter(event => event.type === 'receive-end').length, 1);
  assert.equal(chat.session.toolsDisabled.value, false);
  assert.equal(chat.session.messages.value.at(-1).role, 'assistant');
  rows.get(codeOf(1)).push({ ...answer(2, codeOf(1), '用户已取消'), status: 'error' });
  const fresh = reload().session;
  await fresh.init();
  assert.equal(fresh.displayMessages.value.at(-1).content, '用户已取消');
  assert.equal(calls('chat_completion/').length, 1);
});

test('已列出的历史读取失败时不把目标留成空会话，重试同一编号可正常加载', async t => {
  const { chat, state, errors, rows, calls } = setup(t, { sessions: [session(1), session(2, 2)] });
  await chat.session.init();
  const code = codeOf(2);
  rows.set(code, [user(2, code), answer(3, code, '重试成功')]);
  state.intercept = req => (req.url === 'session_content/content/' ? failure('暂时无法读取') : undefined);
  await chat.session.switchSession(code, true);
  assert.notEqual(chat.session.currentSessionCode.value, code);
  assert.deepEqual(errors, ['暂时无法读取']);
  state.intercept = undefined;
  await chat.session.switchSession(code, true);
  assert.equal(chat.session.currentSessionCode.value, code);
  assert.equal(chat.session.messages.value.at(-1).content, '重试成功');
  assert.equal(calls('session_content/content/').length, 2);
});

test('划词选择无表单指令只选中标签和引用，普通输入确认后才发送 command', async t => {
  const { chat, state, handle, calls, vm, render, events } = setupPanel(t);
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          conversation_settings: {
            commands: [{ id: 'summarize', name: '总结' }],
            predefined_questions: ['看看负载', '看看负载', ''],
          },
        })
      : undefined;
  await handle.open();
  await vue.nextTick();
  const selection = render('AiSelection');
  assert.deepEqual(selection.excludeSelectors, ['.ai-whale-window']);
  assert.deepEqual(render().menuSources, [{ type: 'prompt', name: '看看负载', content: '看看负载', id: 'prompt-0' }]);
  const item = selection.shortcuts.find(row => row.id === 'summarize');
  let focused = 0;
  vm.windowRef = { querySelector: () => ({ focus: () => focused++ }) };
  await selection.onSelectShortcut(item, '选中的指标');
  assert.equal(focused, 1);
  assert.equal(render().selectedShortcut.id, 'summarize');
  assert.equal(render().cite, '选中的指标');
  assert.equal(calls('session_content/').length, 0);
  assert.equal(events.find(event => event.type === 'shortcut-click').source, 'popup');
  await render().onSendMessage('归纳最近一小时');
  await tick();
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.content, '归纳最近一小时');
  assert.deepEqual(saved.property.extra, { command: 'summarize', cite: '选中的指标' });
  assert.equal(render().selectedShortcut.id, 'summarize');
  assert.equal(chat.session.cite.value, '');
  assert.doesNotMatch(JSON.stringify(events), /选中的指标|归纳最近一小时/);
});

test('选择指令不打断生成，关闭表单不丢草稿，真正提交清空草稿和旧引用', async t => {
  const { chat, helpers, calls, events } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const current = chat.session;
  current.inputValue.value = '旧草稿';
  current.cite.value = '旧引用';
  helpers[0].agent.isChatting.value = true;
  await current.selectShortcut({ id: 'explanation' });
  assert.equal(events.at(-1).source, 'main');
  assert.equal(helpers[0].agent.isChatting.value, true);
  assert.equal(calls('session_content/stop/').length, 0);
  await current.closeShortcut();
  assert.equal(current.inputValue.value, '旧草稿');
  assert.equal(current.cite.value, '旧引用');
  helpers[0].agent.isChatting.value = false;
  await current.selectShortcut({ id: 'explanation' });
  await current.submitShortcut({ content: '本次解读' });
  await tick();
  assert.equal(current.cite.value, '');
  assert.equal(current.inputValue.value, '');
  await current.send('新的问题');
  await tick();
  assert.equal(calls('session_content/')[1].data.property?.extra?.cite, undefined);
});

test('无表单指令保存失败恢复引用和选中状态，可删掉指令只保留问题', async t => {
  const { chat, state, calls } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  const current = chat.session;
  await current.openShortcut({ id: 'custom', name: '解释', components: [] }, false, '选区');
  current.setInputContent('解释一下');
  state.intercept = req => (req.url === 'session_content/' ? failure() : undefined);
  await current.send('解释一下');
  assert.equal(current.selectedShortcut.value.id, 'custom');
  assert.equal(current.inputValue.value, '解释一下');
  assert.equal(current.cite.value, '选区');
  await current.closeShortcut();
  state.intercept = undefined;
  await current.send('解释一下');
  await tick();
  assert.deepEqual(calls('session_content/')[1].data.property.extra, { cite: '选区' });
});

test('回填字段和必填字段互相独立，站点别名、行数、数值边界和默认值都能生效', async t => {
  const { chat, state, calls, errors } = setup(t, { sessions: [session(1)] });
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          conversation_settings: {
            commands: [
              {
                id: 'site',
                name: '诊断',
                alias: '站点诊断',
                enable_fill_back: true,
                fill_back_component_key: 'context',
                form_model: { level: 2 },
                components: [
                  { type: 'textarea', key: 'context', name: '上下文', rows: 7, required: false },
                  { type: 'number', key: 'level', name: '级别', min: 1, max: 3, required: true },
                ],
              },
            ],
          },
        })
      : undefined;
  await chat.session.init();
  const shortcut = chat.session.inputShortcuts().find(row => row.id === 'site');
  await chat.session.openShortcut(shortcut, false, '选中内容');
  const form = chat.session.selectedShortcut.value;
  assert.equal(form.alias, '站点诊断');
  assert.equal(form.components[0].props.rows, 7);
  assert.equal(form.components[0].formItemProps.required, false);
  assert.equal(form.components[1].formItemProps.required, true);
  assert.equal(form.components[1].props.max, 3);
  assert.deepEqual(form.formModel, { context: '选中内容', level: 2 });
  await chat.session.submitShortcut({ level: '  ' });
  await chat.session.submitShortcut({ level: 5 });
  assert.equal(errors.length, 2);
  assert.equal(calls('session_content/').length, 0);
  await chat.session.submitShortcut(form.formModel);
  await tick();
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.property.extra.cite.title, '站点诊断');
  assert.equal(saved.property.extra.context[0].__value, '选中内容');
});

test('历史指令下线后使用原轮次快照重发，隐藏的业务 ID 不允许表单或历史覆盖', async t => {
  const { chat, rows, calls } = setup(t, { sessions: [session(1, 2)] });
  const code = codeOf(1);
  const shortcut = {
    id: 'offline',
    name: '旧指令',
    alias: '旧表单',
    components: [
      { type: 'input', key: 'old_key', name: '原字段', required: true },
      { type: 'input', key: 'bk_biz_id', name: '业务', hide: true, default: 999 },
    ],
  };
  const extra = {
    command: 'offline',
    shortcut,
    context: [
      { __key: 'old_key', __value: '原输入' },
      { __key: 'bk_biz_id', __value: -42 },
    ],
  };
  rows.set(code, [{ ...user(1, code), property: { extra } }, answer(2, code)]);
  await chat.session.init({ initialSessionCode: code });
  const target = chat.session.displayMessages.value[0];
  assert.deepEqual(
    target.property.extra.shortcut.components.map(field => field.key),
    ['old_key']
  );
  assert.deepEqual(target.property.extra.shortcut.formModel, { old_key: '原输入' });
  assert.equal(chat.session.messages.value[0].property.extra.shortcut.components.length, 2);
  await chat.session.editShortcutMessage(target, { old_key: '重发', bk_biz_id: 55 });
  await tick();
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.content, '旧指令');
  assert.equal(saved.property.extra.command, 'offline');
  assert.deepEqual(
    saved.property.extra.context.map(item => item.__value),
    ['重发', 12]
  );
  assert.equal(saved.property.extra.cite.title, '旧表单');
});

test('会话和划词开关独立，关闭会话入口仍能建立内部会话，刷新时更新有效配置', async t => {
  const { state, handle, render, chat, calls } = setupPanel(t, { prompts: ['宿主预设'] });
  let enabled = false;
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          agent_name: '站点',
          agent_type: 'claw',
          conversation_settings: {
            enable_chat_session: enabled,
            enable_word_selection_popup: !enabled,
            predefined_questions: ['站点预设'],
          },
        })
      : undefined;
  await handle.open();
  await vue.nextTick();
  assert.equal(chat.session.enableChatSession.value, false);
  assert.ok(render('AiSelection'));
  assert.equal(chat.session.currentSessionCode.value, codeOf(1));
  assert.equal(render().menuSources[0].content, '宿主预设');
  enabled = true;
  const info = await handle.updateAgentInfo();
  assert.equal(info.agentType, 'claw');
  assert.equal(info.enableChatSession, true);
  assert.equal(info.enableWordSelectionPopup, false);
  assert.equal(render('AiSelection'), undefined);
  assert.equal(calls('session/', 'POST').length, 0);
});

test('宿主显式指令不合并默认菜单，路由切换和会话开关不突破宿主限制', async t => {
  const custom = { id: 'only', name: '仅宿主', components: [] };
  const { chat, state } = setup(t, { settings: { shortcuts: [custom], enableChatSession: false, enablePopup: false } });
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          conversation_settings: {
            enable_chat_session: true,
            enable_word_selection_popup: true,
            commands: [{ id: 'site', name: '站点' }],
          },
        })
      : undefined;
  await chat.session.init();
  assert.deepEqual(
    chat.session.inputShortcuts().map(item => item.id),
    ['only']
  );
  assert.equal(chat.session.enablePopup.value, false);
  assert.equal(chat.session.enableChatSession.value, false);
});

test('悬浮球点击只打开，异步拦截、重复点击和准入撤销都不会误开', async t => {
  let before = () => false;
  const { vm, render, allow, calls } = setupPanel(t, {
    nimbusPosition: { right: 8, bottom: 76 },
    nimbusSize: 58,
    beforeNimbusClick: () => before(),
  });
  const nimbus = render('Nimbus');
  assert.equal(nimbus.size, 58);
  assert.equal(nimbus.position.bottom, 76);
  await nimbus.onClick();
  assert.equal(vm.visible, false);
  const wait = Promise.withResolvers();
  let count = 0;
  before = () => {
    count++;
    return wait.promise;
  };
  const first = nimbus.onClick();
  await nimbus.onClick();
  assert.equal(count, 1);
  allow(false);
  wait.resolve(true);
  await first;
  assert.equal(vm.visible, false);
  allow(true);
  before = () => true;
  await nimbus.onClick();
  await nimbus.onClick();
  assert.equal(vm.visible, true);
  assert.equal(calls('session/', 'POST').length, 0);
});

test('默认消息渲染隔离用户工具更新，复用回调时仍执行对应行最新的操作', async t => {
  const { render, handle } = setupPanel(t);
  await handle.open();
  const draw = props => render()['v-slots'].message(props);
  const first = user(1, codeOf(1));
  const second = user(3, codeOf(1));
  const actions = [];
  const bindings = (message, version) => ({
    message,
    onAction: tool => actions.push([version, tool.id]),
    onInputConfirm: async text => actions.push([version, text]),
    onShortcutConfirm: async values => actions.push([version, values.key]),
  });
  const original = draw(bindings(first, '旧回调'));
  const other = draw(bindings(second, '第二行'));
  const disabled = draw({ ...bindings(first, '第一行'), messageToolsStatus: 'disabled' });
  for (const key of ['onAction', 'onInputConfirm', 'onShortcutConfirm']) {
    assert.equal(original.props[key], disabled.props[key]);
    assert.notEqual(original.props[key], other.props[key]);
  }
  assert.equal(disabled.props.messageToolsStatus, 'disabled');
  assert.equal(original.props.onAction({ id: 'delete' }), 1);
  await other.props.onInputConfirm('编辑提问');
  await original.props.onShortcutConfirm({ key: '指令' });
  assert.deepEqual(actions, [['第一行', 'delete'], ['第二行', '编辑提问'], ['第一行', '指令']]);
  const reply = answer(2, codeOf(1));
  const before = draw(bindings(reply, '开始'));
  const after = draw({ ...bindings(reply, '结束'), messageToolsStatus: 'disabled' });
  assert.deepEqual(before.props, after.props);
  assert.equal(before.children, null);
  const onInterruptResume = () => {};
  assert.equal(draw({ message: { role: 'interrupt' }, onInterruptResume }).props.onInterruptResume, onInterruptResume);
});

test('渲染扩展只交给当前业务，跨空间诊断期间停用头部、欢迎区、代码、消息与侧栏扩展', async t => {
  const { vm, render, handle } = setupPanel(t);
  const active = [];
  const mark = key => () => {
    active.push(key);
    return { key };
  };
  vm.renderers = {
    headerLeft: mark('headerLeft'),
    headerActions: mark('headerActions'),
    welcome: mark('welcome'),
    codeHeader: mark('codeHeader'),
    message: mark('message'),
    getSideRenderComponent: mark('side'),
    getSideTabRenderComponent: mark('tab'),
    onCustomTabChange: mark('custom'),
  };
  await handle.open();
  await vue.nextTick();
  const props = render();
  props['v-slots'].welcome({});
  props['v-slots'].codeHeader({ token: [], language: 'js' });
  props['v-slots'].message({ message: {} });
  props.getSideRenderComponent();
  props.getSideTabRenderComponent();
  props.onCustomTabChange();
  assert.deepEqual(active, [
    'headerLeft',
    'headerActions',
    'welcome',
    'codeHeader',
    'message',
    'side',
    'tab',
    'custom',
  ]);
  active.length = 0;
  handle.diagnoseAlert({ alarmId: 'x', bizId: -42 });
  await tick();
  const foreign = render();
  assert.equal(foreign.getSideRenderComponent, undefined);
  assert.equal(foreign.getSideTabRenderComponent, undefined);
  assert.equal(foreign.onCustomTabChange, undefined);
  assert.equal(foreign['v-slots'].welcome, undefined);
  assert.equal(foreign['v-slots'].codeHeader, undefined);
  assert.deepEqual(active, []);
});

test('宿主富文本按节点复制，可重复传入同一数组，外部修改不改变已填入草稿', async t => {
  const { handle, render } = setupPanel(t);
  await handle.open();
  await vue.nextTick();
  const draft = [
    [
      { type: 'text', text: '第一次' },
      { type: 'tag', data: { label: '旧标签', value: 'v' } },
    ],
  ];
  handle.setInputContent(draft);
  const first = render().modelValue;
  draft[0][0].text = '第二次';
  draft[0][1].data.label = '新标签';
  assert.equal(first[0][0].text, '第一次');
  assert.equal(first[0][1].data.label, '旧标签');
  handle.setInputContent(draft);
  assert.deepEqual(render().modelValue, draft);
  assert.notEqual(render().modelValue, first);
});

test('切走刚发送过的会话后，过期的列表计数不会禁用重命名或把非空会话复用', async t => {
  const { chat, calls, rows } = setup(t, { sessions: [session(1, 0), session(2, 2)] });
  const current = chat.session;
  rows.set(codeOf(2), [user(3, codeOf(2)), answer(4, codeOf(2))]);
  await current.init();
  await current.send('新问题');
  await tick();
  await current.switchSession(codeOf(2));
  assert.ok(current.sessions.value.find(row => row.sessionCode === codeOf(1)).sessionContentCount > 0);
  await current.newChat();
  assert.notEqual(current.currentSessionCode.value, codeOf(1));
  assert.equal(calls('session/', 'POST').length, 1);
});

test('自动命名主动失败提示，首轮后台失败静默；URL 过滤规则在两条报错路径都生效', async t => {
  const { chat, state, errors, events } = setup(t, {
    sessions: [session(1)],
    settings: { ignoreRequestErrors: [/agent\/info\//g] },
  });
  await chat.session.init();
  state.intercept = req => {
    if (req.url.endsWith('/ai_rename/')) return failure('自动命名不可用');
    if (req.url === 'agent/info/') return failure('配置失败');
  };
  await chat.session.send('开始');
  await tick();
  assert.deepEqual(errors, []);
  await chat.session.autoRenameSession(codeOf(1));
  assert.deepEqual(errors, ['自动命名不可用']);
  await chat.session.updateAgentInfo();
  await chat.session.updateAgentInfo();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(errors, ['自动命名不可用']);
  assert.equal(events.filter(item => item.type === 'sdk-error' && item.action === 'updateAgentInfo').length, 0);
});

test('跨业务诊断隔离宿主菜单、过滤器和上个业务的划词，只保留主动引用，退出恢复', async t => {
  const seen = [];
  const settings = {
    shortcuts: [{ id: 'local', name: '仅当前业务', components: [] }],
    prompts: ['当前页面提示'],
    shortcutFilter: (row, text) => {
      seen.push([row.id, text]);
      return true;
    },
  };
  const { state, chat, handle, render, vm } = setupPanel(t, settings);
  state.intercept = req =>
    req.url === 'agent/info/'
      ? response({
          conversation_settings: {
            commands: [
              { id: 'remote', name: '站点' },
              { id: 'ai-whale-cite', name: '重名' },
            ],
            predefined_questions: ['站点问题'],
          },
        })
      : undefined;
  await handle.open();
  const local = render('AiSelection');
  local.onSelectionChange('上个业务的选择');
  local['onUpdate:visible'](true);
  assert.ok(render().shortcuts.some(item => item.id === 'local'));
  assert.equal(render().menuSources[0].content, '当前页面提示');
  seen.length = 0;
  handle.diagnoseAlert({ alarmId: 'id', bizId: -42 });
  await tick();
  assert.equal(vm.selectionText, '');
  const foreign = render('AiSelection');
  assert.equal(foreign.visible, false);
  assert.deepEqual(
    foreign.shortcuts.map(item => item.id),
    ['ai-whale-cite']
  );
  assert.equal(render().menuSources[0].content, '站点问题');
  assert.ok(render().shortcuts.some(item => item.id === 'remote'));
  assert.ok(render().shortcuts.every(item => !['local', 'ai-whale-cite'].includes(item.id)));
  await local.onSelectShortcut(local.shortcuts[1], '旧菜单');
  assert.equal(render().selectedShortcut, null);
  assert.equal(render().cite, '');
  await foreign.onSelectShortcut(foreign.shortcuts[0], '主动选择');
  assert.equal(render().cite, '主动选择');
  assert.equal(chat.session.bizId, -42);
  assert.equal(await handle.updateAgentInfo(), null);
  assert.deepEqual(seen, []);
  handle.close();
  await handle.open();
  assert.equal(chat.session.bizId, 12);
  assert.equal(render().cite, '');
  assert.equal(render().shortcuts[0].id, 'local');
});

test('无表单指令直接发送也带划词，业务字段无论是否声明隐藏都不接收外部值', async t => {
  const item = {
    id: 'only-biz',
    name: '业务分析',
    formModel: { bk_biz_id: 44 },
    components: [{ key: 'bk_biz_id', name: '业务', type: 'number', default: -42 }],
  };
  const { handle, calls, render } = setupPanel(t, { shortcuts: [item] });
  await handle.open();
  await handle.sendShortcut(item, '直接分析内容');
  await tick();
  const direct = calls('session_content/')[0].data;
  assert.equal(direct.content, '业务分析');
  assert.equal(direct.property.extra.command, item.id);
  assert.equal(direct.property.extra.cite, '直接分析内容');
  assert.equal(direct.property.extra.context[0].__value, 12);
  await handle.selectShortcut(item, '待确认内容');
  assert.deepEqual(render().selectedShortcut.components, []);
  await render().onSendMessage('按当前业务查');
  await tick();
  const selected = calls('session_content/')[1].data;
  assert.equal(selected.property.extra.cite, '待确认内容');
  assert.equal(selected.property.extra.context[0].bk_biz_id, 12);
  assert.equal(item.formModel.bk_biz_id, 44);
});

test('列表重新取得非空计数后，其他标签页已有消息的会话不会被标为空', async t => {
  const { chat, helpers, list } = setup(t, { sessions: [session(1)] });
  await chat.session.init();
  assert.equal(chat.session.sessions.value[0].sessionContentCount, 0);
  list[0].session_content_count = 6;
  await helpers[0].session.getSessions();
  assert.equal(chat.session.sessions.value[0].sessionContentCount, 6);
});

function dockPanel(handle, alarmId = 'alert') {
  const el = {
    style: {},
    isConnected: true,
    getRootNode: () => ({}),
    getBoundingClientRect: () => ({ left: 1100, top: 30, width: 500, height: 800 }),
  };
  return handle.dock({ el, alarmId, bizId: 12 });
}

test('窗口模式样式不覆盖 chat-x 的发送图标、输入框、消息和卡片', () => {
  const sheet = require('postcss-scss').parse(fs.readFileSync(path.join(dir, 'ai-whale.scss'), 'utf8'));
  sheet.walkRules(rule => {
    const selectors = [];
    for (let node = rule; node; node = node.parent) {
      if (node.selector) selectors.unshift(node.selector);
    }
    const selector = selectors.join(' ');
    assert.doesNotMatch(selector, /\.send-message-icon/);
    if (/\.is-(docked|full-screen)\b/.test(selector)) {
      assert.doesNotMatch(selector, /\.(?:ai-chat-|chat-input|ai-slash-input|ai-message-|ai-assistant-|ai-generative-)/);
    }
  });
});

test('发送、生成和停止期间切换停靠，沿用同一输入框配置、消息和操作，不重复请求', async t => {
  const { handle, chat, vm, render, state, calls } = setupPanel(t, undefined, true);
  await handle.open();
  const initial = render();
  const current = chat.session;
  const sending = Promise.withResolvers();
  state.intercept = req => req.url === 'session_content/' ? sending.promise : runningStream(req);
  const request = initial.onSendMessage('提问');
  const pending = render().messageStatus;
  dockPanel(handle);
  await vue.nextTick();
  sending.resolve(response({ id: 1 }));
  assert.equal(pending, 'pending');
  assert.equal(render().placeholder, initial.placeholder);
  assert.equal(render().onSendMessage, initial.onSendMessage);
  assert.equal(render().onStopSending, initial.onStopSending);
  assert.equal(render().onStopStreaming, initial.onStopStreaming);
  assert.deepEqual(render().shortcuts, initial.shortcuts);
  await request;
  await tick();
  assert.equal(render().messageStatus, 'streaming');
  const messages = render().messages;
  handle.setInputContent('下一条草稿');
  vm.switchMode('float');
  await vue.nextTick();
  assert.equal(render().messages, messages);
  assert.equal(render().messageStatus, 'streaming');
  dockPanel(handle);
  const stopping = render().onStopSending();
  assert.equal(render().messageStatus, 'stop-loading');
  vm.switchMode('fullScreen');
  assert.equal(render().messageStatus, 'stop-loading');
  await stopping;
  assert.equal(render().messageStatus, 'complete');
  assert.equal(render().modelValue, '下一条草稿');
  assert.equal(chat.session, current);
  assert.equal(calls('chat_completion/').length, 1);
  assert.equal(calls('session_content/stop/').length, 1);
  assert.equal(calls('session_content/').length, 1);
});

test('诊断草稿保存失败后跨模式重试保留原告警，清空草稿后普通消息不继承告警', async t => {
  const { handle, vm, chat, state, render, calls } = setupPanel(t, undefined, true);
  await handle.open();
  state.intercept = runningStream;
  await render().onSendMessage('已有问题');
  await tick();
  await chat.ask('诊断 A', { alarmId: 'a', bizId: 12 });
  dockPanel(handle, 'b');
  await render().onStopSending();
  assert.equal(render().modelValue, '诊断 A');
  state.intercept = req => req.url === 'session_content/' ? failure() : undefined;
  await render().onSendMessage(render().modelValue);
  vm.switchMode('float');
  assert.equal(render().modelValue, '诊断 A');
  state.intercept = undefined;
  await render().onSendMessage(render().modelValue);
  await tick();
  dockPanel(handle, 'b');
  await render().onSendMessage('普通问题');
  const entries = calls('session_content/').map(req => req.data.property?.extra?.context);
  assert.deepEqual(entries[1].map(field => [field.__key, field.__value]), [['alert_id', 'a'], ['bk_biz_id', '12']]);
  assert.deepEqual(entries[2], entries[1]);
  assert.equal(entries.length, 4);
  assert.equal(entries[3], undefined);
});

test('直接停靠也恢复内容侧栏的全屏偏好，切换窗口模式不重复申请或退出', async t => {
  const { handle, vm, chat, fullscreen } = setupPanel(t, undefined, true);
  dockPanel(handle);
  await chat.session.init();
  await vue.nextTick();
  assert.equal(fullscreen.restores, 1);
  vm.switchMode('float');
  await vue.nextTick();
  dockPanel(handle);
  await vue.nextTick();
  assert.equal(fullscreen.restores, 1);
  assert.equal(fullscreen.closes, 0);
  handle.close();
  await vue.nextTick();
  assert.equal(fullscreen.closes, 1);
});

test('窗口渲染八个可拖边角，实际操作左上角会发事件，整窗全屏无手柄，停靠只留左边', async t => {
  const { handle, vm, listeners, tree, chat } = setupPanel(t, undefined, true);
  const changes = [];
  handle.subscribe(event => changes.push(event));
  await handle.open();
  const edges = () => {
    const found = [];
    const walk = node => {
      if (Array.isArray(node)) return node.forEach(walk);
      if (!node?.props) return;
      if ([node.props.class].flat().join(' ').split(' ').includes('ai-whale-window__resize')) found.push(node.props);
      walk(node.children);
    };
    walk(tree());
    return found;
  };
  handle.updatePositionAndSize(200, 150, 640, 520);
  const handles = edges();
  assert.equal(handles.length, 8);
  const target = {
    addEventListener() {},
    removeEventListener() {},
    setPointerCapture() {},
    hasPointerCapture: () => false,
  };
  handles
    .find(item => item.key === 'top-left')
    .onPointerdown({
      currentTarget: target,
      button: 0,
      pointerId: 5,
      clientX: 200,
      clientY: 150,
      preventDefault() {},
    });
  listeners.get('pointermove')({ pointerId: 5, clientX: 160, clientY: 115 });
  listeners.get('pointerup')({ pointerId: 5 });
  assert.deepEqual(
    changes.slice(-2).map(event => event.type),
    ['resizing', 'resize-stop']
  );
  assert.deepEqual(changes.at(-1).rect, { left: 160, top: 115, width: 680, height: 555 });
  const current = chat.session;
  vm.switchMode('fullScreen');
  assert.equal(edges().length, 0);
  const el = {
    style: {},
    isConnected: true,
    getRootNode: () => ({}),
    getBoundingClientRect: () => ({ left: 1100, top: 30, width: 500, height: 800 }),
  };
  const dock = handle.dock({ el, alarmId: 'alert', bizId: 12 });
  assert.equal(edges().length, 1);
  assert.match(edges()[0].class, /is-left is-dock/);
  assert.equal(chat.session, current);
  dock.undock();
  vm.switchMode('float');
  vm.setAsideCollapsed(false);
  handle.close();
  await handle.open();
  assert.equal(vm.asideCollapsed, true);
  assert.equal(vm.frame.style.value.width, '680px');
  assert.equal(chat.session, current);
});

function pressEscape(document, overrides = {}) {
  const event = Object.assign(new Event('keydown', { bubbles: true, cancelable: true }), { key: 'Escape' }, overrides);
  document.dispatchEvent(event);
  return event;
}

test('整窗全屏短暂提示 Esc，退出恢复原浮窗几何和草稿，有告警侧边栏入口也不自动停靠', async t => {
  const { handle, vm, tree, chat, document, calls } = setupPanel(t, undefined, true);
  await handle.open();
  handle.registerSidebar({ alarmId: 'a', bizId: 12, onOpen: () => assert.fail('浮窗不应自动停靠') });
  handle.updatePositionAndSize(80, 100, 640, 540);
  handle.setInputContent('先不发');
  const original = chat.session;
  const draft = original.inputValue.value;
  const rect = vm.frame.style.value;
  const hint = () => tree().children.flatMap(node => node?.children || [])
    .find(node => node?.props?.class === 'ai-whale-window__fullscreen-hint');
  assert.equal(hint(), undefined);
  assert.equal(pressEscape(document).defaultPrevented, false);
  t.mock.timers.enable({ apis: ['setTimeout'] });
  vm.switchMode('fullScreen');
  assert.equal(hint().props.role, 'status');
  assert.equal(hint().props.style.animationDuration, '2500ms');
  const [label] = hint().children;
  assert.equal(label.type, 'i18n-t');
  assert.equal(label.props.keypath, '按 {0} 退出全屏模式');
  assert.equal(label.children[0].type, 'kbd');
  assert.deepEqual(label.children[0].children, ['Esc']);
  t.mock.timers.tick(1500);
  vm.switchMode('fullScreen');
  t.mock.timers.tick(1000);
  assert.equal(hint(), undefined);
  assert.equal(vm.windowMode, 'fullScreen');
  const event = pressEscape(document);
  assert.equal(event.defaultPrevented, true);
  assert.equal(event.cancelBubble, true);
  assert.equal(vm.windowMode, 'float');
  assert.deepEqual(vm.frame.style.value, rect);
  assert.equal(vm.visible, true);
  assert.equal(chat.session, original);
  assert.deepEqual(chat.session.inputValue.value, draft);
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(calls('session_content/stop/').length, 0);
  vm.switchMode('fullScreen');
  assert.ok(hint());
  pressEscape(document);
  assert.equal(hint(), undefined);
});

test('从告警侧边栏全屏后按 Esc 重新停靠到原告警，不重发提问或清空输入', async t => {
  const { handle, vm, chat, document, calls, render } = setupPanel(t, undefined, true);
  await handle.open();
  const alert = { alarmId: 'a', bizId: 12 };
  let mounts = 0;
  const mount = () => {
    mounts++;
    const el = {
      style: {},
      isConnected: true,
      getRootNode: () => ({}),
      getBoundingClientRect: () => ({ left: 1040, top: 50, width: 560, height: 850 }),
    };
    return handle.dock({ ...alert, el, onClose: () => { el.isConnected = false; } });
  };
  handle.registerSidebar({ ...alert, onOpen: mount });
  const first = mount();
  const original = chat.session;
  original.setInputContent('告警草稿');
  const draft = original.inputValue.value;
  assert.equal(pressEscape(document).defaultPrevented, false);
  vm.switchMode('fullScreen');
  assert.equal(vm.windowMode, 'fullScreen');
  assert.deepEqual(render().modelValue, draft);
  pressEscape(document);
  first.undock();
  assert.equal(mounts, 2);
  assert.equal(vm.windowMode, 'sidebar');
  assert.equal(vm.frame.fullScreen.value, false);
  assert.equal(vm.showFullscreenHint, false);
  assert.equal(chat.session, original);
  assert.deepEqual(original.inputValue.value, draft);
  assert.equal(calls('chat_completion/').length, 0);
  await render().onSendMessage('告警草稿');
  assert.equal(calls('session_content/')[0].data.property?.extra?.context, undefined);
  vm.switchMode('float');
  vm.switchMode('fullScreen');
  pressEscape(document);
  assert.equal(vm.windowMode, 'float');
  assert.equal(mounts, 2);
});

test('全屏期间原告警关闭或注册被替换，Esc 只回浮窗，不使用新停靠位', async t => {
  const { handle, vm, document, chat } = setupPanel(t, undefined, true);
  await handle.open();
  const alert = { alarmId: 'a', bizId: 12, onOpen: () => assert.fail('不能复用过期的停靠关系') };
  const el = {
    style: {},
    isConnected: true,
    getRootNode: () => ({}),
    getBoundingClientRect: () => ({ left: 1040, top: 50, width: 560, height: 850 }),
  };
  const original = chat.session;
  for (const next of [null, alert, { ...alert, alarmId: 'b', bizId: 15 }]) {
    const registration = handle.registerSidebar(alert);
    handle.dock({ el, alarmId: alert.alarmId, bizId: alert.bizId });
    vm.switchMode('fullScreen');
    registration.unregister();
    if (next) handle.registerSidebar(next);
    pressEscape(document);
    assert.equal(vm.windowMode, 'float');
    assert.equal(chat.session, original);
  }
});

test('Esc 优先处理子层、输入法及浏览器全屏，隐藏或卸载的小鲸不接管按键', async t => {
  const { handle, vm, document, dispose } = setupPanel(t);
  await handle.open();
  vm.switchMode('fullScreen');
  for (const extra of [{ isComposing: true }, { keyCode: 229 }, { repeat: true }, { ctrlKey: true }, { key: 'Enter' }]) {
    assert.equal(pressEscape(document, extra).defaultPrevented, false);
  }
  const consumed = Object.assign(new Event('keydown', { cancelable: true }), { key: 'Escape' });
  consumed.preventDefault();
  document.dispatchEvent(consumed);
  document.fullscreenElement = {};
  assert.equal(pressEscape(document).defaultPrevented, false);
  document.fullscreenElement = null;
  document.webkitFullscreenElement = {};
  assert.equal(pressEscape(document).defaultPrevented, false);
  document.webkitFullscreenElement = null;
  for (const overlay of ['.ai-image-preview', '.ai-diagnosis-interactive-value__menu']) {
    document.querySelector = selector => selector.split(', ').includes(overlay) ? {} : null;
    let closed = false;
    document.addEventListener('keydown', () => { closed = true; }, { once: true });
    const event = pressEscape(document);
    assert.ok(closed);
    assert.equal(event.defaultPrevented, false);
    assert.equal(event.cancelBubble, true);
  }
  document.querySelector = () => null;
  assert.equal(vm.windowMode, 'fullScreen');
  vm.selectionVisible = true;
  pressEscape(document);
  assert.equal(vm.selectionVisible, false);
  vm.renameVisible = true;
  pressEscape(document);
  assert.equal(vm.renameVisible, false);
  vm.historyVisible = true;
  pressEscape(document, { composedPath: () => [{ closest: selector => selector.includes('is-editing') }] });
  assert.equal(vm.historyVisible, true);
  pressEscape(document);
  assert.equal(vm.historyVisible, false);
  for (const menu of ['moreMenu', 'modeMenu']) {
    vm[menu + 'Visible'] = true;
    vm[menu + 'Ref'] = { hide: () => { vm[menu + 'Visible'] = false; } };
    pressEscape(document);
    assert.equal(vm[menu + 'Visible'], false);
  }
  assert.equal(vm.windowMode, 'fullScreen');
  handle.close();
  assert.equal(vm.showFullscreenHint, false);
  assert.equal(pressEscape(document).defaultPrevented, false);
  await handle.open();
  assert.equal(vm.showFullscreenHint, true);
  dispose();
  assert.equal(pressEscape(document).defaultPrevented, false);
});

test('首次展示只在加载完成后恢复一次侧栏全屏，普通切换历史不重复申请', async t => {
  const { handle, state, fullscreen } = setupPanel(t);
  let finish;
  state.intercept = req =>
    req.url === 'agent/info/'
      ? new Promise(resolve => {
          finish = resolve;
        })
      : undefined;
  const ready = handle.open();
  await tick();
  const during = fullscreen.restores;
  finish(response({ conversation_settings: {} }));
  await ready;
  await vue.nextTick();
  assert.equal(during, 0);
  assert.equal(fullscreen.restores, 1);
  await handle.addNewSession({ force: true });
  await vue.nextTick();
  assert.equal(fullscreen.restores, 1);
  handle.close();
  await vue.nextTick();
  await handle.open();
  await vue.nextTick();
  assert.equal(fullscreen.restores, 2);
});

test('表单主动清空必填默认值时拦截提交，允许 0、false 与多选数组', async t => {
  const { chat, calls, errors } = setup(t, { sessions: [session(1)] });
  const current = chat.session;
  await current.init();
  const item = {
    id: 'mixed',
    name: '检查配置',
    components: [
      { type: 'select', key: 'group', name: '分组', default: 'all', required: true },
      { type: 'number', key: 'level', name: '等级', min: 0, default: 0, required: true },
      { type: 'switcher', key: 'flag', name: '开关' },
      { type: 'checkboxGroup', key: 'items', name: '范围' },
    ],
  };
  await current.openShortcut(item);
  await current.submitShortcut({ group: undefined });
  await current.submitShortcut({ group: null });
  assert.equal(errors.length, 2);
  assert.equal(calls('session_content/').length, 0);
  const initial = current.selectedShortcut.value.formModel;
  assert.deepEqual(initial, { group: 'all', level: 0, flag: false, items: [] });
  await current.submitShortcut({ ...initial, items: ['a', 'b'] });
  await tick();
  const extra = calls('session_content/')[0].data.property.extra;
  assert.deepEqual(
    extra.context.map(field => field.__value),
    ['all', 0, false, ['a', 'b']]
  );
});

test('回显历史时读取 chat-x 表单字段描述、类型与默认值，缺失必填项不删除原轮次', async t => {
  const { chat, rows, calls } = setup(t, { sessions: [session(1, 2)] });
  const code = codeOf(1);
  const shortcut = {
    id: 'saved',
    name: '原指令',
    components: [
      {
        key: 'group',
        type: 'select',
        formItemProps: { label: '分组', required: true },
        props: { modelValue: 'group1', options: [{ label: '一组', value: 'group1' }] },
      },
    ],
  };
  rows.set(code, [{ ...user(1, code), property: { extra: { command: 'saved', shortcut } } }, answer(2, code)]);
  await chat.session.init({ initialSessionCode: code });
  const target = chat.session.displayMessages.value[0];
  const field = target.property.extra.shortcut.components[0];
  assert.equal(field.formItemProps.label, '分组');
  assert.equal(field.formItemProps.required, true);
  assert.equal(field.props.modelValue, 'group1');
  assert.deepEqual(field.props.options, shortcut.components[0].props.options);
  await chat.session.editShortcutMessage(target, { group: '' });
  assert.equal(calls('session_content/batch_delete/').length, 0);
  assert.equal(calls('session_content/').length, 0);
});

test('删除最后一轮再切走，列表保留本地确认的空状态，服务端后续回填新计数时采用新值', async t => {
  const { chat, rows, helpers, list } = setup(t, { sessions: [session(1, 2), session(2, 2)] });
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(2, code)]);
  rows.set(codeOf(2), [user(3, codeOf(2)), answer(4, codeOf(2))]);
  await chat.session.init({ initialSessionCode: code });
  await chat.session.handleUserAction({ id: 'delete' }, chat.session.messages.value[0]);
  await chat.session.switchSession(codeOf(2));
  const count = () => chat.session.sessions.value.find(row => row.sessionCode === code).sessionContentCount;
  assert.equal(count(), 0);
  list[0].session_content_count = 4;
  await helpers[0].session.getSessions();
  assert.equal(count(), 4);
});

test('Trace 和 Profiling 业务入口走实际预填表单，切换入口保留当前会话，均不隐式发送', async t => {
  const { handle, render, load, chat, calls, window } = setupPanel(t);
  await handle.open();
  const before = chat.session.currentSessionCode.value;
  window.__BK_WEWEB_DATA__ = { aiWhale: handle, enableAiAssistant: true };
  const fileName = path.join(root, 'components/ai-blueking-icon/ai-blueking-icon.tsx');
  const code = ts.transpileModule(fs.readFileSync(fileName, 'utf8'), {
    fileName,
    compilerOptions: { jsx: ts.JsxEmit.React, module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const mod = {};
  new Function('exports', 'require', 'window', 'React', code)(
    mod,
    id => (id.endsWith('.scss') ? {} : load(id)),
    window,
    { createElement: vue.h }
  );
  const icon = props => mod.default.setup(props)();
  icon({ shortcutId: 'tracing_analysis', fillBackFieldMap: { trace_id: 'trace-x', app_name: 'demo' } }).props.onClick();
  await tick();
  assert.deepEqual(render().selectedShortcut.formModel, { trace_id: 'trace-x' });
  await render().onShortcutClose();
  icon({
    shortcutId: 'profiling_analysis',
    onGetFillBackFieldMap: () => ({ query_params: '{"service":"test"}' }),
  }).props.onClick();
  await tick();
  assert.deepEqual(render().selectedShortcut.formModel, { query_params: '{"service":"test"}' });
  assert.equal(chat.session.currentSessionCode.value, before);
  assert.equal(calls('session/', 'POST').length, 0);
  assert.equal(calls('session_content/').length, 0);
  assert.equal(calls('chat_completion/').length, 0);
});

test('消息操作按智能体能力和宿主配置分别收紧，刷新后旧回调也不能绕过限制', async t => {
  const settings = {
    features: {
      messageEdit: true,
      messageCopy: { assistant: false },
      messageFeedback: { like: false },
      messageDelete: { user: false },
    },
  };
  const { render, handle, state, rows, list, calls, requests, chat, load } = setupPanel(t, settings);
  const code = codeOf(1);
  list[0].session_content_count = 2;
  rows.set(code, [user(1, code), answer(2, code)]);
  const hidden = tools => (tools || []).filter(tool => tool.hidden).map(tool => tool.id);
  await handle.open();
  const old = render();
  assert.deepEqual(hidden(old.userMessageTools), ['delete']);
  assert.deepEqual(hidden(old.messageTools), ['share', 'fork', 'copy']);
  assert.deepEqual(hidden(old.updateTools), ['like']);
  let capabilities = { msg_edit: false, msg_rebuild: false, msg_delete: false };
  state.intercept = req => req.url === 'agent/info/' ? response({ agent_type: 'ordinary', capabilities }) : undefined;
  await handle.updateAgentInfo();
  assert.deepEqual(hidden(render().userMessageTools), ['edit', 'delete']);
  assert.deepEqual(hidden(render().messageTools), ['share', 'fork', 'copy', 'rebuild']);
  assert.deepEqual(hidden(render().updateTools), ['like', 'delete']);
  const [question, result] = old.messages;
  const count = requests.length;
  await old.onUserInputConfirm(question, '改写');
  await old.onUserAction({ id: 'delete' }, question);
  await old.onAgentAction({ id: 'delete' }, [result]);
  await old.onAgentAction({ id: 'rebuild' }, [result]);
  await old.onAgentAction({ id: 'like' }, [result]);
  old.onAgentFeedback({ id: 'like' }, [result], [], '');
  assert.equal(requests.length, count);
  capabilities = { msg_edit: true };
  await handle.updateAgentInfo();
  assert.deepEqual(hidden(render().userMessageTools), ['delete']);
  assert.deepEqual(hidden(render().messageTools), ['share', 'fork', 'copy']);
  assert.deepEqual(hidden(render().updateTools), ['like']);
  const { getMessageTools } = load('./selection-tools');
  const native = getMessageTools(chat.session.features.value, [{ id: 'sample', name: '操作' }], true);
  assert.deepEqual(native.features.messageDelete, { assistant: true, user: false });
  assert.equal(native.features.messageShare, false);
  assert.equal(native.features.sessionFork, false);
  assert.deepEqual(native.messageTools.map(tool => tool.id), ['whale-selection-sample']);
  await render().onAgentAction({ id: 'delete' }, [result]);
  assert.equal(calls('session_content/batch_delete/').length, 1);
});

test('新增会话、历史、重命名与自动生成可以独立隐藏，菜单为空时不展示入口', async t => {
  const settings = vue.reactive({ showHistoryIcon: false, dropdownMenuConfig: { showRename: false } });
  const { tree, vm, handle } = setupPanel(t, settings);
  await handle.open();
  const labels = () => headerActions(tree).map(item => item.props?.['aria-label']).filter(Boolean);
  assert.ok(labels().includes('当前已是新会话'));
  assert.ok(!labels().includes('历史会话'));
  assert.equal(vm.showRename, false);
  assert.equal(vm.showAutoGenerate, true);
  settings.showNewChatIcon = false;
  settings.showHistoryIcon = true;
  settings.dropdownMenuConfig = { showAutoGenerate: false };
  assert.ok(!labels().includes('当前已是新会话'));
  assert.ok(labels().includes('历史会话'));
  assert.equal(vm.showRename, true);
  assert.equal(vm.showAutoGenerate, false);
  settings.dropdownMenuConfig.showRename = false;
  const menuCount = () => tree().children.flatMap(node => node?.children || [])
    .find(node => node?.type === 'header').children[0].children.filter(Boolean).length;
  const empty = menuCount();
  settings.dropdownMenuConfig = {};
  assert.ok(menuCount() > empty);
  settings.showMoreIcon = false;
  assert.equal(menuCount(), empty);
});

test('保存过程中切走，写入失败只在原会话恢复草稿和指令，不带回旧引用', async t => {
  const { chat, state } = setup(t, {
    sessions: [session(1), session(2)],
    settings: { loadRecentSessionOnMount: false },
  });
  const current = chat.session;
  await current.init();
  const shortcut = { id: 'custom', name: '解释', components: [] };
  current.setInputContent('尚未分配会话的预填');
  await current.openShortcut(shortcut, false, '预填引用');
  await current.switchSession(codeOf(1));
  assert.equal(current.inputValue.value, '');
  assert.equal(current.selectedShortcut.value, null);
  assert.equal(current.cite.value, '');
  current.setInputContent('等待保存');
  await current.openShortcut(shortcut, false, '本次引用');
  const save = Promise.withResolvers();
  state.intercept = req => req.url === 'session_content/' ? save.promise : undefined;
  const sending = current.send('等待保存');
  await tick();
  const change = current.switchSession(codeOf(2));
  save.resolve(failure());
  await Promise.all([sending, change]);
  assert.equal(current.inputValue.value, '');
  assert.equal(current.selectedShortcut.value, null);
  assert.equal(current.cite.value, '');
  await current.switchSession(codeOf(1));
  assert.equal(current.inputValue.value, '等待保存');
  assert.equal(current.selectedShortcut.value.id, 'custom');
  assert.equal(current.cite.value, '');
});

test('按会话恢复富文本、无表单标签和表单修改，引用和草稿均不写入浏览器存储', async t => {
  const { chat, storage, reload, rows, state } = setup(t, { sessions: [session(1, 2), session(2, 2)] });
  const current = chat.session;
  for (const code of [codeOf(1), codeOf(2)]) rows.set(code, [user(1, code), answer(2, code)]);
  await current.init();
  const rich = [[{ type: 'text', text: '第一份草稿' }, { type: 'tag', data: { name: '富文本标签' } }]];
  current.setInputContent(rich);
  await current.openShortcut({ id: 'custom', name: '指令', components: [] }, false, '仅限当前的引用');
  await current.switchSession(codeOf(2));
  assert.equal(current.cite.value, '');
  assert.equal(current.inputValue.value, '');
  assert.equal(current.selectedShortcut.value, null);
  current.setInputContent('另一份草稿');
  await current.selectShortcut({ id: 'explanation' });
  const field = current.selectedShortcut.value.components[0];
  field.props.onVnodeUpdated({ props: { modelValue: '手填内容' } });
  await current.switchSession(codeOf(1));
  assert.deepEqual(current.inputValue.value, rich);
  assert.equal(current.selectedShortcut.value.id, 'custom');
  assert.equal(current.cite.value, '');
  await current.closeShortcut();
  current.setInputContent('');
  state.intercept = req => req.url === 'session_content/content/' ? failure() : undefined;
  await current.switchSession(codeOf(2));
  state.intercept = undefined;
  await current.switchSession(codeOf(2));
  assert.equal(current.inputValue.value, '另一份草稿');
  assert.equal(current.selectedShortcut.value.formModel.content, '手填内容');
  await current.switchSession(codeOf(1));
  assert.equal(current.inputValue.value, '');
  assert.equal(current.selectedShortcut.value, null);
  assert.doesNotMatch(JSON.stringify([...storage]), /草稿|标签|引用|custom|手填内容|explanation/);
  const fresh = reload().session;
  await fresh.init({ initialSessionCode: codeOf(2) });
  assert.equal(fresh.inputValue.value, '');
  assert.equal(fresh.selectedShortcut.value, null);
});

test('无表单指令连续生效，引用只使用一次，首次保存后生成标题不依赖流结束', async t => {
  const { chat, state, calls } = setup(t, { sessions: [session(1), session(2)] });
  const current = chat.session;
  await current.init();
  await current.openShortcut({ id: 'custom', name: '指令', components: [] }, false, '引用');
  const title = () => calls(`session/${codeOf(1)}/ai_rename/`).length;
  state.intercept = runningStream;
  await current.send('第一次');
  await tick();
  assert.equal(title(), 1);
  assert.equal(current.messageStatus.value, 'streaming');
  await current.stop();
  state.intercept = undefined;
  await current.send('第二次');
  await tick();
  await current.closeShortcut();
  await current.send('第三次');
  await tick();
  assert.deepEqual(calls('session_content/').map(req => req.data.property?.extra), [
    { command: 'custom', cite: '引用' }, { command: 'custom' }, undefined,
  ]);
  assert.equal(title(), 1);
});

test('生成中可以预填指令，提交不会打断当前回复；显式停止后可正常提交', async t => {
  const { handle, state, render, calls, errors, vm } = setupPanel(t);
  await handle.open();
  const submit = { disabled: false, title: '提交' };
  vm.windowRef = { querySelector: selector => selector.includes('.shortcut-footer') ? submit : null };
  state.intercept = runningStream;
  await render().onSendMessage('当前提问');
  await tick();
  await render().onSelectShortcut({ id: 'explanation' });
  await vue.nextTick();
  assert.equal(submit.disabled, true);
  await render().onShortcutSubmit({ content: '下一条' });
  assert.equal(render().messageStatus, 'streaming');
  assert.equal(render().selectedShortcut.id, 'explanation');
  assert.equal(calls('session_content/stop/').length, 0);
  assert.equal(calls('session_content/').length, 1);
  assert.equal(errors.length, 1);
  await render().onStopSending();
  await vue.nextTick();
  assert.deepEqual(submit, { disabled: false, title: '提交' });
  state.intercept = undefined;
  await render().onShortcutSubmit({ content: '下一条' });
  await tick();
  assert.equal(calls('session_content/').length, 2);
  assert.equal(render().selectedShortcut, null);
});

test('等待删除当前会话保留原消息和输入，删除失败不回读，成功也不触发跨空间选择或续流', async t => {
  const { chat, state, rows, calls, list, render, handle, requests } = setupPanel(t);
  list[0].session_content_count = 2;
  list.push(session(3, 2, -42), session(2, 2));
  const code = codeOf(1);
  rows.set(code, [user(1, code), answer(2, code)]);
  rows.set(codeOf(2), [user(3, codeOf(2)), answer(4, codeOf(2))]);
  await handle.open();
  const current = chat.session;
  current.setInputContent('草稿');
  current.cite.value = '引用';
  await current.openShortcut({ id: 'alias', name: '指令', components: [] });
  const before = render().messages[0];
  const start = requests.length;
  for (const fail of [true, false]) {
    const result = Promise.withResolvers();
    state.intercept = req => req.method === 'DELETE' ? result.promise : undefined;
    const pending = current.deleteSession(code);
    await tick();
    assert.equal(render().chatLoading, false);
    assert.equal(render().messages[0], before);
    assert.equal(render().modelValue, '草稿');
    assert.equal(render().messageToolsStatus, 'disabled');
    await current.send('删除中不提交');
    const external = current.sendExternal('页面提问不能排队发往下一会话');
    await tick();
    result.resolve(fail ? failure() : response(1));
    await Promise.all([pending, external]);
    if (fail) {
      assert.equal(requests.length, start + 1);
      assert.equal(render().messages[0], before);
      assert.equal(render().selectedShortcut.id, 'alias');
      assert.equal(render().cite, '引用');
      assert.equal(current.toolsDisabled.value, false);
    }
  }
  assert.equal(current.currentSessionCode.value, codeOf(2));
  assert.equal(render().modelValue, '');
  assert.equal(render().selectedShortcut, null);
  assert.equal(render().cite, '');
  assert.deepEqual(calls('session_content/content/').map(req => req.params.session_code), [code, codeOf(2)]);
  assert.equal(calls('chat_completion/').length, 0);
  assert.equal(requests.some(req => req.url.includes(codeOf(3, -42))), false);
});

async function setupHistoryEdit(t, { first, command } = {}) {
  const panel = setupPanel(t);
  const { chat, handle, list, render, rows, state } = panel;
  const code = codeOf(1);
  const index = first ? 0 : 2;
  const history = [
    user(1, code, '第一问'), answer(2, code),
    user(3, code, '第二问'), answer(4, code),
    user(5, code, '第三问'), answer(6, code),
  ];
  if (command) history[index].property = {
    extra: {
      command: 'explanation',
      cite: { type: 'structured', data: [{ key: '内容', value: '旧值' }] },
      context: [{ __key: 'content', __value: '旧值' }],
    },
  };
  rows.set(code, history);
  rows.set(codeOf(2), [user(9, codeOf(2)), answer(10, codeOf(2))]);
  list[0].session_content_count = history.length;
  list.push(session(2, 2));
  await handle.open();
  const original = render().messages;
  const target = original[index];
  target.uid = 'original-user';
  const remove = Promise.withResolvers();
  const save = Promise.withResolvers();
  state.intercept = req => {
    if (req.url === 'session_content/batch_delete/') return remove.promise;
    if (req.url === 'session_content/') return save.promise;
  };
  const start = () => command
    ? render().onUserShortcutConfirm(target, { content: '新值' })
    : first
      ? render().onUserInputConfirm(target, '改写第一问', [])
      : render().onAgentAction({ id: 'rebuild' }, [original[index + 1]]);
  return { ...panel, current: chat.session, start, code, original, index, target, remove, save };
}

for (const action of ['编辑第一问', '重新生成中间的回答', '重发历史指令']) {
  test(`${action}立即展示替代行，先确认删除再保存，正式 ID 回填不改变渲染标识`, async t => {
    const first = action === '编辑第一问';
    const command = action === '重发历史指令';
    const { start, original, index, remove, save, render, calls, current } = await setupHistoryEdit(t, { first, command });
    const sent = start();
    const assertPreview = () => {
      const { messages } = render();
      assert.equal(messages.length, index + 1);
      assert.equal(current.hasContents.value, true);
      for (let i = 0; i < index; i++) assert.equal(messages[i], original[i]);
      assert.equal(messages[index].uid, 'original-user');
      if (command) assert.equal(messages[index].property.extra.shortcut.formModel.content, '新值');
      else assert.equal(messages[index].content, first ? '改写第一问' : '第二问');
    };
    assertPreview();
    await tick();
    assert.deepEqual(calls('session_content/batch_delete/')[0].data.ids.map(Number), first ? [1, 3, 5] : [3, 5]);
    assert.equal(calls('session_content/').length, 0);
    assertPreview();
    remove.resolve(response(first ? 3 : 2));
    await tick();
    assertPreview();
    assert.equal(calls('session_content/').length, 1);
    assert.equal(calls('chat_completion/').length, 0);
    save.resolve(response({ id: 7 }));
    await sent;
    await tick();
    assert.equal(render().messages[index].id, 7);
    assert.equal(render().messages[index].uid, 'original-user');
    assert.equal(calls('chat_completion/').length, 1);
    assert.equal(current.unsentEdit.value, undefined);
  });
}

for (const follow of ['停止', '切换会话', '新建会话']) {
  test(`等待删除期间${follow}，保留原会话的替代提问，只释放一次预占且不生成`, async t => {
    const { start, current, code, remove, save, calls } = await setupHistoryEdit(t, { first: true });
    const pending = start();
    await tick();
    const next = follow === '停止' ? current.stop() : follow === '切换会话' ? current.switchSession(codeOf(2)) : current.newChat();
    remove.resolve(response(3));
    await tick();
    const saved = calls('session_content/')[0].data;
    assert.equal(saved.session_code, code);
    assert.equal(saved.content, '改写第一问');
    assert.equal(calls('session_content/stop/').length, 0);
    assert.equal(current.currentSessionCode.value, code);
    save.resolve(response({ id: 7 }));
    await Promise.all([next, pending]);
    assert.equal(calls('session_content/stop/').length, 1);
    assert.equal(calls('chat_completion/').length, 0);
    if (follow === '停止') assert.equal(current.messages.value[0].id, 7);
    else assert.notEqual(current.currentSessionCode.value, code);
    assert.equal(current.toolsDisabled.value, false);
  });
}

test('停止时替代提问尚未写入，保存失败不向上一轮追加取消提示，修改可单独放弃', async t => {
  const { start, current, remove, save, calls } = await setupHistoryEdit(t);
  const pending = start();
  remove.resolve(response(2));
  await tick();
  const stopping = current.stop();
  save.resolve(failure());
  await Promise.all([pending, stopping]);
  assert.deepEqual(current.messages.value.map(row => row.id), [1, 2]);
  assert.equal(current.unsentEdit.value.label, '第二问');
  assert.equal(current.unsentEdit.value.deleted, true);
  assert.equal(calls('session_content/stop/').length, 0);
  current.discardEdit(current.unsentEdit.value);
  assert.equal(current.unsentEdit.value, undefined);
});

test('编辑提交时权限已收回，保留修改但不写入，主动删除原轮次后移除失效的重试入口', async t => {
  const { start, state, calls, current, target } = await setupHistoryEdit(t, { first: true });
  state.intercept = req => req.url === 'agent/info/'
    ? response({ agent_type: 'ordinary', capabilities: { msg_edit: false } }) : undefined;
  await current.updateAgentInfo();
  await start();
  const draft = current.unsentEdit.value;
  assert.equal(draft.content, '改写第一问');
  assert.equal(current.allowResend(draft), false);
  await current.retryEdit(draft);
  assert.equal(calls('session_content/batch_delete/').length, 0);
  assert.equal(calls('session_content/').length, 0);
  await current.handleUserAction({ id: 'delete' }, target);
  assert.equal(current.unsentEdit.value, undefined);
  assert.deepEqual(current.messages.value.map(row => row.id), [3, 4, 5, 6]);
});

for (const failed of ['删除', '写入']) {
  test(`行内修改在${failed}失败后与底部草稿分别保留，重试仅执行未成功的步骤`, async t => {
    const { start, current, code, remove, save, calls, errors, state, tree } = await setupHistoryEdit(t, { first: true });
    current.setInputContent('继续编辑的草稿');
    const pending = start();
    remove.resolve(failed === '删除' ? failure('删除失败') : response(3));
    save.resolve(failure());
    await pending;
    assert.equal(errors.length, 1);
    assert.equal(current.messages.value.length, failed === '删除' ? 6 : 0);
    assert.equal(calls('session_content/').length, failed === '删除' ? 0 : 1);
    assert.equal(calls('chat_completion/').length, 0);
    const retryBar = () => tree().children.flatMap(node => node?.children || [])
      .find(node => node?.props?.class === 'ai-whale-window__body').children.find(node => node?.props?.role === 'status');
    assert.equal(retryBar().children[0].props.title, '改写第一问');
    state.intercept = undefined;
    await current.switchSession(codeOf(2));
    assert.equal(retryBar(), undefined);
    await current.switchSession(code);
    assert.equal(current.inputValue.value, '继续编辑的草稿');
    const button = retryBar().children[1];
    assert.equal(button.children[0], failed === '删除' ? '重试并替换后续对话' : '重试发送');
    await button.props.onClick();
    await tick();
    assert.equal(calls('session_content/batch_delete/').length, failed === '删除' ? 2 : 1);
    assert.equal(calls('session_content/').at(-1).data.content, '改写第一问');
    assert.equal(calls('chat_completion/').length, 1);
    assert.equal(current.inputValue.value, '继续编辑的草稿');
    assert.equal(retryBar(), undefined);
  });
}
