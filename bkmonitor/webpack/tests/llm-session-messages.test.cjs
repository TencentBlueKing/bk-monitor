const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const helper = require('../src/trace/node_modules/@blueking/chat-helper');
const vue = require('../src/trace/node_modules/vue');

const context = { appName: 'demo', bizId: 2, sessionId: 's1' };
const base = path.resolve(__dirname, '../src/trace/components/llm-session');

function load(file, imports, globals = {}) {
  const source = fs.readFileSync(path.join(base, file), 'utf8');
  const js = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  new Function('exports', 'require', ...Object.keys(globals), js)(
    exports,
    id => {
      assert.ok(id in imports, id);
      return imports[id];
    },
    ...Object.values(globals)
  );
  return exports;
}

const transform = load('utils/transform.ts', {
  '@blueking/chat-helper': helper,
  '@blueking/chat-x': { MessageRole: helper.MessageRole },
});
function harness(globals) {
  const calls = [];
  const services = load('services/messages.ts', {
    '../utils/transform': transform,
    'monitor-api/modules/llm_web': {
      listSessionMessages(params, { signal }) {
        const request = Promise.withResolvers();
        calls.push({ params, signal, ...request });
        return request.promise;
      },
    },
  });
  const hooks = load('hooks/use-session-messages.ts', { vue, '../services/messages': services }, globals);
  const scope = vue.effectScope();
  const open = () => scope.run(() => hooks.useSessionMessages({ context }));
  const turn = traceId => scope.run(() => hooks.useTurnProcess({ context, traceId }));
  return { calls, scope, open, turn };
}

function message(id, role, extra = {}) {
  return { id, message_id: id, role, content: id, status: 'complete', ...extra };
}

const session = {
  links: [
    { message_id: 'q', trace_id: 'first' },
    { message_id: 'missing-answer', trace_id: 'second' },
    { message_id: 'a', trace_id: 'first' },
  ],
  messages: [
    message('q', 'user', { created_at: '2025-01-01T00:00:00Z' }),
    message('missing-answer', 'user'),
    message('a', 'assistant', { created_at: '2025-01-01T08:00:04.250+08:00' }),
  ],
};
const flush = () => new Promise(resolve => setImmediate(resolve));

test('按 links 关联问答，保留不完整轮次，缺时间或时间倒序时不显示耗时', () => {
  const turns = transform.toSessionTurns(session);
  assert.deepEqual(
    turns.map(t => t.traceId),
    ['first', 'second']
  );
  assert.equal(turns[0].question.messageId, 'q');
  assert.equal(turns[0].answer.content, 'a');
  assert.equal(turns[0].duration, 4250);
  assert.equal(turns[1].answer, undefined);
  assert.equal(turns[1].duration, undefined);
  const messages = [...session.messages.slice(0, 2), message('a', 'assistant', { created_at: '2024-01-01T00:00:00Z' })];
  assert.equal(transform.toSessionTurns({ ...session, messages })[0].duration, undefined);
});

test('按 Trace 建立独立的提问组和回复组，采集缺失时保留吸顶边界且不生成假消息', () => {
  const turns = transform.toSessionTurns(session);
  turns.push({ traceId: 'third', answer: { role: 'assistant', messageId: 'only-answer' } });
  const { groups, messages } = transform.toSessionGroups(turns);
  assert.deepEqual(
    groups.map(g => [g.type, g.messages.map(m => m.messageId)]),
    [
      ['user', ['q']],
      ['assistant', ['a']],
      ['user', ['missing-answer']],
      ['assistant', []],
      ['user', []],
      ['assistant', ['only-answer']],
    ]
  );
  assert.deepEqual(
    messages.map(m => m.messageId),
    ['q', 'a', 'missing-answer', 'only-answer']
  );
  assert.equal(new Set(groups.map(g => g.uid)).size, groups.length);
  assert.deepEqual(
    transform.toSessionGroups(turns).groups.map(g => g.uid),
    groups.map(g => g.uid)
  );
  assert.equal(groups[3].turn, turns[1]);
  assert.equal(groups[5].turn, turns[2]);
  assert.deepEqual(transform.toSessionGroups([]), { groups: [], messages: [] });
});

test('Trace 入口按最后结束的一轮取会话状态，末轮缺终答时不展示历史状态', () => {
  const ended = (createdAt, status) => ({ answer: { createdAt, status } });
  assert.equal(transform.getSessionStatus([]), '');
  assert.equal(transform.getSessionStatus([ended(200, 'error'), ended(300, 'complete')]), 'success');
  assert.equal(transform.getSessionStatus([ended(400, 'error'), ended(300, 'complete')]), 'error');
  assert.equal(transform.getSessionStatus([ended(400, 'complete'), { question: {} }]), '');
});

test('思考和中间回复保持顺序，工具结果按调用 ID 关联且不重复展示', () => {
  const items = [
    message('r', 'reasoning', { content: ['step'] }),
    message('middle', 'assistant'),
    message('call', 'assistant', {
      content: '',
      tool_calls: ['a', 'b'].map(id => ({ id, type: 'function', function: { name: 'query', arguments: '{}' } })),
    }),
    message('b2', 'tool', { tool_call_id: 'b', duration: 1.5, error: 'failed', status: 'error' }),
    message('a2', 'tool', { tool_call_id: 'a', duration: 23 }),
  ];
  const result = transform.toProcessMessages(items);
  assert.deepEqual(
    result.map(m => m.messageId),
    ['r', 'middle', 'call']
  );
  assert.deepEqual(result[0].content, ['step']);
  const [first, second] = result[2].toolCalls;
  assert.equal(first.toolMessage.content, 'a2');
  assert.equal(first.toolMessage.duration, 23);
  assert.equal(second.toolMessage.error, 'failed');
  assert.equal(second.toolMessage.status, 'error');
  assert.equal(items[2].tool_calls[0].toolMessage, undefined);
});

test('首屏只请求 session，首次展开才请求对应 process，快速收起、重复展开和空结果均不重复请求', async () => {
  const { calls, open, turn, scope } = harness();
  const page = open();
  assert.deepEqual(calls[0].params, { app_name: 'demo', bk_biz_id: 2, mode: 'session', session_id: 's1' });
  calls[0].resolve(session);
  await flush();
  const [first, second] = page.data.value.map(t => turn(t.traceId));
  assert.equal(calls.length, 1);
  assert.equal(first.expanded.value, false);
  first.toggle();
  assert.equal(first.expanded.value, true);
  assert.deepEqual(calls[1].params, { app_name: 'demo', bk_biz_id: 2, mode: 'process', trace_id: 'first' });
  first.toggle();
  first.toggle();
  first.toggle();
  assert.equal(calls.length, 2);
  calls[1].resolve({ messages: [] });
  await flush();
  assert.equal(first.expanded.value, false);
  first.toggle();
  assert.deepEqual(first.data.value, []);
  assert.equal(calls.length, 2);
  assert.equal(second.data.value, undefined);
  assert.equal(page.data.value[0].answer.content, 'a');
  scope.stop();
});

test('长过程分帧挂载，收起暂停，重开沿用进度，销毁后无残留任务', async () => {
  const frames = new Map();
  let id = 0;
  const { calls, turn, scope } = harness({
    requestAnimationFrame: cb => {
      frames.set(++id, cb);
      return id;
    },
    cancelAnimationFrame: key => frames.delete(key),
  });
  const first = turn('first');
  first.toggle();
  const messages = Array.from({ length: 133 }, (_, i) => message(String(i), 'assistant'));
  calls[0].resolve({ messages });
  await flush();
  const initial = first.limit.value;
  assert.ok(initial > 0 && initial < messages.length);
  assert.equal(frames.size, 1);
  first.toggle();
  await vue.nextTick();
  assert.equal(frames.size, 0);
  first.toggle();
  await vue.nextTick();
  assert.ok(first.limit.value > initial);
  assert.equal(calls.length, 1);
  const previous = first.limit.value;
  const step = frames.get(id);
  frames.delete(id);
  step();
  assert.ok(first.limit.value > previous);
  scope.stop();
  assert.equal(frames.size, 0);
});

test('并发轮次独立，过程失败可重试，关闭后迟到的响应不回填', async () => {
  const { calls, turn, scope } = harness();
  const first = turn('first');
  const second = turn('second');
  first.toggle();
  second.toggle();
  calls[1].resolve({ messages: [message('step', 'assistant')] });
  calls[0].reject(new Error('failed'));
  await flush();
  assert.equal(first.failed.value, true);
  assert.equal(second.data.value[0].content, 'step');
  second.toggle();
  second.toggle();
  const retry = first.load();
  assert.equal(calls.length, 3);
  assert.equal(calls[2].params.trace_id, 'first');
  scope.stop();
  assert.equal(calls[2].signal.aborted, true);
  calls[2].resolve({ messages: [message('stale', 'assistant')] });
  await retry;
  assert.equal(first.data.value, undefined);
});

test('首屏加载失败与空会话分开处理，重新请求成功后清除失败状态', async () => {
  const { calls, open, scope } = harness();
  const page = open();
  calls[0].reject(new Error('failed'));
  await flush();
  assert.equal(page.failed.value, true);
  const retry = page.load();
  calls[1].resolve({ links: [], messages: [] });
  await retry;
  assert.equal(page.failed.value, false);
  assert.deepEqual(page.data.value, []);
  scope.stop();
});
