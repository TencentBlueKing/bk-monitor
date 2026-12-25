const babel = require('@babel/core');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { createRequire } = require('node:module');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const trace = path.resolve(__dirname, '../src/trace');
const traceRequire = createRequire(path.join(trace, 'package.json'));
const vue = traceRequire('vue');
const { renderToString } = traceRequire('vue/server-renderer');
const dayjs = traceRequire('dayjs');
dayjs.extend(traceRequire('dayjs/plugin/utc'));
dayjs.extend(traceRequire('dayjs/plugin/timezone'));
const app = { app_name: 'shop.example.com', app_alias: 'Shop', bk_biz_id: 2 };
const t = (key, args) => key.replace(/\{(\d+)\}/g, (_, index) => args[index]);
const flush = () => new Promise(resolve => setImmediate(resolve));

// 运行实际页头、编辑气泡和请求封装，仅替代宿主组件、网络和剪贴板。
async function renderAppInfo(context, { data = app, field, api = {}, open = false } = {}) {
  const scope = vue.effectScope();
  context.after(() => scope.stop());
  const changes = [];
  const messages = [];
  const copies = [];
  const operations = [];
  let state;
  let selector;
  const load = setup(context, {
    'monitor-api/modules/rum_meta': api,
    'monitor-common/utils': { copyText: value => Boolean(copies.push(value)) },
    'bkui-vue/lib/icon': { EditLine: 'i', Eye: 'i', Unvisible: 'i', Ellipsis: 'i', Help: 'i', AngleDown: 'i' },
    'bkui-vue': {
      Button: 'button',
      Input: 'input',
      Message: message => messages.push(message),
      Popover: ({ isShow }, { slots }) => vue.h('div', [slots.default(), isShow && slots.content()]),
    },
    '@/components/collapse-tags/user-display-name-tags': ({ data }) => vue.h('span', data.join(', ')),
    '@/components/user-selector/user-selector': props => {
      selector = props;
      return vue.h('div', props.placeholder);
    },
  });
  const component = load(`rum-app-config/components/${field ? 'app-info-field' : 'app-basic-info'}.tsx`).default;
  const props = field
    ? { field, app: data, editable: true, onChange: patch => changes.push(patch) }
    : {
        data,
        onApplicationInfoChange: patch => changes.push(patch),
        onApplicationOperation: op => operations.push(op),
      };
  const root = vue.createSSRApp(
    {
      ...component,
      setup(props, ctx) {
        state = scope.run(() => component.setup(props, ctx));
        if (open) state.toggle();
        return state;
      },
    },
    props
  );
  root.directive('overflow-tips', {});
  const html = await renderToString(root);
  return { html, state, selector, changes, messages, copies, operations, dispose: () => scope.stop() };
}

// 用 Trace 实际依赖的 Vue 3 运行组合函数。网络、宿主和表单由各用例提供，不连接业务环境。
function setup(testContext, services = {}, rum) {
  const scope = vue.effectScope();
  testContext.after(() => scope.stop());
  const modules = {
    vue,
    'vue-i18n': { useI18n: () => ({ t }) },
    dayjs,
    'monitor-api/modules/rum_meta': { getAccessInfo: async () => ({ endpoints: [] }) },
    'monitor-api/modules/rum_query': {},
    ...services,
  };
  const owner = { i18n: { t }, rum };
  function load(file) {
    if (Object.hasOwn(modules, file)) return modules[file];
    // 插槽的编译方式决定了对象会成为具名插槽还是默认正文，TSX 必须使用 Vue JSX 插件。
    const code = file.endsWith('.tsx')
      ? babel.transformFileSync(file, {
          configFile: false,
          babelrc: false,
          plugins: [
            ['@babel/plugin-transform-typescript', { isTSX: true }],
            '@vue/babel-plugin-jsx',
            '@babel/plugin-transform-modules-commonjs',
          ],
        }).code
      : ts.transpileModule(fs.readFileSync(file, 'utf8'), {
          compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
        }).outputText;
    const module = { exports: {} };
    function dependency(name) {
      if (name.endsWith('.svg')) return name;
      if (name.endsWith('.scss')) return {};
      if (name.startsWith('.')) {
        const base = path.resolve(path.dirname(file), name);
        return load(fs.existsSync(`${base}.ts`) ? `${base}.ts` : `${base}.tsx`);
      }
      if (Object.hasOwn(modules, name)) return modules[name];
      throw new Error(`Unexpected import ${name}`);
    }
    new Function('require', 'module', 'exports', 'window', code)(dependency, module, module.exports, owner);
    modules[file] = module.exports;
    return module.exports;
  }
  return file => {
    const exports = load(path.join(trace, 'pages/rum', file.endsWith('.tsx') ? file : `${file}.ts`));
    // onScopeDispose 的取消逻辑需要与页面相同的 effect scope。
    return Object.fromEntries(
      Object.entries(exports).map(([key, value]) => [
        key,
        key.startsWith('use') ? (...args) => scope.run(() => value(...args)) : value,
      ])
    );
  };
}

test('应用配置页头按接口回显负责人，不从创建人推断，不向只读用户展示管理操作', async context => {
  const data = { ...app, create_user: 'creator', description: 'Checkout', is_enabled: true };
  const { html } = await renderAppInfo(context, { data });
  assert.match(html, /应用别名.*应用描述.*负责人.*--/);
  assert.doesNotMatch(html, /creator/);
  assert.match(html, /编辑负责人/);
  assert.match(html, /查看.*复制.*SDK 接入指引.*更多/);
  const readOnly = await renderAppInfo(context, {
    data: { ...data, owners: ['member-a', 'member-b'], permission: { manage_rum_application_v2: false } },
  });
  assert.match(readOnly.html, /member-a, member-b/);
  assert.match(readOnly.html, /SDK 接入指引/);
  assert.doesNotMatch(readOnly.html, /field-trigger|查看|复制|更多/);
});

test('负责人多选时使用独立草稿，取消不写入，确认只提交 owners 并采用服务端结果', async context => {
  const calls = [];
  const data = { ...app, owners: ['member-a'] };
  const api = {
    setupApplication: async params => {
      calls.push(params);
      return { ...data, app_alias: 'unrelated', owners: [...new Set(params.owners)] };
    },
  };
  const { state, selector, changes, html } = await renderAppInfo(context, { data, field: 'owners', open: true, api });
  assert.match(html, /请选择负责人.*确定.*取消/);
  assert.equal(selector.multiple, true);
  assert.deepEqual(selector.modelValue, data.owners);
  assert.notEqual(selector.modelValue, data.owners);
  selector['onUpdate:modelValue'](['member-b']);
  state.cancel();
  assert.deepEqual(calls, []);
  assert.deepEqual(data.owners, ['member-a']);
  state.toggle();
  assert.deepEqual(state.owners.value, data.owners);
  selector['onUpdate:modelValue'](['member-a', 'member-b', 'member-b']);
  await Promise.all([state.save(), state.save()]);
  assert.deepEqual(calls, [{ bk_biz_id: 2, app_name: app.app_name, owners: ['member-a', 'member-b', 'member-b'] }]);
  assert.deepEqual(changes, [{ owners: ['member-a', 'member-b'] }]);
  assert.equal(state.editing.value, false);
});

test('空名单不预填，点击人员下拉保留气泡，点击空白丢弃草稿', async context => {
  const calls = [];
  const api = { setupApplication: async params => calls.push(params) };
  const { state, selector, changes } = await renderAppInfo(context, { field: 'owners', open: true, api });
  assert.deepEqual(selector.modelValue, []);
  assert.equal(selector.renderTag(vue.h, { name: 'Member' }).children, 'Member');
  selector['onUpdate:modelValue'](['member-a']);
  const panel = { classList: { contains: name => name === 'bk-user-selector-popover' } };
  state.handleOutside({ event: { composedPath: () => [{}, panel] } });
  assert.equal(state.editing.value, true);
  assert.deepEqual(state.owners.value, ['member-a']);
  state.handleOutside({ event: { composedPath: () => [{}] } });
  assert.equal(state.editing.value, false);
  state.toggle();
  assert.deepEqual(state.owners.value, []);
  await state.save();
  assert.equal(state.editing.value, false);
  assert.deepEqual(calls, []);
  assert.deepEqual(changes, []);
});

test('退出配置页后，旧请求不再回写负责人或复制 Token', async context => {
  const save = Promise.withResolvers();
  const token = Promise.withResolvers();
  const api = { setupApplication: () => save.promise, queryRumTokenInfo: () => token.promise };
  const edit = await renderAppInfo(context, { field: 'owners', open: true, api });
  const header = await renderAppInfo(context, { api });
  edit.selector['onUpdate:modelValue'](['member-a']);
  const pending = Promise.all([edit.state.save(), header.state.handleToken('copy')]);
  edit.dispose();
  header.dispose();
  save.resolve({ owners: ['member-a'] });
  token.resolve('offline-sample');
  await pending;
  assert.deepEqual(edit.changes, []);
  assert.deepEqual(edit.messages, []);
  assert.deepEqual(header.copies, []);
});

test('更多操作保留二次确认，确认气泡内点击不关闭菜单，成功后只通知一次', async context => {
  const calls = [];
  const api = { stopDataSource: async params => calls.push(params) };
  const { state, operations } = await renderAppInfo(context, { data: { ...app, is_enabled: true }, api });
  state.appOperationMenuShow.value = true;
  state.handleOperationApp('stop');
  const panel = { classList: { contains: name => name === 'rum-app-operation-popover' } };
  state.handleMenuOutside({ event: { composedPath: () => [panel] } });
  assert.equal(state.appConfirmPopoverShow.value, true);
  assert.deepEqual(calls, []);
  await Promise.all([state.handleApplicationOperation(), state.handleApplicationOperation()]);
  assert.deepEqual(calls, [{ bk_biz_id: 2, app_name: app.app_name }]);
  assert.deepEqual(operations, ['stop']);
  assert.equal(state.appOperationMenuShow.value, false);
  assert.equal(state.appConfirmPopoverShow.value, false);
});

test('保存失败保留负责人草稿，允许清空后重试，不把缺失的回显当作成功', async context => {
  const calls = [];
  const api = {
    setupApplication: async params => {
      calls.push(params);
      if (calls.length === 1) throw new Error('offline');
      return calls.length === 2 ? app : params;
    },
  };
  const data = { ...app, owners: ['member-a'] };
  const { selector, state, changes, messages } = await renderAppInfo(context, {
    data,
    field: 'owners',
    open: true,
    api,
  });
  selector['onUpdate:modelValue']([]);
  await state.save();
  assert.equal(state.editing.value, true);
  assert.equal(state.saving.value, false);
  assert.deepEqual(state.owners.value, []);
  await state.save();
  assert.deepEqual(changes, []);
  assert.equal(messages.at(-1).theme, 'error');
  await state.save();
  assert.deepEqual(calls.at(-1), { bk_biz_id: 2, app_name: app.app_name, owners: [] });
  assert.deepEqual(changes, [{ owners: [] }]);
});

test('应用别名必填，描述可清空，两个编辑入口均不提交负责人', async context => {
  const calls = [];
  const api = {
    setupApplication: async params => {
      calls.push(params);
      return params;
    },
  };
  const data = { ...app, owners: ['member-a'], description: 'Checkout' };
  const alias = await renderAppInfo(context, { data, field: 'app_alias', open: true, api });
  alias.state.text.value = '   ';
  await alias.state.save();
  assert.equal(calls.length, 0);
  alias.state.text.value = ' Store ';
  await alias.state.save();
  const desc = await renderAppInfo(context, { data, field: 'description', open: true, api });
  desc.state.text.value = '';
  await desc.state.save();
  assert.deepEqual(calls, [
    { bk_biz_id: 2, app_name: app.app_name, app_alias: 'Store' },
    { bk_biz_id: 2, app_name: app.app_name, description: '' },
  ]);
});

test('隐藏时可直接复制 Token，复制不展示明文，隐藏后不保留明文', async context => {
  let queries = 0;
  const api = {
    queryRumTokenInfo: async () => {
      queries++;
      return 'offline-sample';
    },
  };
  const { copies, state, html } = await renderAppInfo(context, { api });
  assert.equal(queries, 0);
  assert.doesNotMatch(html, /offline-sample/);
  await state.handleToken('copy');
  assert.deepEqual(copies, ['offline-sample']);
  assert.equal(state.token.value, '');
  await state.handleToken('view');
  assert.equal(state.token.value, 'offline-sample');
  await state.handleToken('view');
  assert.equal(state.token.value, '');
  assert.equal(queries, 2);
});

test('验收展示应用和最近 15 分钟，不需要测试代码和编号，只有检测通过后显示完成按钮', async context => {
  const load = setup(context, {
    'monitor-common/utils': {},
    'bkui-vue': {
      Alert: ({ title }, { slots }) => vue.h('aside', [slots.icon?.(), title, slots.default?.()]),
      Button: 'button',
      Collapse: { CollapsePanel: (_, { slots }) => vue.h('div', [slots.header?.(), slots.content?.()]) },
    },
  });
  const AiAccess = load('components/sdk-report/ai-access.tsx').default;
  const session = load('hooks/use-integration-check').useIntegrationCheck({ app });
  for (const theme of [null, 'info', 'warning', 'danger', 'success']) {
    const status = theme && { theme, message: `result-${theme}` };
    const check = { ...session, status, checking: theme === 'info' };
    const html = await renderToString(vue.h(AiAccess, { check }));
    assert.doesNotMatch(html, /\[object Object\]|测试代码|测试事件|验证编号|integration_check|verifyRum|view\.id/);
    assert.ok(html.includes(app.app_name));
    assert.match(html, /最近 15 分钟/);
    assert.match(html, /RUM 检索/);
    if (status) assert.equal(html.split(status.message).length, 2);
    if (theme && theme !== 'danger') assert.ok(html.includes(`/rum/${theme}.svg`));
    if (theme === 'info') assert.match(html, /<button[^>]*disabled/);
    if (!theme) assert.match(html, /检测数据<\/button>/);
    if (theme && theme !== 'info') assert.match(html, /重新检测<\/button>/);
    assert.equal(html.includes('完成</button>'), theme === 'success');
  }
});

test('AI 提示词仅填入应用名、上报地址和原始上报 Token，并说明如何配置该 Token', async context => {
  const load = setup(context, {
    'monitor-api/modules/rum_meta': {
      getAccessInfo: async () => ({ endpoints: [{ endpoint: 'https://ingest.example.com', alias: '主入口' }] }),
    },
  });
  const check = load('hooks/use-integration-check').useIntegrationCheck({ app });
  await flush();
  assert.equal(
    check.buildPrompt('offline-sample'),
    [
      '请使用 `bk-rum-web` Skill，在当前前端项目中接入蓝鲸真实用户监控（RUM）。',
      '',
      '## 接入配置',
      '',
      '- 应用名（`application.name`）：`shop.example.com`',
      '- 上报地址（`transport.endpoint`）：`https://ingest.example.com`',
      '- 上报 Token（`transport.token`）：`offline-sample`',
      '',
      '## 接入要求',
      '',
      '1. 阅读 `.agents/skills/bk-rum-web/SKILL.md` 及相关参考文档，若未安装，请提醒我按指引安装并重新开启会话。',
      '2. 识别项目框架、路由和环境配置，优先复用已有的 RUM 配置，确保 SDK 仅在浏览器端初始化一次。',
      '3. 将上方的上报 Token 写入环境变量或运行时配置，禁止在源码中硬编码。',
      '4. 优先在测试环境接入，遵循项目现有规范，尽量减少代码改动。',
      '',
      '## 接入验证',
      '',
      '访问页面并切换路由，确认 `POST /v1/rum` 请求返回 `2xx`，再提醒我在蓝鲸单击「检测数据」。',
      '',
      '完成后，列出修改的文件、待确认的配置和验证步骤。',
    ].join('\n')
  );
});

function setupPrompt(context, queryRumTokenInfo, canManage = true) {
  const copies = [];
  const messages = [];
  const load = setup(context, {
    'monitor-api/modules/rum_meta': { getAccessInfo: async () => ({ endpoints: [] }), queryRumTokenInfo },
    'monitor-common/utils': { copyText: value => Boolean(copies.push(value)) },
    'bkui-vue': {
      Button: 'button',
      Collapse: { CollapsePanel: () => null },
      Message: message => messages.push(message),
    },
  });
  const check = load('hooks/use-integration-check').useIntegrationCheck({
    app: { ...app, permission: { manage_rum_application_v2: canManage } },
  });
  const props = vue.shallowReactive({ check, active: true });
  const scope = vue.effectScope();
  context.after(() => scope.stop());
  const component = load('components/sdk-report/ai-access.tsx').default;
  const state = scope.run(() => component.setup(props));
  const panel = () => state.codeBlock('prompt', '接入提示词', '复制提示词', state.prompt.value);
  const expand = value => panel().props['onUpdate:modelValue'](value);
  const copy = () => {
    const header = panel().children.header();
    header.children.find(child => child.props?.onClick).props.onClick({ stopPropagation() {} });
  };
  return { copies, messages, props, expand, copy, prompt: state.prompt };
}

test('提示词按需查询当前应用，预览和复制一致，折叠时直接复制不保留明文', async context => {
  const requests = [];
  const { expand, copy, prompt, copies } = setupPrompt(context, async params => {
    requests.push(params);
    return 'offline-sample';
  });
  assert.equal(requests.length, 0);
  expand(true);
  await flush();
  assert.match(prompt.value, /上报 Token（`transport\.token`）：`offline-sample`/);
  copy();
  assert.deepEqual(copies, [prompt.value]);
  assert.deepEqual(requests, [{ app_name: app.app_name, bk_biz_id: app.bk_biz_id }]);
  expand(false);
  assert.doesNotMatch(prompt.value, /offline-sample/);
  copy();
  await flush();
  assert.equal(copies[1], copies[0]);
  assert.equal(requests.length, 2);
  assert.doesNotMatch(prompt.value, /offline-sample/);
});

test('无管理权限时提示从配置读取 Token，取值失败或切到手动接入时不改剪贴板', async context => {
  let queries = 0;
  const readOnly = setupPrompt(
    context,
    async () => {
      queries++;
      return 'offline-sample';
    },
    false
  );
  readOnly.expand(true);
  readOnly.copy();
  assert.equal(queries, 0);
  assert.deepEqual(readOnly.copies, [readOnly.prompt.value]);
  assert.equal(readOnly.props.check.buildPrompt('offline-sample'), readOnly.prompt.value);
  assert.doesNotMatch(readOnly.prompt.value, /transport\.token|offline-sample|上方/);
  assert.match(
    readOnly.prompt.value,
    /^3\. 从环境变量或运行时配置中读取上报 Token，缺失时提醒我补充，禁止在源码中硬编码。$/m
  );

  const pending = Promise.withResolvers();
  const guide = setupPrompt(context, async () => (++queries === 1 ? '' : pending.promise));
  guide.copy();
  await flush();
  assert.equal(guide.messages[0].theme, 'error');
  assert.deepEqual(guide.copies, []);
  guide.copy();
  guide.props.active = false;
  await vue.nextTick();
  pending.resolve('offline-sample');
  await flush();
  assert.equal(queries, 2);
  assert.deepEqual(guide.copies, []);
  assert.doesNotMatch(guide.prompt.value, /offline-sample/);
});

test('AI 提示词只使用接入接口首项，缺失或无效时提示联系管理员', async context => {
  for (const [endpoint, expected] of [
    ['https://ingest.example.com', 'https://ingest.example.com'],
    [' https://ingest.example.org/gateway/v1/rum/ ', 'https://ingest.example.org/gateway'],
    [undefined, ''],
    ['', ''],
    [null, ''],
    [false, ''],
    ['invalid', ''],
    ['https://ingest.example.com/?key=1', ''],
  ]) {
    const load = setup(
      context,
      {
        'monitor-api/modules/rum_meta': {
          getAccessInfo: async () => ({ endpoints: [{ endpoint, alias: '主入口' }] }),
        },
        'monitor-common/utils': {},
        'bkui-vue': { Button: 'button', Collapse: { CollapsePanel: () => null } },
      },
      { endpoint: 'https://monitor.example.com/v1/rum' }
    );
    const check = load('hooks/use-integration-check').useIntegrationCheck({ app });
    const AiAccess = load('components/sdk-report/ai-access.tsx').default;
    await flush();
    const html = await renderToString(vue.h(AiAccess, { check }));
    const prompt = check.buildPrompt();
    assert.ok(prompt.includes(expected ? `\`${expected}\`` : '请向管理员获取 Collector 根地址。'));
    assert.match(html, /将提示词粘贴到项目中已加载 bk-rum-web 的代码助手会话。/);
    assert.doesNotMatch(html, /已写入提示词/);
    assert.equal(html.includes('请向管理员获取 Collector 根地址'), !expected);
    if (expected) assert.doesNotMatch(html, /将提示词粘贴[^<]*<br/);
    assert.doesNotMatch(prompt + html, /monitor\.example\.com/);
    if (!expected) assert.doesNotMatch(prompt, /https?:\/\//);
  }
});

// 在同一个侧栏实例上切换页签，保留真实的异步请求状态和文案计算。
function openGuide(context) {
  const requests = [];
  const scope = vue.effectScope();
  context.after(() => scope.stop());
  const load = setup(
    context,
    {
      'monitor-api/modules/rum_meta': {
        getAccessInfo: (params, config) =>
          new Promise((resolve, reject) => requests.push({ params, config, resolve, reject })),
      },
      'monitor-common/utils': {},
      'bkui-vue': {
        Button: 'button',
        Tag: 'span',
        Tab: () => null,
        Collapse: { CollapsePanel: (_, { slots }) => vue.h('div', [slots.header?.(), slots.content?.()]) },
      },
      '@/components/markdown-editor/viewer': ({ value }) => vue.h('article', value),
    },
    { endpoint: 'https://monitor.example.com/v1/rum' }
  );
  const component = load('components/sdk-report/access-guide.tsx').default;
  const props = { app: { ...app, bk_biz_id: 137 }, bizName: 'Test', initialMode: 'ai' };
  const state = scope.run(() => component.setup(props));
  const render = mode => {
    state.active.value = mode;
    const root = vue.createSSRApp({ ...component, setup: () => state }, props);
    root.directive('overflow-tips', {});
    return renderToString(root);
  };
  return { requests, state, render, dispose: () => scope.stop() };
}

test('接入侧栏只按业务取址一次，AI 和手动示例共用首个地址并保留网关前缀', async context => {
  const { requests, state, render } = openGuide(context);
  assert.equal(requests.length, 1);
  assert.deepEqual(requests[0].params, { bk_biz_id: 137 });
  assert.equal(requests[0].config.needMessage, false);
  for (const mode of ['ai', 'manual']) {
    const html = await render(mode);
    assert.match(html, /加载中/);
    assert.doesNotMatch(html, /复制提示词<\/button>|管理员获取|YOUR_COLLECTOR_ROOT/);
  }
  requests[0].resolve({
    endpoints: [
      { endpoint: 'https://collector.example.com/gateway/v1/rum/', alias: '主入口' },
      { endpoint: 'https://backup.example.com', alias: '备用入口' },
    ],
  });
  await flush();
  const ai = await render('ai');
  const manual = await render('manual');
  assert.match(ai, /复制提示词<\/button>/);
  assert.match(ai, /<pre>请使用[^<]*collector\.example\.com\/gateway/);
  assert.match(manual, /<article>[^<]*collector\.example\.com\/gateway/);
  assert.equal(requests.length, 1);
  const { check, manualGuide } = state;
  const guide = manualGuide.value;
  const prompt = check.buildPrompt();
  assert.ok(prompt.includes('`https://collector.example.com/gateway`'));
  assert.equal(guide.split("endpoint: 'https://collector.example.com/gateway'").length - 1, 3);
  for (const text of [guide, prompt]) {
    assert.ok(text.includes(app.app_name));
    assert.doesNotMatch(text, /monitor\.example\.com|backup\.example\.com|YOUR_COLLECTOR_ROOT/);
    assert.doesNotMatch(text, /integration_check|verifyRum|测试代码|测试事件|验证编号|移除验证代码/);
  }
  assert.match(guide, /最近 15 分钟/);
  assert.ok(!('checkId' in check) && !('testCode' in check));
  assert.ok(!prompt.includes('YOUR_RUM_WRITE_TOKEN'));
});

test('取址失败与未配置分开提示，重试返回空列表才提示联系管理员', async context => {
  const { requests, state, render } = openGuide(context);
  requests[0].reject(new Error('offline'));
  await flush();
  for (const mode of ['ai', 'manual']) {
    const html = await render(mode);
    assert.match(html, /加载失败.*重试/s);
    assert.doesNotMatch(html, /复制提示词<\/button>|管理员获取|YOUR_COLLECTOR_ROOT/);
  }
  const retry = state.check.access.run();
  requests[1].resolve({ endpoints: [] });
  await retry;
  assert.match(await render('ai'), /请向管理员获取 Collector 根地址/);
  const manual = await render('manual');
  assert.match(manual, /向当前环境的 RUM 管理员获取/);
  assert.match(manual, /YOUR_COLLECTOR_ROOT/);
  assert.doesNotMatch(manual, /monitor\.example\.com|加载失败/);
});

test('关闭侧栏取消取址，迟到响应不会写入提示词或手动示例', async context => {
  const { requests, state, dispose } = openGuide(context);
  dispose();
  assert.equal(requests[0].config.signal.aborted, true);
  requests[0].resolve({ endpoints: [{ endpoint: 'https://stale.example.com', alias: '旧业务' }] });
  await flush();
  assert.doesNotMatch(state.check.buildPrompt() + state.manualGuide.value, /stale\.example\.com/);
});

test('每次点击都以当前秒为截止时间，仅查询所属业务和应用最近 15 分钟的最新一条记录', async context => {
  const requests = [];
  const load = setup(context, {
    'monitor-api/modules/rum_query': {
      rumRecords: async (params, config) => {
        requests.push({ params, config });
        return { list: [] };
      },
    },
  });
  const now = context.mock.method(Date, 'now', () => 1730000000123);
  const check = load('hooks/use-integration-check').useIntegrationCheck({
    app: { ...app, bk_biz_id: 137 },
  });
  assert.equal(check.status.value, null);
  assert.equal(requests.length, 0);
  for (const end of [1730000123, 1730001923]) {
    now.mock.mockImplementation(() => end * 1000 + 999);
    const pending = check.detect();
    assert.equal(check.status.value.theme, 'info');
    await pending;
    assert.equal(check.status.value.theme, 'warning');
    assert.match(check.status.value.message, /最近 15 分钟/);
    const { params, config } = requests.at(-1);
    assert.deepEqual(params, {
      bk_biz_id: 137,
      app_name: app.app_name,
      mode: 'span',
      start_time: end - 900,
      end_time: end,
      filters: [],
      query_string: '',
      sort: ['-start_time'],
      offset: 0,
      limit: 1,
    });
    assert.equal(config.needMessage, false);
    assert.ok(config.signal instanceof AbortSignal);
  }
  assert.equal(requests.length, 2);
});

test('缺少或不安全的上报地址提示联系管理员，不把凭证带入指引', async context => {
  const load = setup(context);
  const { getCollectorRoot } = load('utils/integration-check');
  for (const value of [
    undefined,
    ' ',
    '/v1/rum',
    'ftp://example.com',
    'https://user@host',
    'https://host/?key=1',
    'https://host/#key',
  ]) {
    assert.equal(getCollectorRoot(value), '');
  }
  const check = load('hooks/use-integration-check').useIntegrationCheck({ app });
  await flush();
  const prompt = check.buildPrompt();
  assert.doesNotMatch(prompt, /^- (业务|上报协议|上报 Token)/m);
  assert.match(prompt, /缺失时提醒我补充/);
  assert.equal(check.buildPrompt('   '), prompt);
  assert.match(prompt, /^- 上报地址（`transport\.endpoint`）：请向管理员获取 Collector 根地址。$/m);
  assert.doesNotMatch(prompt, /https?:\/\/|undefined|null/);
  const guide = load('components/sdk-report/sdk-md').getOtGuide(app.app_name, check.access.data.value);
  assert.match(guide, /向当前环境的 RUM 管理员获取/);
  assert.doesNotMatch(guide, /collector\.example\.com/);
});

test('普通页面和资源记录均可通过检测，区分请求失败和无数据，忽略过期响应', async context => {
  const queries = [];
  const load = setup(context, {
    'monitor-api/modules/rum_query': {
      rumRecords: (_, { signal }) => new Promise((resolve, reject) => queries.push({ signal, resolve, reject })),
    },
  });
  const check = load('hooks/use-integration-check').useIntegrationCheck({ app });
  const row = { 'attributes.span_type': 'view', start_time: 1730000000000000 };
  const stale = check.detect();
  const current = check.detect();
  assert.equal(queries[0].signal.aborted, true);
  queries[1].resolve({ list: [] });
  await current;
  queries[0].resolve({ list: [row] });
  await stale;
  assert.equal(check.status.value.theme, 'warning');
  const failed = check.detect();
  queries[2].reject(new Error('offline'));
  await failed;
  assert.equal(check.status.value.theme, 'danger');
  assert.match(check.status.value.message, /权限/);
  dayjs.tz.setDefault('Asia/Shanghai');
  context.after(() => dayjs.tz.setDefault());
  const success = check.detect();
  queries[3].resolve({ list: [row] });
  await success;
  assert.equal(check.status.value.theme, 'success');
  assert.match(check.status.value.message, /11:33:20/);
  const noTime = check.detect();
  queries[4].resolve({ list: [{ 'attributes.span_type': 'resource' }] });
  await noTime;
  assert.equal(check.status.value.theme, 'success');
  assert.doesNotMatch(check.status.value.message, /Invalid Date|undefined|NaN/);
  const malformed = check.detect();
  queries[5].resolve({});
  await malformed;
  assert.equal(check.status.value.theme, 'danger');
});

test('同名校验复用在途请求，域名变更取消旧请求，连续提交仅创建一次且空别名回填域名', async context => {
  const checks = [];
  const requests = [];
  const created = [];
  const form = { validate: async () => true, clearValidate() {} };
  const load = setup(context, {
    vue: { ...vue, useTemplateRef: () => ({ value: form }) },
    'monitor-api/modules/rum_meta': {
      checkDuplicateAppName: (params, { signal }) => new Promise(resolve => checks.push({ params, signal, resolve })),
      createApplication: async params => {
        requests.push(params);
        return params;
      },
    },
  });
  const state = load('hooks/use-create-app').useCreateApp({ bizId: 2, onCreated: value => created.push(value) });
  const [, syntax, unique] = state.rules.app_name;
  assert.equal(syntax.validator('BAD input'), false);
  assert.equal(syntax.validator('a'.repeat(51)), false);
  assert.equal(syntax.validator(app.app_name), true);
  const previous = unique.validator('old.example.com');
  assert.equal(previous, unique.validator('old.example.com'));
  state.updateAppName(` ${app.app_name} `);
  assert.equal(checks[0].signal.aborted, true);
  checks[0].resolve({ exists: true });
  assert.equal(await previous, true);
  const duplicate = unique.validator(app.app_name);
  checks[1].resolve({ exists: true });
  assert.equal(await duplicate, '应用名称已存在');
  state.formData.app_alias = '  ';
  await Promise.all([state.submit(), state.submit()]);
  assert.deepEqual(requests, [{ ...app, app_alias: app.app_name, client_type: 'web', description: '' }]);
  assert.deepEqual(created, requests);
  assert.equal(state.submitting.value, false);
});

test('全量筛选与指标排序先于分页，表头和搜索框双向同步，刷新缩页后保持有效页码', async context => {
  const load = setup(context);
  const rows = vue.shallowRef(
    Array.from({ length: 21 }, (_, index) => ({
      appName: `site${index}.example.com`,
      appAlias: index === 19 ? 'Checkout' : 'Portal',
      appStatus: index % 2 ? '启用' : '停用',
      dataStatus: index > 17 ? 'no_data' : 'normal',
      lcpP75: { value: index === 0 ? null : index },
    }))
  );
  const table = load('hooks/use-rum-table').useRumTable(rows);
  const page = () => table.tablePageData.value;
  assert.deepEqual(page().pagination, { currentPage: 1, pageSize: 10, total: 21 });
  table.handleCurrentPageChange(3);
  assert.equal(page().rows.length, 1);
  table.handleSortChange('-lcpP75');
  await vue.nextTick();
  assert.equal(page().pagination.currentPage, 1);
  assert.equal(page().rows[0], rows.value[20]);
  table.handleCurrentPageChange(3);
  assert.equal(page().rows[0].lcpP75.value, null);
  table.handleTableFilterChange({ dataStatus: ['no_data'], appStatus: ['启用'] });
  await vue.nextTick();
  assert.deepEqual(page().rows, [rows.value[19]]);
  assert.equal(table.searchValues.value[0].values[0].name, '启用');
  table.handleSearchSelectUpdate([{ id: 'appStatus', values: [{ id: '停用', name: '停用' }] }]);
  assert.deepEqual(table.filterValue.value, { appStatus: ['停用'], dataStatus: ['no_data'] });
  assert.deepEqual(page().rows, [rows.value[20], rows.value[18]]);
  table.handleSearchSelectUpdate([{ id: 'check', name: 'check', type: 'text' }]);
  assert.deepEqual(page().rows, [rows.value[19]]);
  table.handleSearchSelectUpdate([{ id: 'site1.', name: 'site1.', type: 'text' }]);
  assert.equal(page().pagination.total, 0);
  assert.equal(table.emptyType.value, 'search-empty');
  table.handleEmptyOperation('clear-filter');
  table.handlePageSizeChange(20);
  await vue.nextTick();
  assert.equal(page().rows.length, 20);
  table.handleCurrentPageChange(2);
  rows.value = rows.value.slice(0, 15);
  await vue.nextTick();
  assert.equal(page().pagination.currentPage, 1);
  assert.equal(page().rows.length, 15);
});

test('刷新取消旧指标，异步列独立收敛，接口字符串 ID 与数值 ID 正确匹配', async context => {
  const queries = [];
  const load = setup(context, {
    vue: { ...vue, onMounted: callback => callback() },
    'monitor-common/utils': { random: () => 1 },
    '@/components/time-range/utils': { handleTransformToTimestamp: () => [100, 200] },
    '@/i18n/dayjs': { getDefaultTimezone: () => 'UTC' },
    'monitor-api/modules/rum_meta': {
      listApplication: async () => ({ data: [{ ...app, application_id: 3, is_enabled: true, data_status: 'normal' }] }),
      listApplicationAsync: (params, { signal }) =>
        new Promise((resolve, reject) => {
          queries.push({ params, signal, resolve, reject });
        }),
    },
  });
  const list = load('hooks/use-rum-list').useRumList();
  await flush();
  assert.equal(queries.length, 3);
  assert.deepEqual(queries[0].params, { column: 'lcp_p75', start_time: 100, end_time: 200, application_ids: [3] });
  await list.getRumList();
  assert.ok(queries.slice(0, 3).every(query => query.signal.aborted));
  queries[3].resolve([{ application_id: '3', lcp_p75: { value: 2, unit: 's' } }]);
  queries[4].reject(new Error('offline'));
  queries[5].resolve([{ application_id: 3, api_fail_rate: { value: 0, unit: '%' } }]);
  await flush();
  queries[0].resolve([{ application_id: 3, lcp_p75: { value: 10, unit: 'ms' } }]);
  await flush();
  const [row] = list.tableData.value;
  assert.deepEqual(row.lcpP75, { value: 2000, display: '2s', tier: 'good' });
  assert.equal(row.apiFailRate.display, '0%');
  assert.equal(row.jsErrorRate.display, '--');
  assert.equal(row.dataStatusText, '有数据');
  assert.equal(list.hasError.value, true);
  assert.ok(!Object.values(list.metricLoading.value).some(Boolean));
});
