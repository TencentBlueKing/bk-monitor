const Vue = require('vue');

const { transformSync } = require('@babel/core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const { compileTemplate, parseComponent } = require('vue/compiler-sfc');

const root = path.join(__dirname, '../src/monitor-pc');
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const safeLogFile = 'components/safe-log/safe-log.tsx';
const jobUrl = 'https://job.example.test';
const formPath = 'pages/uptime-check/uptime-check-task/uptime-check-form/';

// 使用 Vue 2 的 JSX 和模板编译器，直接检查最终的文本节点、链接属性和 domProps。
function load(file, dependencies = {}) {
  const sfc = file.endsWith('.vue') && parseComponent(read(file));
  const result = ts.transpileModule(sfc ? sfc.script.content : read(file), {
    fileName: sfc ? 'component.ts' : file,
    reportDiagnostics: true,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2020,
      experimentalDecorators: true,
      jsx: ts.JsxEmit.Preserve,
    },
  });
  assert.equal(result.diagnostics.length, 0, file);
  const code = file.endsWith('.tsx')
    ? transformSync(result.outputText, {
        configFile: false,
        babelrc: false,
        presets: ['@vue/babel-preset-jsx'],
      }).code
    : result.outputText;
  const exports = {};
  const dependency = id => {
    // PC 和 FTA 的 @ 指向不同目录，只有相对导入解析到真实文件时才复用已编译的 SafeLog。
    if (path.resolve(root, path.dirname(file), `${id}.tsx`) === path.join(root, safeLogFile)) {
      return safeLogModule;
    }
    return dependencies[id] ?? (sfc ? {} : require(id));
  };
  new Function('exports', 'require', 'window', code)(exports, dependency, { bk_job_url: jobUrl, i18n: { t: s => s } });
  return exports;
}

const utils = load('components/safe-log/utils.ts');
const safeLogModule = load(safeLogFile, { './utils': utils });
const SafeLog = safeLogModule.default;
const render = text => new SafeLog({ propsData: { text } })._render();

function compilePage(file) {
  const source = parseComponent(read(file)).template.content;
  const template = compileTemplate({ source, transformAssetUrls: false, isProd: true });
  assert.deepEqual(template.errors, [], file);
  return new Function(`${template.code}\nreturn { render, staticRenderFns }`)();
}

function findNode(node, predicate) {
  if (predicate(node)) return node;
  for (const child of node.children || []) {
    const match = findNode(child, predicate);
    if (match) return match;
  }
}

test('日志标签、事件属性和编码内容只产生文本节点，保留换行和缩进', () => {
  const text = '  <img src="invalid" onerror="ignored">\n\t<svg><title>info</title></svg>\n&lt;a&gt; &amp;';
  const tree = render(text);
  assert.equal(tree.data?.domProps, undefined);
  assert.equal(tree.children.length, 1);
  assert.equal(tree.children[0].tag, undefined);
  assert.equal(tree.children[0].text, text);
});

test('只重建可信 JOB 链接，不复制日志中的样式和窗口属性', () => {
  const tree = render(
    '前\n<a target="_self" href="/jobs/42?a=1&amp;b=2" style="color:red">任务详情</a>' +
      "<a href='https://job.example.test/jobs/43'>下一条</a>\n后"
  );
  const [before, first, second, after] = tree.children;
  assert.equal(before.text, '前\n');
  assert.equal(first.tag, 'a');
  assert.deepEqual(first.data.attrs, {
    href: `${jobUrl}/jobs/42?a=1&b=2`,
    target: '_blank',
    rel: 'noopener noreferrer',
  });
  assert.equal(first.data.style, undefined);
  assert.equal(first.children[0].text, '任务详情');
  assert.equal(second.data.attrs.href, `${jobUrl}/jobs/43`);
  assert.equal(after.text, '\n后');
});

test('非可信协议、来源、端口、重复属性及嵌套标签保留原文，不影响后续有效链接', () => {
  const invalid = [
    'javascript:ignored',
    'data:text/plain,ignored',
    'javascript&#58;ignored',
    'java\tscript:ignored',
    '//other.example.test/jobs/1',
    'https://job.example.test.invalid/path',
    'https://job.example.test:8000/',
    'http://job.example.test/',
    'https://name@job.example.test/',
    'https://[invalid',
    '/\\outside',
  ]
    .map(href => `<a href="${href}">拒绝</a>`)
    .concat([
      '<a href="/jobs/1" href="/jobs/2">重复</a>',
      '<a href="/jobs/1" onclick="ignored">事件</a>',
      '<a href="/jobs/1"><b>嵌套</b></a>',
      '<a href="/jobs/1">未闭合',
    ])
    .join('\n');
  const tree = render(`${invalid}<a href="/jobs/2">详情</a>`);
  assert.equal(tree.children.length, 2);
  assert.equal(tree.children[0].text, invalid);
  assert.equal(tree.children[1].data.attrs.href, `${jobUrl}/jobs/2`);
});

test('JOB 子路径保留部署前缀，配置缺失或无效时只显示原文', () => {
  const text = '<a href="/jobs/7">详情</a>';
  for (const base of [undefined, '', 'invalid', 'file:///jobs/']) {
    assert.deepEqual(utils.splitLog(text, base), [text]);
  }
  for (const base of [`${jobUrl}/app`, `${jobUrl}/app/`]) {
    assert.deepEqual(utils.splitLog(text, base), [{ href: `${jobUrl}/app/jobs/7`, label: '详情' }]);
    const outside = '<a href="/../other">其他</a>';
    assert.deepEqual(utils.splitLog(outside, base), [outside]);
  }
  assert.deepEqual(utils.splitLog(null, jobUrl), ['']);
});

test('采集部署和主机详情的日志侧栏通过 SafeLog 展示接口原文', () => {
  const detail = '  <b>日志</b>\n第二行';
  for (const file of ['config-deploy/config-deploy.vue', 'collector-host-detail/collector-host-status.vue']) {
    const path = `pages/collector-config/${file}`;
    const { components } = load(path).default;
    const page = new Vue({
      ...compilePage(path),
      components,
      data: { isRunning: false, content: [], side: { show: true, detail } },
    });
    page.$route = { name: 'collect-config-add' };
    const pre = findNode(page._render(), node => node.tag === 'pre');
    assert.equal(pre.data.domProps, undefined);
    assert.equal(pre.children[0].componentOptions.Ctor, SafeLog);
    assert.equal(pre.children[0].componentOptions.propsData.text, detail);
  }
});

test('采集状态详情加载日志后将原文交给 SafeLog，不向 pre 写入 HTML', async () => {
  const base = 'pages/collector-config/';
  const detail = '  <b>执行失败</b>\n第二行';
  const Page = load(`${base}collector-detail/collector-status-details.tsx`, {
    'monitor-api/modules/collecting': { getCollectLogDetail: async () => ({ log_detail: detail }) },
    '../collector-host-detail/utils': load(`${base}collector-host-detail/utils.ts`),
    './detail-request': load(`${base}collector-detail/detail-request.ts`),
    'monitor-common/utils/utils.js': {},
    '../../../components/empty-status/empty-status': { default: 'empty-status' },
    '../../../components/expand-wrapper/expand-wrapper': {},
    './components/alert-histogram': {},
    './components/detail-load-error': {},
    './components/detail-skeleton': {},
    './collector-status-details.scss': {},
  }).default;
  const page = new Page({
    parent: new Vue({ provide: { authority: {}, authorityMap: {}, handleShowAuthorityDetail() {} } }),
    propsData: { data: { config_info: { id: 1 }, contents: [] } },
    methods: { $t: s => s },
  });
  await page.handleGetMoreDetail({ instance_id: 'node-1', instance_name: '节点', task_id: 2 });
  const pre = findNode(page._render(), node => node.tag === 'pre');
  assert.equal(pre.data.domProps, undefined);
  assert.equal(pre.children[0].componentOptions.Ctor, SafeLog);
  assert.equal(pre.children[0].componentOptions.propsData.text, detail);
});

test('插件调试终端的非动画分支将原始日志传给 SafeLog，保留状态样式', () => {
  const file = 'pages/plugin-manager/plugin-instance/terminal-instance/terminal-instance.vue';
  const terminal = load(file).default;
  assert.ok(terminal.components.SafeLog, 'PC 和 FTA 共用的终端应从自身目录解析 SafeLog');
  const Terminal = Vue.extend({ ...terminal, ...compilePage(file) });
  const text = '日志\n<svg>原文</svg>';
  const page = new Terminal({ propsData: { animation: false, consoles: [{ text, status: 2 }] } });
  const row = findNode(page._render(), node => node.data?.class === 'status-2');
  assert.equal(row.data.domProps, undefined);
  assert.equal(row.children[0].componentOptions.Ctor, SafeLog);
  assert.equal(row.children[0].componentOptions.propsData.text, text);
});

test('拨测失败日志按行显示，消息回退与日志都通过 textContent 输出', () => {
  const form = load(`${formPath}task-form.vue`, {
    '../../../../mixins/authorityMixin': { default: () => ({}) },
  }).default;
  const done = load(`${formPath}task-form-done.vue`).default;
  const options = compilePage(`${formPath}task-form-done.vue`);
  const Page = Vue.extend({ ...done, ...options, methods: { ...done.methods, $t: s => s } });
  const message = '<b>错误</b>';
  for (const [res, expected] of [
    [{ error_log: [message, '', '第三行'] }, `${message}\n\n第三行`],
    [
      { error_log: ['  开始', { err: message }, { message: '连接超时', code: 'TIMEOUT', config: { url: 'hidden' } }] },
      `  开始\n${message}\n[TIMEOUT] 连接超时`,
    ],
    [
      { error_log: [JSON.stringify({ message, code: 0, headers: {} }), JSON.stringify('第一行\n  第二行')] },
      `[0] ${message}\n第一行\n  第二行`,
    ],
    [{ error_log: ['{未闭合', { message: ' ', err: '请求失败' }] }, '{未闭合\n请求失败'],
    [
      {
        error_log: [
          { message, err: message },
          { message: '部署失败', err: '节点离线' },
        ],
      },
      `${message}\n部署失败 节点离线`,
    ],
    [{ error_log: [null, {}, { message: {}, config: {} }, '  '], message }, message],
    [{ error_log: [], message }, message],
  ]) {
    const errorMsg = form.methods.handleErrorMessage(res);
    const page = new Page({ propsData: { status: 'error', errorMsg } });
    const content = findNode(page._render(), node => node.data?.staticClass === 'done-top-content');
    assert.deepEqual(content.data.domProps, { textContent: expected });
  }
});
