const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const trace = path.resolve(__dirname, '../src/trace');
const vue = require(require.resolve('vue', { paths: [trace] }));
const fileName = path.join(trace, 'components/ai-whale/tool-call-detail.tsx');
const { outputText } = ts.transpileModule(fs.readFileSync(fileName, 'utf8'), {
  fileName,
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React },
});
const mod = {};
const deps = {
  vue,
  'vue-i18n': { useI18n: () => ({ t: (s, vars) => s.replace(/\{(\w+)\}/g, (_, key) => vars[key]) }) },
};
new Function('exports', 'require', 'React', outputText)(mod, id => deps[id], { createElement: vue.h });

function mount(call, status = 'complete', pending = false) {
  const props = vue.reactive({ call, status, pending });
  const render = mod.default.setup(props);
  const nodes = tree => Array.isArray(tree) ? tree.flatMap(nodes)
    : typeof tree === 'object' && tree ? [tree, ...nodes(tree.children)] : [tree];
  const text = () => nodes(render()).filter(x => typeof x === 'string').join(' ');
  const click = index => nodes(render()).filter(x => x?.type === 'button')[index].props.onClick();
  return { props, text, click };
}

test('先展示动作和状态，展开后只展示参数要求，原文按需查看', () => {
  const content = JSON.stringify({ input_schema: { required: ['bk_biz_id', 'alert_id'] } });
  const { text, click } = mount({
    function: { name: 'lookup_tool_schema', description: '查看参数 · 查询告警', arguments: '{"tool_name":"list_alerts"}' },
    toolMessage: { status: 'complete', content, duration: 12.75 },
  });
  assert.match(text(), /查看参数 · 查询告警.*成功.*13 ms/);
  assert.doesNotMatch(text(), /input_schema|list_alerts|必填/);
  click(0);
  assert.match(text(), /必填字段.*业务 ID（自动填入）.*告警 ID/);
  assert.doesNotMatch(text(), /input_schema|描述|返回内容/);
  click(1);
  assert.ok(text().includes(content));
  assert.match(text(), /lookup_tool_schema.*list_alerts/);
  click(0);
  click(0);
  assert.doesNotMatch(text(), /input_schema/);
});

test('参数流结束后等待实际结果，兼容历史会话无标题、错误和中止', () => {
  const { props, text, click } = mount({ function: { name: 'execute_tool', arguments: '{' } }, 'complete', true);
  assert.match(text(), /进行中/);
  props.call.function.arguments = '{"tool_name":"list_alerts"}';
  assert.match(text(), /执行查询 · list_alerts/);
  props.pending = false;
  assert.match(text(), /未确认/);
  props.status = 'stop';
  assert.match(text(), /已停止/);
  props.call.toolMessage = { status: 'error', content: '{"message":"条件缺失"}' };
  click(0);
  assert.match(text(), /失败.*条件缺失/);
  props.call.toolMessage = { status: 'complete', error: true, content: '未找到该工具' };
  assert.match(text(), /失败.*未找到该工具/);
});

test('查询条数不冒充总数，截断内容不推断为零，技术详情保留原文', () => {
  const { props, text, click } = mount({
    function: { name: 'execute_tool', arguments: '{}' },
    toolMessage: { status: 'success', duration: 0.5, content: '{"data":[{}],"total":3}' },
  });
  click(0);
  assert.match(text(), /< 1 ms.*本次返回 1 条记录/);
  props.call.toolMessage.content = '{"data":[],"host_truncation":{"returned_rows":0}}';
  assert.match(text(), /仅展示部分/);
  const raw = '{"value":' + '9'.repeat(18) + '\n[结果过长，已截断]';
  props.call.toolMessage.content = raw;
  assert.match(text(), /仅展示部分/);
  assert.doesNotMatch(text(), /本次返回/);
  click(1);
  assert.ok(text().includes(raw));
  assert.doesNotMatch(text(), /调用参数/);
});
