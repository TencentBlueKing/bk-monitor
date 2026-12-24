const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const vue = require(require.resolve('vue', { paths: [path.resolve(__dirname, '../src/trace')] }));

const file = path.resolve(__dirname, '../src/trace/components/ai-whale/session-history.tsx');
const compile = file => ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  fileName: file,
  compilerOptions: {
    target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React, jsxFactory: 'h',
  },
}).outputText;
const pagination = {};
new Function('exports', compile(path.join(path.dirname(file), 'session-pagination.ts')))(pagination);
const dependencies = {
  './session-pagination': pagination,
  vue,
  'vue-i18n': { useI18n: () => ({ t: text => text }) },
  '@blueking/chat-x': { CHAT_Z_INDEX: 1 },
  'bkui-vue': { Input: 'input', Exception: 'aside', OverflowTitle: 'span', PopConfirm: 'span' },
  'bkui-vue/lib/icon': { Search: 'i' },
};
const component = {};
new Function('require', 'exports', 'h', compile(file))(id => dependencies[id], component, vue.h);

test('会话按监控时区分组，跨日及夏令时边界以当地日历为准', t => {
  t.mock.timers.enable({ apis: ['Date'], now: new Date('2026-03-09T06:30:00Z') });
  const rows = [
    { createdAt: '2026-03-09T01:00:00Z', sessionCode: 'a' },
    { createdAt: '2026-03-08T07:45:00Z', sessionCode: 'b' },
    { createdAt: 'invalid', sessionCode: 'c' },
  ];
  const grouped = zone => component.groupSessions(rows, key => key, zone)
    .map(bucket => [bucket.key, bucket.sessions.map(item => item.sessionCode)]);
  assert.deepEqual(grouped('Asia/Shanghai'), [['today', ['a']], ['yesterday', ['b']], ['before', ['c']]]);
  assert.deepEqual(grouped('America/Los_Angeles'), [['today', ['a']], ['yesterday', ['b']], ['before', ['c']]]);
  assert.deepEqual(grouped('America/New_York'), [['yesterday', ['a', 'b']], ['before', ['c']]]);
});

function mountPanel(t, height, props) {
  let loads = 0;
  const input = vue.shallowReactive({ sessions: [], hasMore: true, loadingMore: false, ...props });
  // 模拟节点尺寸，在 Vue 真实挂载、更新和模板引用就绪后观察面板是否请求下一页。
  let button;
  const node = () => ({ scrollHeight: height, clientHeight: 200, children: [], parent: null });
  const renderer = vue.createRenderer({
    createElement(tag) {
      const el = node();
      if (tag === 'button') button = el;
      return el;
    },
    createComment: node, createText: node,
    insert(el, parent, anchor) {
      el.parent = parent;
      const at = parent.children.indexOf(anchor);
      parent.children.splice(at < 0 ? parent.children.length : at, 0, el);
    },
    remove(el) { el.parent?.children.splice(el.parent.children.indexOf(el), 1); },
    parentNode: el => el.parent,
    nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1] || null,
    setText() {}, setElementText() {}, patchProp(el, key, _prev, next) { el[key] = next; },
  });
  const app = renderer.createApp({
    render: () => vue.h(component.default, { ...input, onLoadMore: () => { loads++; } }),
  });
  app.mount(node());
  t.after(() => app.unmount());
  return { input, loads: () => loads, button: () => button };
}

test('过滤后的会话不满一屏时自动翻页，收到下一页后重新检查', async t => {
  const panel = mountPanel(t, 160);
  await vue.nextTick();
  assert.equal(panel.loads(), 1);
  // 下一页仍全部属于其他业务，过滤后的可见记录依然为空。
  panel.input.sessions = [];
  await vue.nextTick();
  await vue.nextTick();
  assert.equal(panel.loads(), 2);
});

for (const [label, height, props] of [
  ['列表已可滚动', 280, {}],
  ['请求进行中', 160, { loadingMore: true }],
  ['已到最后一页', 160, { hasMore: false }],
]) {
  test(label + '时不自动翻页', async t => {
    const panel = mountPanel(t, height, props);
    await vue.nextTick();
    assert.equal(panel.loads(), 0);
  });
}


test('自动补页到达上限后，不足一屏仍可按需手工加载', async t => {
  const panel = mountPanel(t, 160);
  for (let i = 0; i < 10; i++) {
    await vue.nextTick();
    panel.input.sessions = [];
  }
  await vue.nextTick();
  assert.equal(panel.loads(), 5);
  panel.button().onClick();
  assert.equal(panel.loads(), 6);
  panel.input.loadingMore = true;
  await vue.nextTick();
  assert.equal(panel.button().disabled, true);
});
