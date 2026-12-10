const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

function load(file, mocks, window, document) {
  const code = ts.transpileModule(fs.readFileSync(path.join(__dirname, '../src', file), 'utf8'), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  }).outputText;
  const exports = {};
  new Function('exports', 'require', 'window', 'document', code)(exports, id => {
    assert.ok(id in mocks, id);
    return mocks[id];
  }, window, document);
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

test('独立 trace 可以发起诊断，宿主显式关闭时不可发起', () => {
  const window = {};
  const { subscribeAiWhaleEntryEnabled } = load('trace/components/ai-whale/handle.ts', {}, window);
  const states = [];
  subscribeAiWhaleEntryEnabled(enabled => states.push(enabled));
  window.__BK_WEWEB_DATA__ = { enableAiAssistant: false };
  subscribeAiWhaleEntryEnabled(enabled => states.push(enabled));
  window.__POWERED_BY_BK_WEWEB__ = true;
  window.__BK_WEWEB_DATA__ = {};
  subscribeAiWhaleEntryEnabled(enabled => states.push(enabled));
  assert.deepEqual(states, [true, false, false]);
});
