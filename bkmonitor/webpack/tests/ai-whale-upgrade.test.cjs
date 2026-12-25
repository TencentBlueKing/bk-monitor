const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const root = path.resolve(__dirname, '../src/trace');
const sdk = require(require.resolve('@blueking/chat-helper', { paths: [root] }));
const cards = require(require.resolve('@blueking/ai-whale-cards', { paths: [root] }));
const { whaleCardsCatalog } = require(require.resolve('@blueking/ai-whale-cards/generative-ui/catalog', { paths: [root] }));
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
      data: config.body instanceof FormData ? config.body : config.body ? JSON.parse(config.body) : undefined,
    };
    requests.push(request);
    const result = state.intercept?.(request);
    if (result !== undefined) return result;
    const { url: endpoint, data, method, params } = request;
    if (endpoint === 'llms/') return response([]);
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
    '@blueking/chat-x': { MessageStatus: chatStatus, ModuleIcon: vue.h('svg', { class: 'ai-module-icon' }) },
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

const modelList = [
  { llm_name: '快速', llm_code: 'fast', property: { default: true, support_vision: false } },
  {
    llm_name: '深度', llm_code: 'think',
    property: {
      support_vision: true,
      reasoning: {
        supported_efforts: [{ key: 'low', value: '低' }, { key: 'high', value: '高' }],
        default_effort: 'low', mandatory: true,
      },
    },
  },
];
const agentWith = fields => response({ agent_type: 'ordinary', conversation_settings: { commands: [] }, ...fields });
const tag = (type, value, label = value) => ({
  type: 'tag', data: { type, value, label, description: '', icon: '' },
});

test('模型图标只使用接口图片，未下发图片时复用 chat-x 默认图标且不改写 SDK 的数据', async t => {
  const { render, handle, state, helpers } = setupPanel(t);
  const rows = [
    { llm_code: 'a', llm_name: 'A', icon: '/models/custom.svg', image: '/models/other.svg' },
    { llm_code: 'b', llm_name: 'B', image: '/models/second.png' },
    { llm_code: 'c', llm_name: 'C', icon: '  ' },
    { llm_code: 'hy3', llm_name: 'hy3' },
  ];
  state.intercept = req => req.url === 'llms/' ? response(rows) : undefined;
  await handle.open();
  const { models } = render();
  assert.equal(models[0].icon, rows[0].icon);
  assert.equal(models[1].icon, rows[1].image);
  for (const item of models.slice(2)) {
    assert.equal(item.icon().props.class, 'ai-module-icon');
  }
  assert.equal(helpers.at(-1).agent.models.value.at(-1).icon, '');
});

const diagnosisReference = (panel, label = '样例') =>
  tag('diagnosis-reference', JSON.stringify({ panel, displayText: label }), label);

test('诊断卡片只以正文参与对话，写入回执、重新打开和重新生成都保留可编辑的卡片', async t => {
  const { render, handle, list, rows, calls, chat, reload, storage } = setupPanel(t);
  const schema = [
    [{ type: 'text', text: '诊断总结：' }],
    [diagnosisReference('summary', '故障结论 = 查询超时'), { type: 'text', text: ' 请继续分析' }],
  ];
  const content = '诊断总结：\n@故障结论 = 查询超时 请继续分析';
  await handle.open();
  chat.session.setInputContent(schema);
  const draft = render().modelValue;
  assert.match(draft[1][0].data.icon, /^data:image\/svg/);
  await render().onSendMessage(content, draft);
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.content, content);
  assert.equal(saved.property.docSchema, undefined);
  assert.doesNotMatch(JSON.stringify(saved.property), /data:image\/svg/);
  assert.equal(calls('chat_completion/')[0].data.messageId, saved.message_id);
  assert.deepEqual(render().messages[0].property.docSchema, draft);
  assert.doesNotMatch(JSON.stringify([...storage]), /查询超时/);

  // 完全重建小鲸，回读 JSON 写入结果，不复用编辑器、消息对象或本地缓存。
  const code = saved.session_code;
  list[0].session_content_count = 2;
  rows.set(code, [...rows.get(code), answer(202, code)]);
  const fresh = reload().session;
  await fresh.init();
  assert.deepEqual(fresh.displayMessages.value[0].property.docSchema, draft);
  assert.equal(fresh.messages.value[0].property.docSchema, undefined);
  await fresh.handleAgentAction({ id: 'rebuild' }, [fresh.displayMessages.value[1]]);
  assert.equal(calls('session_content/').length, 2);
  assert.deepEqual(calls('session_content/')[1].data.property, saved.property);
  assert.deepEqual(fresh.displayMessages.value[0].property.docSchema, draft);
});

test('混合诊断引用只声明标准资源，编辑删除引用后不再回填，同时保留原有引用上下文', async t => {
  const { render, handle, calls, chat } = setupPanel(t);
  const supplied = diagnosisReference('summary');
  supplied.data.icon = '/provided.svg';
  const resources = ['skill', 'tool', 'mcp', 'knowledgebase', 'doc', 'file', 'artifact', 'shortcut'].map(type =>
    tag(type, type + '-id')
  );
  const schema = [
    [diagnosisReference('summary'), diagnosisReference('suggestion'), diagnosisReference('trace_analysis')],
    [supplied, tag('diagnosis-reference', '无效引用'), diagnosisReference('unknown'), ...resources],
  ];
  const original = structuredClone(schema);
  await handle.open();
  chat.session.setInputContent(schema);
  render()['onUpdate:cite']('告警详情');
  const draft = render().modelValue;
  const icons = draft[0].map(node => node.data.icon);
  assert.equal(new Set(icons).size, 3);
  assert.ok(icons.every(icon => icon.startsWith('data:image/svg+xml,')));
  assert.deepEqual(draft[1], original[1]);
  await render().onSendMessage('继续分析', draft);
  const saved = calls('session_content/')[0].data;
  assert.deepEqual(saved.property.docSchema, [resources]);
  assert.equal(saved.property.extra.cite, '告警详情');
  assert.doesNotMatch(JSON.stringify(saved.property), /data:image\/svg/);
  const sent = render().messages.find(row => row.content === '继续分析');
  assert.deepEqual(sent.property.docSchema, draft);
  await tick();
  assert.equal(chat.session.toolsDisabled.value, false);
  const edited = [[diagnosisReference('suggestion', '新的建议'), resources[0]]];
  await render().onUserInputConfirm(sent, '编辑后再分析', edited);
  assert.equal(calls('session_content/').length, 2);
  assert.deepEqual(calls('session_content/').at(-1).data.property.docSchema, [[resources[0]]]);
  assert.equal(render().messages[0].property.docSchema[0][0].data.label, '新的建议');
  await tick();
  await render().onUserInputConfirm(render().messages[0], '仅保留技能', [[resources[0]]]);
  assert.equal(calls('session_content/').length, 3);
  assert.deepEqual(calls('session_content/').at(-1).data.property, {
    docSchema: [[resources[0]]], extra: { cite: '告警详情' },
  });
  assert.deepEqual(render().messages[0].property.docSchema, [[resources[0]]]);
  assert.deepEqual(schema, original);
});

test('编辑时删掉最后一张诊断卡片后只发送正文，已经删除的引用不会随回执恢复', async t => {
  const { render, handle, calls } = setupPanel(t);
  await handle.open();
  await render().onSendMessage('@诊断结论', [[diagnosisReference('summary', '诊断结论')]]);
  await tick();
  await render().onUserInputConfirm(render().messages[0], '新的问题', [[{ type: 'text', text: '新的问题' }]]);
  const saved = calls('session_content/')[1].data;
  assert.equal(saved.content, '新的问题');
  assert.equal(saved.property, undefined);
  assert.equal(render().messages[0].property?.docSchema, undefined);
});

test('资源菜单按类型和标识去重，技能、工具、MCP 和知识库与原有引用一起发送，撤权刷新后清空', async t => {
  const { render, handle, state, calls } = setupPanel(t, { prompts: ['排查问题'] });
  state.intercept = req => req.url === 'agent/info/' ? agentWith({
    related_skills: [{ skill_code: 'triage', skill_name: '分析', skill_markdown: '不可下发' }],
    related_tools: ['probe', { code: 'probe' }, { code: 'check', name: '检测' }],
    mcp_server_config: { mcpServers: { trace: { headers: { private: '不可下发' } } } },
    knowledgebase_settings: { knowledgebases: [10, { id: 20, name: '用户手册' }] },
    resources: [{ type: 'knowledgebase', id: 10, code: 'library', name: '资源库' }, { type: 'other', id: 99 }],
  }) : undefined;
  await handle.open();
  const input = render();
  assert.deepEqual(input.menuSources.map(({ id, name, type }) => [type, id, name]), [
    ['skill', 'triage', '分析'], ['knowledgebase', '10', '资源库'], ['tool', 'probe', 'probe'],
    ['tool', 'check', '检测'], ['mcp', 'trace', 'trace'], ['knowledgebase', '20', '用户手册'],
    ['prompt', 'prompt-0', '排查问题'],
  ]);
  assert.doesNotMatch(JSON.stringify(input.menuSources), /不可下发/);
  const schema = [input.menuSources.slice(0, 6).map(item => tag(item.type, item.id, item.name))];
  input['onUpdate:cite']('告警详情');
  await input.onSendMessage('请分析', schema);
  const property = calls('session_content/')[0].data.property;
  assert.deepEqual(property.docSchema, schema);
  assert.equal(property.extra.cite, '告警详情');
  state.intercept = undefined;
  await handle.updateAgentInfo();
  assert.deepEqual(render().menuSources.map(item => item.type), ['prompt']);
});

test('模型取会话详情生效档，切换时不串偏好，快速改档按顺序独立 PUT 并携带到本轮', async t => {
  const { render, handle, state, list, calls, chat } = setupPanel(t);
  list.push(session(2));
  const first = `session/${codeOf(1)}/`;
  const second = `session/${codeOf(2)}/`;
  state.intercept = req => {
    if (req.url === 'llms/') return response(modelList);
    if (req.url === first && req.method === 'GET')
      return response({ ...session(1), model: 'think', reasoning_effort: 'low', effective_reasoning_effort: 'high' });
    if (req.url === second && req.method === 'PUT')
      return response({ session_code: codeOf(2), effective_reasoning_effort: req.data.reasoning_effort || 'low' });
  };
  await handle.open();
  assert.equal(calls('llms/')[0].params.bk_biz_id, '12');
  assert.equal(render().selectedModel, '深度');
  assert.equal(render().reasoningEffort, 'high');
  await chat.session.switchSession(codeOf(2));
  assert.equal(render().selectedModel, '快速');
  assert.equal(render().reasoningEffort, undefined);
  const input = render();
  await Promise.all([
    input.onModelChange(modelList[1]),
    input.onReasoningEffortChange(modelList[1], 'low'),
    input.onReasoningEffortChange(modelList[1], 'high'),
    input.onReasoningEffortChange(modelList[1], 'none'),
    input.onModelChange({ llm_code: 'unknown' }),
  ]);
  assert.deepEqual(calls(second, 'PUT').map(req => req.data), [
    { model: 'think' }, { reasoning_effort: 'low' }, { reasoning_effort: 'high' },
  ]);
  assert.equal(render().reasoningEffort, 'high');
  await input.onSendMessage('检查模型');
  const { model, reasoning_effort } = calls('chat_completion/')[0].data;
  assert.deepEqual({ model, reasoning_effort }, { model: 'think', reasoning_effort: 'high' });
  assert.equal(calls(first).length, 1);
});

test('延迟创建会话先选择模型和档位，创建之后保存，非推理模型显式清空本轮档位', async t => {
  const { chat, state, calls } = setup(t, { settings: { loadRecentSessionOnMount: false } });
  state.intercept = req => req.url === 'llms/' ? response(modelList) : undefined;
  await chat.session.init();
  const model = chat.session.modelSelection;
  await model.selectModel(modelList[1]);
  await model.selectEffort(modelList[1], 'high');
  assert.equal(calls('session/', 'POST').length, 0);
  await chat.session.send('首问');
  assert.equal(calls('session/', 'POST')[0].data.model, undefined);
  const code = chat.session.currentSessionCode.value;
  assert.deepEqual(calls(`session/${code}/`, 'PUT').map(req => req.data), [{ model: 'think' }, { reasoning_effort: 'high' }]);
  assert.equal(calls('chat_completion/')[0].data.reasoning_effort, 'high');
  await model.selectModel(modelList[0]);
  await chat.session.send('下一问');
  assert.equal(calls('chat_completion/')[1].data.model, 'fast');
  assert.equal(calls('chat_completion/')[1].data.reasoning_effort, null);
});

test('模型列表不可用时不覆盖后台默认档，不影响普通发送', async t => {
  const { chat, state, calls, errors } = setup(t);
  state.intercept = req => req.url === 'llms/' ? failure('模型目录暂不可用') : undefined;
  await chat.session.init();
  await chat.session.send('问');
  assert.deepEqual(errors, []);
  assert.equal(Object.hasOwn(calls('chat_completion/')[0].data, 'reasoning_effort'), false);
});

test('从中间回答创建分支保留字符串 ID，去重点击、回读新历史、返回来源，禁用分享及续流', async t => {
  const { render, handle, state, list, rows, calls, chat } = setupPanel(t);
  const code = codeOf(1);
  const record = '900719925474099355';
  list[0].session_content_count = 4;
  rows.set(code, [user(1, code), answer(record, code), user(3, code), answer(4, code)]);
  const branch = { ...session(2, 2), session_code: 'new-branch' };
  rows.set(branch.session_code, [user(11, branch.session_code), answer(12, branch.session_code)]);
  const endpoint = `session/${code}/fork/`;
  state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_fork'] });
    if (req.url === endpoint) return response(branch);
  };
  await handle.open();
  const panel = render();
  assert.ok(!panel.messageTools.some(tool => tool.id === 'fork' && tool.hidden));
  assert.ok(panel.messageTools.some(tool => tool.id === 'share' && tool.hidden));
  const fork = () => panel.onAgentAction({ id: 'fork' }, [panel.messages[1]]);
  await Promise.all([fork(), fork()]);
  assert.deepEqual(calls(endpoint).map(req => req.data), [{ content_id: record }]);
  assert.equal(chat.session.currentSessionCode.value, 'new-branch');
  assert.equal(chat.session.messages.value.length, 2);
  const source = render().messages.at(-1).property.fork_info;
  assert.equal(source.source_session_code, code);
  await render().onForkSourceClick(source);
  assert.equal(chat.session.currentSessionCode.value, code);
  assert.equal(render().messages.length, 4);
  assert.equal(calls('chat_completion/').length, 0);
});

test('分支补查只使用同一提问的已保存回答，不回退到问题 ID，权限刷新后旧点击无效', async t => {
  const { chat, state, calls, errors, helpers, rows } = setup(t, { sessions: [session(1, 2)] });
  const code = codeOf(1);
  const endpoint = `session/${code}/fork/`;
  rows.set(code, [user(1, code), answer(2, code)]);
  state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_fork'] });
    if (req.url === endpoint) return response(session(2, 2));
  };
  await chat.session.init();
  helpers[0].message.list.value[1].id = 'temp_answer';
  const fork = () => chat.session.handleAgentAction({ id: 'fork' }, [chat.session.displayMessages.value[1]]);
  rows.set(code, [user(1, code)]);
  await fork();
  assert.equal(calls(endpoint).length, 0);
  assert.match(errors[0], /尚未保存/);
  rows.set(code, [user(1, code), answer(2, code)]);
  await fork();
  assert.deepEqual(calls(endpoint)[0].data, { content_id: 2 });
  await chat.session.switchSession(code);
  state.intercept = undefined;
  await chat.session.updateAgentInfo();
  await fork();
  assert.equal(calls(endpoint).length, 1);
});

const uploadResponse = (filename = '检查.log', path = 'files/检查.log') => ({
  type: 'file', id: 'file-1', path, name: filename, mime_type: 'text/plain', size: 3,
  status: 'success', download_url: '/preview/file-1',
});
const asBinary = file => ({
  type: 'binary', outputId: file.path, id: file.id, filename: file.name, size: file.size,
  mimeType: file.mime_type, url: file.download_url,
});
const uploadFixture = (t, settings) => {
  const panel = setupPanel(t, settings);
  panel.state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ prompt_setting: { support_upload: true } });
    if (req.url.endsWith('/pv_files/upload/')) return response({ results: [uploadResponse()] });
    if (req.url.endsWith('/pv_files/download_url/')) return response({ download_url: '/download', preview_url: '/preview' });
    if (req.url.endsWith('/pv_files/')) return response({ deleted: true });
  };
  return panel;
};

test('诊断卡片与附件混发保留二进制和正文，开流只声明真实文件', async t => {
  const { render, handle, calls } = uploadFixture(t);
  await handle.open();
  const [file] = await render().onUpload([new File(['log'], '检查.log')]);
  const artifact = tag('artifact', file.path, file.name);
  const text = { type: 'text', text: '@处理建议 @检查.log' };
  const schema = [[diagnosisReference('suggestion', '处理建议'), artifact]];
  await render().onSendMessage([asBinary(file), text], schema);
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.content[0].output_id, file.path);
  assert.deepEqual(saved.content[1], text);
  assert.deepEqual(saved.property.docSchema, [[artifact]]);
  assert.deepEqual(render().messages[0].property.docSchema[0].map(n => n.data.type), ['diagnosis-reference', 'artifact']);
});

test('延迟建会话上传，部分失败按下标回传，提交二进制与文本块和标签，预览与删除限定原会话', async t => {
  const { render, handle, calls, chat, state, errors } = uploadFixture(t, { loadRecentSessionOnMount: false });
  const respond = state.intercept;
  state.intercept = req => req.url.endsWith('/pv_files/upload/')
    ? response({ results: [uploadResponse(), { status: 'failed', error: '格式不支持' }] }) : respond(req);
  await handle.open();
  assert.equal(calls('session/', 'POST').length, 0);
  const panel = render();
  assert.equal(panel.supportUpload, true);
  const file = new File(['log'], '检查.log', { type: 'text/plain' });
  const rejected = new File(['test'], 'unsuitable.doc');
  panel.onUploadFilesChange([{ file }, { file: rejected }]);
  const uploaded = await panel.onUpload([file, rejected]);
  assert.deepEqual(uploaded.map(item => item.status), ['success', 'failed']);
  assert.deepEqual(errors, ['格式不支持']);
  const code = chat.session.currentSessionCode.value;
  assert.equal(calls('session/', 'POST').length, 1);
  const endpoint = `session/${code}/pv_files/`;
  const req = calls(endpoint + 'upload/')[0];
  assert.equal(req.params.bk_biz_id, '12');
  assert.deepEqual(req.data.getAll('files').map(item => item.name), ['检查.log', 'unsuitable.doc']);
  await panel.onDeleteFile({ file: rejected });
  const binary = asBinary(uploaded[0]);
  const schema = [[tag('artifact', binary.outputId, binary.filename)]];
  await panel.onSendMessage([binary, { type: 'text', text: '排查' }], schema);
  const saved = calls('session_content/')[0].data;
  assert.equal(saved.input, undefined);
  assert.equal(saved.content[0].output_id, binary.outputId);
  assert.equal(saved.content[0].mime_type, 'text/plain');
  assert.equal(saved.content[1].text, '排查');
  assert.deepEqual(saved.property.docSchema, schema);
  assert.deepEqual(await panel.onArtifactClick(binary), { download_url: '/download', preview_url: '/preview' });
  assert.equal(calls(endpoint + 'download_url/')[0].params.path, 'files/检查.log');
  await panel.onDeleteFile({ file, outputId: binary.outputId });
  assert.equal(calls(endpoint, 'DELETE').length, 0);
});

test('在途附件被移除后切换会话，迟到成功回执只清理原会话，下载回执不会跨会话展示', async t => {
  const { render, handle, chat, list, calls, state } = uploadFixture(t);
  list.push(session(2));
  const respond = state.intercept;
  let finish, loaded;
  state.intercept = req => {
    if (req.url.endsWith('/upload/')) return new Promise(resolve => { finish = resolve; });
    if (req.url.endsWith('/download_url/')) return new Promise(resolve => { loaded = resolve; });
    return respond(req);
  };
  await handle.open();
  const file = new File(['x'], '检查.log');
  const panel = render();
  panel.onUploadFilesChange([{ file }]);
  const upload = panel.onUpload([file]);
  const preview = panel.onArtifactClick({ outputId: 'a.txt' });
  await tick();
  await panel.onDeleteFile({ file });
  await chat.session.switchSession(codeOf(2));
  finish(response({ results: [uploadResponse()] }));
  loaded(response({ download_url: '/old-session' }));
  await upload;
  assert.deepEqual(await preview, {});
  const endpoint = `session/${codeOf(1)}/pv_files/`;
  assert.equal(calls(endpoint, 'DELETE')[0].params.path, 'files/检查.log');
  assert.equal(calls(`session/${codeOf(2)}/pv_files/`, 'DELETE').length, 0);
});

const steerFailure = (code, status = 409) => Response.json({ code, message: code }, { status });
const steerReceipt = (req, status = 'accepted') => Response.json({
  code: 0, data: { status, session_code: req.data.session_code, message_id: req.data.message_id },
}, { status: 202 });
const steeringFixture = async (t, intercept, settings) => {
  const panel = setupPanel(t, settings);
  let controller;
  const push = event => controller.enqueue(new TextEncoder().encode(`data: ${JSON.stringify(event)}\n\n`));
  const message = (role, id, delta, rawEvent) => {
    push({ type: 'TEXT_MESSAGE_START', messageId: id, role, rawEvent });
    push({ type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta });
    push({ type: 'TEXT_MESSAGE_END', messageId: id });
  };
  panel.state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_steer'] });
    if (req.url === 'llms/') return response(modelList);
    if (req.url === 'chat_steer/') return intercept?.(req) || steerReceipt(req);
    if (req.url !== 'chat_completion/' || controller) return;
    return new Response(new ReadableStream({
      start(stream) {
        controller = stream;
        push({ type: 'RUN_STARTED' });
        message('assistant', 'assistant-1', '第一个结果');
      },
    }), { headers: { 'Content-Type': 'text/event-stream' } });
  };
  await panel.handle.open();
  const starting = panel.render().onSendMessage('首次提问');
  await tick();
  return {
    ...panel,
    consume: async req => {
      message('user', 'server-' + req.data.message_id, req.data.input, {
        name: 'on_user_message', data: { input_id: req.data.message_id },
      });
      await tick();
    },
    finish: async () => {
      message('assistant', 'assistant-2', '第二个结果');
      push({ type: 'RUN_FINISHED' });
      controller.close();
      await starting;
      await tick();
    },
  };
};

test('生成中追加诊断引用时只下发标准资源，原流确认后用户消息仍显示卡片', async t => {
  const { calls, render, consume, finish } = await steeringFixture(t);
  const resource = tag('knowledgebase', '10', '手册');
  const schema = [[diagnosisReference('trace_analysis', 'Trace 线索'), resource]];
  const content = '@Trace 线索 @手册';
  await render().onSendMessage(content, schema);
  const req = calls('chat_steer/')[0];
  assert.equal(req.data.input, content);
  assert.deepEqual(req.data.property.docSchema, [[resource]]);
  await consume(req);
  await finish();
  const row = render().messages.find(item => item.content === content);
  assert.equal(row.property.docSchema[0][0].data.type, 'diagnosis-reference');
  assert.deepEqual(row.property.docSchema[0][1], resource);
  assert.equal(calls('chat_completion/').length, 1);
});

test('两条相同正文的补充指令按输入 ID 还原不同诊断卡片，不依赖回包顺序', async t => {
  const { calls, render, consume, finish } = await steeringFixture(t);
  for (const panel of ['summary', 'suggestion'])
    await render().onSendMessage('@样例', [[diagnosisReference(panel)]]);
  const [first, second] = calls('chat_steer/');
  assert.notEqual(first.data.message_id, second.data.message_id);
  assert.equal(first.data.property.docSchema, undefined);
  await consume(second);
  await consume(first);
  await finish();
  const panels = render().messages.filter(row => row.content === '@样例')
    .map(row => JSON.parse(row.property.docSchema[0][0].data.value).panel);
  assert.deepEqual(panels, ['suggestion', 'summary']);
});

test('追加指令等待原流确认，保留模型、档位和知识库标签，用户消息独立展示，整轮只开一个流', async t => {
  const { calls, render, consume, finish, errors } = await steeringFixture(t);
  const panel = render();
  assert.equal(panel.sendWhileStreaming, true);
  await panel.onModelChange(modelList[1]);
  await panel.onReasoningEffortChange(modelList[1], 'high');
  const schema = [[tag('knowledgebase', '10', '资源库')]];
  panel['onUpdate:modelValue'](schema);
  await panel.onSendMessage('只看最近十五分钟', schema);
  const request = calls('chat_steer/')[0];
  assert.equal(request.data.input, '只看最近十五分钟');
  assert.equal(request.data.model, 'think');
  assert.equal(request.data.reasoning_effort, 'high');
  assert.equal(request.data.session_code, codeOf(1));
  assert.deepEqual(request.data.property.docSchema, schema);
  assert.equal(request.data.execute_kwargs, undefined);
  assert.ok(request.data.message_id);
  assert.deepEqual(render().pendingSteers.map(item => item.messageId), [request.data.message_id]);
  await consume(request);
  assert.deepEqual(render().pendingSteers, []);
  await finish();
  assert.deepEqual(render().messages.map(row => [row.role, row.content]), [
    ['user', '首次提问'], ['assistant', '第一个结果'], ['user', '只看最近十五分钟'], ['assistant', '第二个结果'],
  ]);
  assert.equal(calls('session_content/').length, 1);
  assert.equal(calls('session_content/stop/').length, 0);
  assert.equal(calls('chat_completion/').length, 1);
  assert.deepEqual(errors, []);
});

test('追加指令 503 原样幂等重试，同 ID duplicate 仍等原流确认，重复点击仅重试一次', async t => {
  let count = 0;
  const { calls, render, consume, finish, errors } = await steeringFixture(t, req =>
    count++ === 0 ? steerFailure('STEER_UNCONFIRMED', 503) : steerReceipt(req, 'duplicate'));
  await render().onSendMessage('补充');
  const failed = render().pendingSteers[0];
  assert.equal(failed.content, '补充');
  render()['onUpdate:modelValue']('新的草稿');
  await Promise.all([failed.retry(), failed.retry()]);
  const requests = calls('chat_steer/');
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[1].data, requests[0].data);
  assert.equal(render().pendingSteers.length, 1);
  assert.equal(render().pendingSteers[0].retry, undefined);
  await consume(requests[0]);
  assert.deepEqual(render().pendingSteers, []);
  await finish();
  assert.equal(render().modelValue, '新的草稿');
  assert.equal(calls('chat_completion/').length, 1);
  assert.deepEqual(errors, []);
});

test('已确认的追加指令收到迟到的 503 不再提示重试，后端撤销能力时保留草稿并关闭入口', async t => {
  let fail;
  const { calls, render, consume, finish } = await steeringFixture(t, () =>
    fail ? steerFailure('STEER_UNSUPPORTED') : new Promise(resolve => { fail = resolve; }));
  const sending = render().onSendMessage('已收');
  await tick();
  await consume(calls('chat_steer/')[0]);
  fail(steerFailure('STEER_UNCONFIRMED', 503));
  await sending;
  assert.deepEqual(render().pendingSteers, []);
  render()['onUpdate:modelValue']('保留');
  await render().onSendMessage('保留');
  assert.equal(render().sendWhileStreaming, false);
  assert.equal(render().modelValue, '保留');
  await finish();
  assert.equal(calls('chat_completion/').length, 1);
});

test('仅 STEER_RUN_ENDED 由 SDK 在旧流结束后转为一次普通发送', async t => {
  const { calls, render, finish, errors } = await steeringFixture(t, () => steerFailure('STEER_RUN_ENDED'));
  const sending = render().onSendMessage('下一轮');
  await tick();
  assert.equal(calls('chat_completion/').length, 1);
  await finish();
  await sending;
  assert.equal(calls('chat_completion/').length, 2);
  assert.equal(calls('session_content/')[1].data.content, '下一轮');
  assert.equal(calls('session_content/stop/').length, 0);
  assert.deepEqual(errors, []);
});

test('图片与文本分开校验，切换为不支持图片的模型后禁止发送或删除原消息，恢复档位后可重试', async t => {
  const { render, state, handle, calls, errors, rows, list } = uploadFixture(t);
  const respond = state.intercept;
  const image = { ...uploadResponse('image.png', 'uploads/image.png'), mime_type: 'image/png' };
  state.intercept = req => {
    if (req.url === 'llms/') return response(modelList);
    if (req.url.endsWith('/upload/') && req.data.get('files').type === 'image/png') return response({ results: [image] });
    return respond(req);
  };
  const code = codeOf(1);
  list[0].session_content_count = 2;
  rows.set(code, [user(1, code, [{ type: 'binary', output_id: image.path, mime_type: image.mime_type }]), answer(2, code)]);
  await handle.open();
  const png = new File(['example'], 'image.png', { type: 'image/png' });
  const text = new File(['log'], '检查.log', { type: 'text/plain' });
  const batch = await render().onUpload([png, text]);
  assert.deepEqual(batch.map(item => item.status), ['failed', 'success']);
  assert.equal(calls(`session/${code}/pv_files/upload/`)[0].data.getAll('files').length, 1);
  assert.match(errors[0], /不支持图片/);
  await render().onAgentAction({ id: 'rebuild' }, [render().messages[1]]);
  assert.equal(calls('session_content/batch_delete/').length, 0);
  await render().onModelChange(modelList[1]);
  await render().onUpload([png]);
  await render().onModelChange(modelList[0]);
  await render().onSendMessage([asBinary(image)], [[tag('artifact', image.path, image.name)]]);
  assert.equal(calls('session_content/').length, 0);
  const draft = render().modelValue;
  assert.equal(draft.flat().at(-1).data.value, image.path);
  await render().onModelChange(modelList[1]);
  await render().onSendMessage('@image.png', draft);
  assert.equal(calls('session_content/')[0].data.content[0].output_id, image.path);
});

test('附件草稿只回到原会话，写入失败再试仍为多模态消息，历史回放可重新生成和行内编辑', async t => {
  const { render, state, handle, chat, calls, list, rows } = uploadFixture(t);
  list.push(session(2));
  await handle.open();
  const input = render();
  const file = new File(['log'], '检查.log');
  input['onUpdate:modelValue']('分析');
  input.onUploadFilesChange([{ file }]);
  const [result] = await input.onUpload([file]);
  await chat.session.switchSession(codeOf(2));
  assert.equal(render().modelValue, '');
  await chat.session.switchSession(codeOf(1));
  const draft = render().modelValue;
  assert.equal(draft.flat().at(-1).data.value, result.path);
  const respond = state.intercept;
  state.intercept = req => req.url === 'session_content/' ? failure('未保存') : respond(req);
  await render().onSendMessage('分析', draft);
  assert.deepEqual(render().modelValue, draft);
  state.intercept = respond;
  await render().onSendMessage('分析', draft);
  const saved = calls('session_content/')[1].data;
  assert.equal(saved.content[0].output_id, result.path);
  const code = codeOf(1);
  const question = { ...user(1, code, saved.content), property: saved.property };
  rows.set(code, [question, answer(2, code)]);
  await chat.session.switchSession(codeOf(2));
  await chat.session.switchSession(code);
  const replay = render().messages[0].content[0];
  assert.equal(replay.outputId, result.path);
  await render().onAgentAction({ id: 'rebuild' }, [render().messages[1]]);
  assert.deepEqual(calls('session_content/')[2].data.content, saved.content);
  await tick();
  assert.equal(chat.session.toolsDisabled.value, false);
  await render().onUserInputConfirm(render().messages[0], [replay, { type: 'text', text: '重新分析' }], draft);
  assert.equal(calls('session_content/')[3].data.content[1].text, '重新分析');
  assert.deepEqual(calls('session_content/')[3].data.property.docSchema, draft);
});

test('主站功能开关只能收紧授权，关闭模型、文件、分支和生成中追加时不发请求', async t => {
  const { render, handle, state, calls, rows, list } = setupPanel(t, {
    features: { sessionFork: false, sessionSteer: false, fileUpload: false, modelSelector: false },
  });
  list[0].session_content_count = 2;
  rows.set(codeOf(1), [user(1, codeOf(1)), answer(2, codeOf(1))]);
  state.intercept = req => req.url === 'agent/info/' ? agentWith({
    capabilities: ['session_fork', 'session_steer'], prompt_setting: { support_upload: true },
  }) : undefined;
  await handle.open();
  const panel = render();
  assert.equal(calls('llms/').length, 0);
  assert.equal(panel.supportUpload, false);
  assert.equal(panel.sendWhileStreaming, false);
  await panel.onAgentAction({ id: 'fork' }, [panel.messages[1]]);
  assert.equal(calls(`session/${codeOf(1)}/fork/`).length, 0);
  assert.equal((await panel.onUpload([new File(['abc'], 'debug.log')]))[0].status, 'failed');
  assert.equal(calls(`session/${codeOf(1)}/pv_files/upload/`).length, 0);
});

test('跨业务时清理用户撤销的在途上传只请求原业务，旧实例不能继续发送或上传', async t => {
  const { handle, chat, calls, render, state } = uploadFixture(t);
  const respond = state.intercept;
  let finish;
  state.intercept = req => req.url.endsWith('/upload/') ? new Promise(resolve => { finish = resolve; }) : respond(req);
  await handle.open();
  const original = render();
  const file = new File(['x'], '检查.log');
  original.onUploadFilesChange([{ file }]);
  const uploading = original.onUpload([file]);
  await tick();
  await original.onDeleteFile({ file });
  await chat.initForBusiness(23);
  finish(response({ results: [uploadResponse()] }));
  await uploading;
  const deleted = calls(`session/${codeOf(1)}/pv_files/`, 'DELETE');
  assert.equal(deleted.length, 1);
  assert.deepEqual(deleted[0].params, { path: 'files/检查.log', bk_biz_id: '12' });
  await original.onSendMessage('旧会话');
  await original.onUpload([file]);
  assert.equal(calls('session_content/').length, 0);
  assert.equal(calls(`session/${codeOf(1)}/pv_files/upload/`).length, 1);
  assert.equal(chat.session.bizId, 23);
});

test('附件保存失败后新草稿与原附件分离，单独重试只发原消息', async t => {
  const { handle, chat, render, state, calls } = uploadFixture(t);
  await handle.open();
  const file = new File(['x'], '检查.log');
  const [result] = await render().onUpload([file]);
  const respond = state.intercept;
  let finish;
  state.intercept = req => req.url === 'session_content/' ? new Promise(resolve => { finish = resolve; }) : respond(req);
  const saving = render().onSendMessage([asBinary(result)], [[tag('artifact', result.path)]]);
  await tick();
  render()['onUpdate:modelValue']('新的问题');
  finish(failure());
  await saving;
  assert.equal(render().modelValue, '新的问题');
  assert.equal(chat.session.unsentEdit.value.label, '检查.log');
  state.intercept = respond;
  await chat.session.retryEdit(chat.session.unsentEdit.value);
  assert.equal(calls('session_content/')[1].data.content[0].output_id, result.path);
  assert.equal(calls('session_content/batch_delete/').length, 0);
  assert.equal(render().modelValue, '新的问题');
  assert.equal(chat.session.unsentEdit.value, undefined);
});

test('追加被明确拒绝时不覆盖新草稿，手动重试保留标签', async t => {
  let fail;
  const { calls, render, consume, finish } = await steeringFixture(t, req =>
    fail ? steerReceipt(req) : new Promise(resolve => { fail = resolve; }));
  const input = render();
  const schema = [[tag('skill', 'cpu')]];
  const sending = input.onSendMessage('补充', schema);
  await tick();
  input['onUpdate:modelValue']('新草稿');
  fail(steerFailure('INVALID_STEER_INPUT', 400));
  await sending;
  const failed = render().pendingSteers[0];
  assert.equal(failed.content, '补充');
  await failed.retry();
  const request = calls('chat_steer/')[1];
  assert.deepEqual(request.data.property.docSchema, schema);
  await consume(request);
  await finish();
  assert.deepEqual(render().pendingSteers, []);
  assert.equal(render().modelValue, '新草稿');
});

test('追加指令超长或发生 ID 冲突时均不自动转成新提问', async t => {
  const { render, calls, finish } = await steeringFixture(t, () => steerFailure('STEER_MESSAGE_CONFLICT'));
  const input = render();
  await input.onSendMessage('a'.repeat(16001));
  assert.equal(calls('chat_steer/').length, 0);
  input['onUpdate:modelValue']('冲突');
  await input.onSendMessage('冲突');
  assert.equal(render().modelValue, '冲突');
  assert.equal(calls('chat_steer/').length, 1);
  await finish();
  assert.equal(calls('chat_completion/').length, 1);
  assert.equal(calls('session_content/').length, 1);
});

test('同名模型按编码区分，切换保存失败后重新选择深度先保存正确的模型', async t => {
  const { render, handle, state, calls } = setupPanel(t);
  const models = modelList.map(row => ({ ...row, llm_name: '大模型' }));
  let first = true;
  state.intercept = req => {
    if (req.url === 'llms/') return response(models);
    if (req.method === 'PUT' && first) {
      first = false;
      return failure('未保存');
    }
  };
  await handle.open();
  assert.deepEqual(render().models.map(item => item.llm_name), ['大模型 (fast)', '大模型 (think)']);
  await render().onModelChange(models[1]);
  await render().onReasoningEffortChange(models[1], 'high');
  assert.equal(render().selectedModel, '大模型 (think)');
  assert.deepEqual(calls(`session/${codeOf(1)}/`, 'PUT').map(req => req.data), [
    { model: 'think' }, { model: 'think' }, { reasoning_effort: 'high' },
  ]);
});

test('停止生成后迟到的未确认回执不进入待发送列表，不在下一轮重试', async t => {
  let resolve;
  const { calls, render, chat } = await steeringFixture(t, () => new Promise(done => { resolve = done; }));
  const sending = render().onSendMessage('停止前补充');
  await tick();
  const stopping = chat.session.stop();
  resolve(steerFailure('STEER_UNCONFIRMED', 503));
  await Promise.all([sending, stopping]);
  assert.deepEqual(render().pendingSteers, []);
  assert.equal(calls('session_content/stop/').length, 1);
  await render().onSendMessage('新问题');
  assert.equal(calls('chat_steer/').length, 1);
  assert.equal(calls('chat_completion/').length, 2);
  assert.equal(calls('session_content/')[1].data.content, '新问题');
});

test('在首问落库期间追加，等待 RUN_STARTED 后投递且不重复保存消息', async t => {
  const { chat, state, calls } = setup(t, { sessions: [session(1)] });
  let saved;
  state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_steer'] });
    if (req.url === 'session_content/') return new Promise(resolve => { saved = resolve; });
    if (req.url === 'chat_steer/') return steerReceipt(req);
    return runningStream(req);
  };
  await chat.session.init();
  const first = chat.session.send('主问题');
  await tick();
  assert.equal(chat.session.canSteer.value, true);
  const second = chat.session.send('补充要求');
  await tick();
  assert.equal(calls('chat_steer/').length, 0);
  saved(response({ id: 7 }));
  await second;
  assert.equal(calls('chat_steer/')[0].data.input, '补充要求');
  assert.equal(calls('session_content/').length, 1);
  await chat.session.stop();
  await first;
});

test('分支接口迟到时保留用户最后选中的历史，来源点击拒绝跨空间会话', async t => {
  const { chat, state, calls, errors, rows } = setup(t, { sessions: [session(1, 2), session(3)] });
  rows.set(codeOf(1), [user(1, codeOf(1)), answer(2, codeOf(1))]);
  let create;
  state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_fork'] });
    if (req.url.endsWith('/fork/')) return new Promise(resolve => { create = resolve; });
  };
  await chat.session.init();
  const fork = chat.session.handleAgentAction({ id: 'fork' }, [chat.session.displayMessages.value[1]]);
  await tick();
  const selecting = chat.session.switchSession(codeOf(3));
  create(response(session(2, 2)));
  await Promise.all([fork, selecting]);
  assert.equal(chat.session.currentSessionCode.value, codeOf(3));
  assert.equal(calls('session_content/content/').some(req => req.params.session_code === codeOf(2)), false);
  await chat.session.openForkSource({ source_session_code: codeOf(1, 42), source_content_id: 1 });
  assert.equal(chat.session.currentSessionCode.value, codeOf(3));
  assert.match(errors.at(-1), /不属于当前空间/);
});

test('快速切换会话时迟到的模型详情不覆盖当前选择，后台禁止访问时不再写消息', async t => {
  const { chat, state, calls } = setup(t, { sessions: [session(1), session(2), session(3)] });
  let readOld;
  state.intercept = req => {
    if (req.url === 'llms/') return response(modelList);
    if (req.url === `session/${codeOf(2)}/`) return new Promise(resolve => { readOld = resolve; });
    if (req.url === `session/${codeOf(3)}/`) return response({ ...session(3), model: 'think', effective_reasoning_effort: 'high' });
  };
  await chat.session.init();
  const old = chat.session.switchSession(codeOf(2));
  await tick();
  await chat.session.switchSession(codeOf(3));
  readOld(response({ ...session(2), model: 'fast' }));
  await old;
  assert.deepEqual(chat.session.modelSelection.current(), { model: 'think', reasoningEffort: 'high' });
  state.intercept = req => req.url === 'agent/info/' ? agentWith({ allowed_access: false }) : undefined;
  await chat.session.updateAgentInfo();
  assert.equal(chat.session.initialized.value, false);
  await chat.session.send('已撤权');
  assert.equal(calls('session_content/').length, 0);
});

test('原流结束时未确认的追加不会一直等待或投递给后继轮次，移除失败项后不再提示', async t => {
  const { render, errors, calls, finish } = await steeringFixture(t, () => steerFailure('STEER_UNCONFIRMED', 503));
  await render().onSendMessage('第一条');
  await render().onSendMessage('第二条');
  const [removed, waiting] = render().pendingSteers;
  removed.dismiss();
  assert.deepEqual(render().pendingSteers.map(item => item.content), ['第二条']);
  await finish();
  assert.deepEqual(render().pendingSteers, []);
  assert.equal(errors.length, 1);
  assert.match(errors[0], /尚未确认/);
  await render().onSendMessage('新一轮');
  await waiting.retry();
  assert.equal(calls('chat_steer/').length, 2);
});

test('后端已返回分支来源时只显示一条分隔提示，沿用后台记录 ID', async t => {
  const { chat, rows, state } = setup(t, { sessions: [session(1, 2)] });
  const info = { source_session_code: codeOf(1), source_content_id: 2, last_copied_content_id: 12 };
  rows.set(codeOf(1), [user(1, codeOf(1)), answer(2, codeOf(1))]);
  rows.set(codeOf(2), [user(11, codeOf(2)), answer(12, codeOf(2)), {
    id: 13, role: 'info', session_code: codeOf(2), content: '', property: { fork_info: info }, status: 'complete',
  }]);
  state.intercept = req => {
    if (req.url === 'agent/info/') return agentWith({ capabilities: ['session_fork'] });
    if (req.url.endsWith('/fork/')) return response(session(2, 3));
  };
  await chat.session.init();
  await chat.session.handleAgentAction({ id: 'fork' }, [chat.session.messages.value[1]]);
  assert.deepEqual(chat.session.displayMessages.value.map(row => row.id), [11, 12, 13]);
  assert.deepEqual(chat.session.displayMessages.value.at(-1).property.fork_info, info);
});

test('@ 文件区分已有引用与新增文件，只纠正一次组件的延迟聚焦并保留期间的输入', () => {
  let changed;
  class Observer {
    constructor(callback) { changed = callback; }
    observe() {}
    disconnect() { changed = undefined; }
  }
  const mod = {};
  const source = fs.readFileSync(path.join(dir, 'file-mention-caret.ts'), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  new Function('exports', 'MutationObserver', 'Node', outputText)(mod, Observer, { TEXT_NODE: 3 });
  const selection = {
    isCollapsed: true,
    collapse(node, offset) { this.anchorNode = node; this.anchorOffset = offset; },
    getRangeAt() { return { cloneRange: () => ({ startContainer: this.anchorNode, startOffset: this.anchorOffset }) }; },
  };
  const doc = Object.assign(new EventTarget(), { getSelection: () => selection });
  const space = { nodeType: 3, textContent: ' 原文' };
  const files = [{ dataset: { tagValue: 'first' } }];
  const editor = Object.assign(new EventTarget(), {
    ownerDocument: doc, childNodes: [{}, {}], querySelectorAll: () => files, textContent: '@',
    focus() {}, contains: node => node === editor || node === space,
  });
  const pending = mod.trackFileMention(editor);
  files[0] = { dataset: { tagValue: 'first' } };
  changed();
  assert.equal(selection.anchorNode, undefined);
  files.unshift({ dataset: { tagValue: 'second' }, nextElementSibling: { firstChild: space } });
  changed();
  assert.equal(changed, undefined);
  assert.equal(selection.anchorNode, space);
  assert.equal(selection.anchorOffset, 1);
  space.textContent = ' 追加原文';
  selection.collapse(space, 3);
  doc.dispatchEvent(new Event('selectionchange'));
  selection.collapse(editor, 2);
  doc.dispatchEvent(new Event('selectionchange'));
  assert.equal(selection.anchorNode, space);
  assert.equal(selection.anchorOffset, 3);
  assert.equal(pending.signal.aborted, true);
  selection.collapse(editor, 2);
  doc.dispatchEvent(new Event('selectionchange'));
  assert.equal(selection.anchorNode, editor);
  mod.trackFileMention(editor);
  editor.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }));
  assert.equal(changed, undefined);
});

test('清空恢复的附件草稿只删除本地上传，原有历史引用不请求删除', async t => {
  const { render, handle, state, calls } = uploadFixture(t);
  await handle.open();
  const file = new File(['x'], '检查.log');
  const [receipt] = await render().onUpload([file]);
  const cited = [[tag('artifact', 'history.log')]];
  render()['onUpdate:modelValue'](cited);
  const respond = state.intercept;
  state.intercept = req => req.url === 'session_content/' ? failure() : respond(req);
  await render().onSendMessage([asBinary(receipt)], [...cited, [tag('artifact', receipt.path)]]);
  assert.equal(render().modelValue.flat().length, 2);
  const endpoint = `session/${codeOf(1)}/pv_files/`;
  assert.equal(calls(endpoint, 'DELETE').length, 0);
  render()['onUpdate:modelValue']('');
  await tick();
  assert.deepEqual(calls(endpoint, 'DELETE').map(req => req.params.path), [receipt.path]);
});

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
function setupPanel(t, settings, realFrame = false, onCardDrawer, standalone = false) {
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
    location: { href: 'https://monitor.example.com/app/?bizId=12#/home' },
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
  const document = Object.assign(new EventTarget(), { body: {}, querySelector: () => null, getSelection: () => null });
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
    '@blueking/ai-whale-cards': cards,
    '@blueking/ai-whale-cards/generative-ui/vue': {
      createWhaleCardsGenerativeUi: handlers => ({
        handlers,
        registry: Object.fromEntries(Object.keys(whaleCardsCatalog.components).map(type => [type, {}])),
      }),
    },
    './diagnosis-cards': load('./diagnosis-cards'),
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
    './use-ai-selection': load('./use-ai-selection'),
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
        { entryEnabled: true, settings, standalone, getBizId: () => state.bizId, canToggle: () => allowed, onCardDrawer },
        {
          expose: value => {
            handle = value;
          },
          emit() {},
        }
      )
    )
  );
  Object.assign(vm, { settings, standalone, getBizId: () => state.bizId });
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

test('告警结论与四类总结遵循卡片格式，保留 Markdown、数字跳转、明细和展示前的原文', t => {
  const { vm } = setupPanel(t);
  const content = '**${APMService:查询服务}** [详情](./trace)';
  const summary = { content, format: 'markdown' };
  const count = { count: 3, interaction: { type: 'link', target: '#/alerts' } };
  const field = { label: '故障结论', value: { ...summary, addToChatPrompt: { text: '请分析' } } };
  const sample = '${BcsPod:日志原文}';
  const cases = {
    'alert.conclusion': { variant: 'unlinked', fields: [field] },
    'alert.dimension': { summary, items: [{ id: 'd', dimensions: { name: '查询' }, alertCount: count }] },
    'alert.log': { summary, items: [{ id: 'l', sample }] },
    'alert.trace': { summary, items: [{ id: 't', traceId: 'trace-1' }] },
    'alert.event': { summary, groups: [{ id: 'g', title: '事件', items: [{ id: 'e', reason: sample }] }] },
  };
  for (const [type, data] of Object.entries(cases)) {
    const props = whaleCardsCatalog.components[type].props.parse({ blockId: 'block', data });
    const original = structuredClone(props);
    const render = vm.generativeUi.registry[type];
    const node = render({ element: { props, type } }, { attrs: { disabled: true }, slots: {} });
    const shown = node.props.element.props.data;
    assert.equal(node.props.disabled, true);
    assert.equal(node.props.element.props.blockId, 'block');
    assert.deepEqual(props, original);
    const value = type === 'alert.conclusion' ? shown.fields[0].value : shown.summary;
    assert.deepEqual(value, { ...(type === 'alert.conclusion' ? field.value : summary), content: '**查询服务** [详情](./trace)' });
    if (type !== 'alert.conclusion') assert.deepEqual(shown.items ?? shown.groups, data.items ?? data.groups);
  }
});

test('卡片链接允许相对路径、hash 和 HTTP(S)，屏蔽无效目标，事件不触发添加或追问', t => {
  const { vm, window, calls, notifications } = setupPanel(t);
  const tabs = [];
  window.open = (...args) => tabs.push(args);
  const detail = target => vm.generativeUi.handlers.onDetail({ interaction: { type: 'link', target } });
  for (const target of ['#/alerts', './trace', '../event', '/alarm', '?service=web', 'https://example.com/trace']) {
    detail(target);
    assert.deepEqual(tabs.at(-1), [new URL(target, window.location.href).href, '_blank', 'noopener,noreferrer']);
  }
  const invalid = ['', '//example.com', '/\\example.com', 'javascript:void(0)', 'data:text/plain,test', 'https://'];
  for (const target of invalid) detail(target);
  assert.equal(tabs.length, 6);
  assert.equal(notifications.length, invalid.length);
  assert.equal(calls('session_content/').length, 0);
});

test('卡片 drawer 仅向挂载方传递对应的详情事件，失败不泄漏原始信息', async t => {
  const details = [];
  const { vm, handle, notifications } = setupPanel(t, undefined, false, async event => {
    details.push(event);
    if (details.length > 1) throw Error('内部错误');
  });
  const seen = [];
  handle.subscribe(event => seen.push(event));
  const event = {
    blockId: 'd1', blockType: 'alert.dimension',
    interaction: { type: 'drawer', detailRef: { id: 'a1' }, payload: { count: 3 } },
  };
  await vm.generativeUi.handlers.onDetail(event);
  assert.deepEqual(details, [event]);
  assert.equal(notifications.length, 0);
  await vm.generativeUi.handlers.onDetail(event);
  assert.deepEqual(seen, []);
  assert.deepEqual(notifications.map(n => n.message), ['卡片详情暂不可用']);
});

test('未配置抽屉时给出提示，卡片错误与无操作各自处理', async t => {
  const { vm, notifications } = setupPanel(t);
  const { onDetail } = vm.generativeUi.handlers;
  await onDetail({ interaction: { type: 'drawer', detailRef: { id: 'a' } } });
  await onDetail({ interaction: { type: 'error', message: '无法查看告警' } });
  await onDetail({ interaction: { type: 'none' } });
  assert.deepEqual(notifications.map(n => n.message), ['卡片详情暂不可用', '无法查看告警']);
});

test('清空或发送后残留的空段落不占用诊断引用的首行', async t => {
  const { vm, handle, render, calls } = setupPanel(t);
  await handle.open();
  const event = {
    blockId: 'trace', blockType: 'alert.trace', content: 'span-1', label: 'Span ID',
    reference: { panel: 'trace_analysis', displayText: 'span-1' },
  };
  for (const draft of ['', [], [[]], [[{ type: 'text', text: '' }]], [[], [{ type: 'text', text: '  ' }]], ' \n\t']) {
    render()['onUpdate:modelValue'](draft);
    vm.generativeUi.handlers.onAddToChat(event);
    const lines = render().modelValue;
    assert.equal(lines.length, 2);
    assert.deepEqual(lines[0], [{ type: 'text', text: 'Trace 分析：' }]);
    assert.equal(lines[1][0].data.label, 'Span ID = span-1');
  }
  assert.equal(calls('session_content/').length, 0);
});

test('卡片引用接在已有内容的下一行，保留正文内部空行和文件标签', async t => {
  const { vm, handle, render } = setupPanel(t);
  await handle.open();
  const text = value => [{ type: 'text', text: value }];
  const file = [{ type: 'tag', data: { type: 'artifact', label: 'trace.md', value: '/trace.md' } }];
  const event = {
    blockId: 'summary', blockType: 'alert.conclusion', content: '查询超时',
    reference: { panel: 'summary', displayText: '查询超时' },
  };
  for (const [draft, expected] of [
    ['已有内容', [text('已有内容')]],
    ['原文\r\n\r\n下一段\r\n', [text('原文'), text(''), text('下一段')]],
    [[text('保留  '), [], file, [], text('  ')], [text('保留  '), [], file]],
    [[file], [file]],
  ]) {
    render()['onUpdate:modelValue'](draft);
    vm.generativeUi.handlers.onAddToChat(event);
    const lines = render().modelValue;
    assert.deepEqual(lines.slice(0, -1), [...expected, text('诊断总结：')]);
    assert.equal(lines.at(-1)[0].data.type, 'diagnosis-reference');
  }
});

test('同组字段逐行追加，重复点击不改草稿，新引用不插回此前的段落', async t => {
  const { vm, handle, render } = setupPanel(t);
  await handle.open();
  const add = content => vm.generativeUi.handlers.onAddToChat({
    blockId: 'trace', blockType: 'alert.trace', content,
    reference: { panel: 'trace_analysis', displayText: content },
  });
  add('span-1');
  add('trace-1');
  add('service-1');
  const lines = render().modelValue;
  assert.equal(lines.length, 4);
  assert.equal(lines[0][0].text, 'Trace 分析：');
  assert.deepEqual(lines.slice(1).map(line => line[0].data.label), ['span-1', 'trace-1', 'service-1']);
  const edited = [...lines, [{ type: 'text', text: '再核对一下' }], []];
  render()['onUpdate:modelValue'](edited);
  add('span-1');
  assert.deepEqual(render().modelValue, edited);
  add('span-2');
  const result = render().modelValue;
  assert.deepEqual(result.slice(0, -2), edited.slice(0, -1));
  assert.equal(result.at(-2)[0].text, 'Trace 分析：');
  assert.equal(result.at(-1)[0].data.label, 'span-2');
});

test('新版卡片添加引用保留 Markdown 原文，去重且不发消息', async t => {
  const { vm, handle, calls, render } = setupPanel(t);
  await handle.open();
  const content = '**查询超时** [详情](#/trace)';
  const event = {
    blockId: 'summary', blockType: 'alert.conclusion', content, label: '故障结论',
    reference: { panel: 'summary', displayText: content }, prompt: { text: '请检查' },
  };
  vm.generativeUi.handlers.onAddToChat(event);
  vm.generativeUi.handlers.onAddToChat(event);
  const tags = render().modelValue.flat().filter(node => node.type === 'tag');
  assert.equal(tags.length, 1);
  assert.equal(tags[0].data.label, '故障结论 = ' + content);
  assert.deepEqual(JSON.parse(tags[0].data.value), event.reference);
  assert.equal(calls('session_content/').length, 0);
});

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

test('业务页允许跨段划词，聊天内仅接受同一条助手正文，跨消息、输入区和整页全选不触发', t => {
  const { load } = setup(t);
  const { allowAiSelection } = load('./use-ai-selection');
  const reply = { contains: el => el.reply === reply };
  const element = (inWhale, reply, inEditor = false) => ({
    nodeType: 1,
    reply,
    matches: () => false,
    closest(selector) {
      if (selector === '.ai-whale-window') return inWhale;
      if (selector === '.ai-assistant-message-content') return reply;
      return inEditor && selector.includes('contenteditable');
    },
  });
  const page = element(false);
  const answer = element(true, reply);
  const check = (start, end, ancestor = start) => allowAiSelection({
    startContainer: { nodeType: 3, parentElement: start },
    endContainer: end,
    commonAncestorContainer: ancestor,
  });
  assert.ok(check(page, element(false)));
  assert.ok(check(answer, element(true, reply)));
  assert.equal(check(answer, element(true, {})), false);
  assert.equal(check(element(true), element(true)), false);
  assert.equal(check(page, answer), false);
  assert.equal(check(answer, page), false);
  assert.equal(check(page, element(false, null, true)), false);
  assert.equal(check(page, page, { nodeType: 1, matches: s => s.includes('body') }), false);
});

test('嵌套微前端使用真实选区定位，滚动关闭后可再次划同词，停用后旧菜单不再定位', async t => {
  const { load } = setup(t);
  const { useAiSelection } = load('./use-ai-selection');
  const text = { nodeType: 1, closest: () => null, matches: () => false };
  const range = {
    startContainer: text, endContainer: text, commonAncestorContainer: text,
    getBoundingClientRect: () => ({ left: 4, top: 12, bottom: 32, width: 50, height: 20 }),
  };
  const rootOf = range => Object.assign(new EventTarget(), {
    getSelection: () => ({ rangeCount: 1, getRangeAt: () => range }),
  });
  const atHost = shadowRoot => ({ collapsed: true, startContainer: { childNodes: [{ shadowRoot }] }, startOffset: 0 });
  const inner = rootOf(range);
  const outer = rootOf(atHost(inner));
  const popup = Object.assign(new EventTarget(), { offsetWidth: 130, offsetHeight: 30, style: {} });
  let selected = '接口异常';
  const doc = Object.assign(rootOf(atHost(outer)), {
    getSelection: () => ({
      rangeCount: 1, getRangeAt: () => atHost(outer), toString: () => selected,
      removeAllRanges() { selected = ''; },
    }),
    documentElement: { clientWidth: 400, clientHeight: 180 },
    querySelector: s => s.startsWith('.ai-selection-popover') ? popup : null,
  });
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const enabled = vue.shallowRef(true);
  const menu = scope.run(() => useAiSelection(doc, () => enabled.value));
  await menu.handleSelectionChange('接口异常');
  assert.deepEqual(popup.style, { left: '8px', top: '42px' });
  assert.equal(menu.selectionVisible.value, true);
  outer.dispatchEvent(new Event('scroll'));
  assert.equal(menu.selectionVisible.value, false);
  assert.equal(selected, '');
  assert.equal(menu.selectionKey.value, 0);
  await vue.nextTick();
  assert.equal(menu.selectionKey.value, 1);
  assert.equal(menu.selectionText.value, '');
  await menu.handleSelectionChange('接口异常');
  assert.equal(menu.selectionVisible.value, true);
  selected = '刚划选的新词';
  inner.dispatchEvent(new Event('scroll'));
  assert.equal(selected, '刚划选的新词');
  await vue.nextTick();
  const previous = menu.selectionExcludes.value;
  enabled.value = false;
  assert.ok(previous.includes('*'));
  await menu.handleSelectionChange('延迟触发');
  assert.equal(menu.selectionVisible.value, false);
  enabled.value = true;
  assert.ok(!menu.selectionExcludes.value.includes('*'));
});

test('独立划词只预取一次智能体配置，首次引用恢复最近会话且没有悬浮球和全局快捷键', async t => {
  const { render, calls, vm, listeners, chat, requests } = setupPanel(t, undefined, false, undefined, true);
  await tick();
  assert.deepEqual(requests.map(req => req.url), ['agent/info/']);
  assert.equal(render('Nimbus'), undefined);
  assert.equal(render(), undefined);
  listeners.get('keydown')({ key: 'i', preventDefault: assert.fail });
  assert.equal(vm.visible, false);
  const menu = render('AiSelection');
  assert.equal(menu.shortcuts[0].id, 'ai-whale-cite');
  await menu.onSelectShortcut(menu.shortcuts[0], '查询耗时');
  assert.equal(render().cite, '查询耗时');
  assert.equal(vm.visible, true);
  assert.equal(chat.session.currentSessionCode.value, codeOf(1));
  assert.equal(calls('agent/info/').length, 1);
  assert.equal(calls('session/', 'POST').length, 0);
  assert.equal(calls('session_content/').length, 0);
  assert.equal(calls('chat_completion/').length, 0);
});

test('首次划词遇到空会话列表只填草稿，普通发送时才创建会话并携带一次引用', async t => {
  const { chat, calls, requests } = setup(t);
  const current = chat.session;
  current.preparePopup();
  current.preparePopup();
  await tick();
  assert.deepEqual(requests.map(req => req.url), ['agent/info/']);
  assert.equal(current.enablePopup.value, true);
  await current.init(undefined, 'popup');
  current.cite.value = '引用的错误';
  assert.equal(current.currentSessionCode.value, '');
  assert.equal(calls('session/', 'POST').length, 0);
  await current.send('解释原因');
  await tick();
  assert.equal(calls('session/', 'POST').length, 1);
  assert.equal(calls('session_content/').length, 1);
  assert.equal(calls('session_content/')[0].data.property.extra.cite, '引用的错误');
  assert.equal(calls('chat_completion/').length, 1);
});

test('智能体配置未就绪或明确关闭时不启用划词，预取失败不阻塞用户主动重试', async t => {
  const { chat, state, calls, errors } = setup(t);
  const current = chat.session;
  state.intercept = req => req.url === 'agent/info/' ? failure() : undefined;
  current.preparePopup();
  assert.equal(current.enablePopup.value, false);
  await tick();
  assert.equal(current.enablePopup.value, false);
  assert.deepEqual(errors, []);
  state.intercept = req => req.url === 'agent/info/'
    ? agentWith({ conversation_settings: { enable_word_selection_popup: false } })
    : undefined;
  await current.init();
  assert.equal(calls('agent/info/').length, 2);
  assert.equal(current.initialized.value, true);
  assert.equal(current.enablePopup.value, false);
});

test('生成中划词保留草稿和会话，手动选择表单只回填，关闭后仍可继续输入', async t => {
  const { state, chat, calls, handle, render, events } = setupPanel(t, {
    shortcuts: [{ id: 'explain', name: '解读', components: [{ key: 'body', type: 'textarea', fillBack: true }] }],
  });
  await handle.open();
  state.intercept = runningStream;
  await chat.session.send('诊断');
  await tick();
  const draft = [[tag('artifact', '报告.md'), { type: 'text', text: '保留草稿' }]];
  chat.session.inputValue.value = draft;
  const { shortcuts, onSelectShortcut } = render('AiSelection');
  await onSelectShortcut(shortcuts[0], '接口超时');
  assert.equal(render().cite, '接口超时');
  assert.deepEqual(chat.session.inputValue.value, draft);
  await onSelectShortcut(shortcuts[1], '多行\n内容');
  assert.equal(render().selectedShortcut.formModel.body, '多行\n内容');
  assert.equal(events.find(event => event.type === 'shortcut-click').source, 'popup');
  await render().onShortcutClose();
  assert.deepEqual(chat.session.inputValue.value, draft);
  assert.equal(chat.session.currentSessionCode.value, codeOf(1));
  assert.equal(calls('session/', 'POST').length, 0);
  assert.equal(calls('session_content/stop/').length, 0);
  assert.equal(calls('chat_steer/').length, 0);
  assert.equal(calls('chat_completion/').length, 1);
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
  assert.ok(!selection.excludeSelectors.includes('.ai-whale-window'));
  assert.match(selection.excludeSelectors.join(','), /contenteditable/);
  assert.match(selection.excludeSelectors.join(','), /message-group-enabled-selection/);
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
  await local.onSelectShortcut(local.shortcuts[0], '旧业务的引用');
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
  assert.equal(initial.enableMessageMinimap, true);
  const current = chat.session;
  const sending = Promise.withResolvers();
  state.intercept = req => req.url === 'session_content/' ? sending.promise : runningStream(req);
  const request = initial.onSendMessage('提问');
  const pending = render().messageStatus;
  dockPanel(handle);
  await vue.nextTick();
  sending.resolve(response({ id: 1 }));
  assert.equal(pending, 'pending');
  assert.equal(render().enableMessageMinimap, true);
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
  assert.equal(render().enableMessageMinimap, true);
  assert.equal(render().messages, messages);
  assert.equal(render().messageStatus, 'streaming');
  dockPanel(handle);
  const stopping = render().onStopSending();
  assert.equal(render().messageStatus, 'stop-loading');
  vm.switchMode('fullScreen');
  assert.equal(render().enableMessageMinimap, true);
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

test('未注册告警侧栏的普通浮窗可以进入全屏，按 Esc 后回到浮窗并保留草稿', async t => {
  const { handle, vm, document, render } = setupPanel(t, undefined, true);
  await handle.open();
  handle.setInputContent('继续分析诊断结论');
  const draft = render().modelValue;
  vm.switchMode('fullScreen');
  assert.equal(vm.windowMode, 'fullScreen');
  assert.equal(pressEscape(document).defaultPrevented, true);
  assert.equal(vm.windowMode, 'float');
  assert.deepEqual(render().modelValue, draft);
});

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
  const tools = getMessageTools(chat.session.features.value, [{ id: 'sample', name: '操作' }]);
  assert.deepEqual(chat.session.features.value.messageDelete, { assistant: true, user: false });
  assert.deepEqual(hidden(tools.messageTools), ['share', 'fork', 'copy']);
  assert.deepEqual(tools.messageTools.filter(tool => !tool.hidden).map(tool => tool.id), ['whale-selection-sample']);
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
