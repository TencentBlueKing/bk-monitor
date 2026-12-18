const dayjs = require('dayjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

dayjs.extend(require('dayjs/plugin/utc'));
dayjs.extend(require('dayjs/plugin/timezone'));

const h = (type, props, ...children) => ({ type, props, children });

function load(file, mocks, window) {
  const filename = path.resolve(__dirname, '../src', file);
  const { outputText } = ts.transpileModule(fs.readFileSync(filename, 'utf8'), {
    fileName: filename,
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.React,
      jsxFactory: 'h',
      experimentalDecorators: true,
      useDefineForClassFields: false,
    },
  });
  const exports = {};
  new Function('exports', 'require', 'window', 'h', outputText)(
    exports,
    id => {
      if (/\.(scss|css)$/.test(id)) return {};
      assert.ok(id in mocks, id);
      return mocks[id];
    },
    window,
    h
  );
  return exports;
}

const contents = 'apm/pages/service/contents';
const constants = load(`${contents}/profiling/constants.ts`, {});
const serviceContents = load(`${contents}/index.ts`, {
  './llm_session/constants': load(`${contents}/llm_session/constants.ts`, {}, { innerHeight: 900 }),
  './llm_session/llm-session': { default: 'LlmSession' },
  './profiling/constants': constants,
  './profiling/profiling': { default: 'ApmProfilingExplore' },
});
const decorator = () => () => {};
function host() {
  const calls = [];
  const window = { i18n: 'host', __BK_WEWEB_DATA__: {} };
  const instance = {
    update: props => calls.push(['update', props]),
    unmount: () => calls.push(['unmount']),
  };
  const bridge = {
    mountProfilingExplore(el, options) {
      calls.push(['mount', options]);
      return instance;
    },
  };
  const Container = load(
    `${contents}/profiling/profiling.tsx`,
    {
      'vue-property-decorator': { Component: v => v, InjectReactive: decorator, Inject: decorator, Watch: decorator },
      'vue-tsx-support': { Component: class {} },
      dayjs: { default: dayjs },
      lodash: require('lodash'),
      './constants': constants,
      get '@blueking/apm-vue3-for-vue2/profiling'() {
        window.i18n = 'library';
        if (window.fail) throw new Error('chunk unavailable');
        return bridge;
      },
    },
    window
  ).default;
  const query = {
    dashboardId: 'service-default-profiling',
    'filter-app_name': 'demo',
    'filter-service_name': 'api',
    profilingQuery: JSON.stringify({ dataType: 'CPU' }),
  };
  const vm = Object.assign(new Container(), {
    $route: { name: 'service', query },
    dashboardId: query.dashboardId,
    $store: { getters: { bizId: '3' } },
    $refs: { root: {} },
    timeRange: ['now-1h', 'now'],
    timezone: 'Asia/Shanghai',
    refreshInterval: 60000,
    refreshImmediate: '',
    isReadonly: true,
    viewOptions: { filters: { app_name: 'demo', service_name: 'api' } },
    handleTimeRangeChange: range => calls.push(['range', range]),
    changeRouteQuery(next) {
      this.customRouteQuery = next;
      calls.push(['query', next]);
    },
  });
  return { vm, query, calls, window };
}

test('挂载取最新时间、只读与服务，路由快照单次序列化且不会回写重复条件', async () => {
  const { vm, query, calls, window } = host();
  const mounting = vm.mountExplore();
  vm.timeRange = ['now-2h', 'now'];
  await mounting;
  assert.equal(window.i18n, 'host');
  const { props, onEvent } = calls[0][1];
  assert.deepEqual(props, {
    bizId: 3,
    appName: 'demo',
    serviceName: 'api',
    readonly: true,
    lockTimeRange: false,
    timeRange: ['now-2h', 'now'],
    timezone: 'Asia/Shanghai',
    refreshInterval: 60000,
    refreshImmediate: '',
    exploreQuery: { dataType: 'CPU' },
  });
  vm.syncContext(vm.context, props);
  onEvent('queryChange', props.exploreQuery);
  const snapshot = { dataType: 'MEM', where: [{ value: ['http%2F测试'] }] };
  onEvent('queryChange', snapshot);
  onEvent('queryChange', snapshot);
  assert.deepEqual(calls.slice(1), [['query', { profilingQuery: JSON.stringify(snapshot) }]]);
  Object.assign(query, vm.customRouteQuery);
  vm.syncContext(vm.context, props);
  assert.deepEqual(calls.at(-1)[1].exploreQuery, snapshot);
  query.profilingQuery = '{';
  assert.equal(vm.context.exploreQuery, undefined);
});

test('时间缩放按宿主时区回传，锁定时间、切换应用和离开页签后不回写', async () => {
  const { vm, query, calls, window } = host();
  await vm.mountExplore();
  const { onEvent } = calls[0][1];
  const range = [1704067200000, 1704070800000];
  onEvent('timeRangeChange', range);
  assert.deepEqual(calls.at(-1), ['range', ['2024-01-01 08:00:00+0800', '2024-01-01 09:00:00+0800']]);
  window.__BK_WEWEB_DATA__.lockTimeRange = true;
  onEvent('timeRangeChange', range);
  const previous = vm.context;
  query['filter-app_name'] = 'other';
  delete query.profilingQuery;
  vm.syncContext(vm.context, previous);
  onEvent('queryChange', { dataType: 'stale' });
  query['filter-app_name'] = 'demo';
  vm.dashboardId = 'service-default-trace';
  onEvent('queryChange', { dataType: 'stale' });
  vm.beforeDestroy();
  onEvent('queryChange', { dataType: 'stale' });
  assert.deepEqual(
    calls.map(([name]) => name),
    ['mount', 'range', 'unmount']
  );
});

test('旧页签地址尚未更新时可挂载，快速撤销检索以最近一次提交为准', async () => {
  const { vm, query, calls } = host();
  query.dashboardId = 'service-default-trace';
  await vm.mountExplore();
  const { onEvent, props } = calls[0][1];
  const next = { dataType: 'MEM' };
  onEvent('queryChange', next);
  assert.equal(calls.length, 1);
  query.dashboardId = vm.dashboardId;
  onEvent('queryChange', next);
  onEvent('queryChange', props.exploreQuery);
  assert.deepEqual(calls.slice(1), [
    ['query', { profilingQuery: JSON.stringify(next) }],
    ['query', { profilingQuery: query.profilingQuery }],
  ]);
});

test('加载失败恢复宿主语言，重试期间组件销毁不再挂载', async () => {
  const { vm, calls, window } = host();
  window.fail = true;
  await vm.mountExplore();
  assert.equal(window.i18n, 'host');
  assert.equal(vm.failed, true);
  window.fail = false;
  const pending = vm.mountExplore();
  vm.beforeDestroy();
  await pending;
  assert.equal(window.i18n, 'host');
  assert.deepEqual(calls, []);
});

test('Vue3 入口按实例隔离业务，更新、锁定与重复卸载行为正确', () => {
  const vue = require('../src/trace/node_modules/vue');
  const store = {};
  const events = [];
  let props;
  let unmounts = 0;
  const { mountProfilingExplore } = load('trace/pages/profiling-explore/profiling-explore-apm-entry.ts', {
    vue: {
      ...vue,
      createApp: root => ({
        config: { globalProperties: {} },
        use() {
          return this;
        },
        mount() {
          props = root.setup()().props;
        },
        unmount() {
          unmounts++;
        },
      }),
    },
    'bkui-vue': { provideGlobalConfig() {} },
    'bkui-vue/lib/locale': {},
    '../../i18n/i18n': {},
    '../../directive': {},
    'monitor-api/api': {},
    'monitor-pc/common/user-display-name': { userDisplayNameConfigure() {} },
    '../../common/class-prefix': { applyRuntimeClassPrefix() {} },
    pinia: { createPinia: () => store },
    '../../store/modules/app': { useAppStore: pinia => pinia },
    'vue-router': { createRouter() {}, createMemoryHistory() {} },
    '../provider': { useAppReadonlyProvider() {} },
    './profiling-explore-apm': { default: {} },
  });
  const instance = mountProfilingExplore({}, { props: host().vm.context, onEvent: (...args) => events.push(args) });
  assert.equal(store.bizId, 3);
  props.onTimeRangeChange([1, 2]);
  instance.update({ bizId: 4, lockTimeRange: true, refreshImmediate: 'now' });
  assert.equal(store.bizId, 4);
  assert.equal(props.context.refreshImmediate, 'now');
  props.onTimeRangeChange([2, 3]);
  props.onQueryChange({ mode: 'time' });
  instance.unmount();
  instance.unmount();
  props.onQueryChange({ mode: 'condition' });
  instance.update({ bizId: 5 });
  assert.equal(store.bizId, 4);
  assert.equal(unmounts, 1);
  assert.deepEqual(events, [
    ['timeRangeChange', [1, 2]],
    ['queryChange', { mode: 'time' }],
  ]);
});

function loadServicePage(name) {
  return load(`apm/pages/service/${name}.tsx`, {
    'vue-property-decorator': {
      Component: Object.assign(v => v, { registerHooks() {} }),
      Prop: decorator,
      Ref: decorator,
      InjectReactive: decorator,
      Provide: decorator,
    },
    'vue-tsx-support': { Component: class {} },
    'monitor-api/modules/apm_meta': { simpleServiceList: async () => [{ service_name: 'api' }] },
    'monitor-common/utils/global-feature-map': { globalUrlFeatureMap: {} },
    'monitor-common/utils/iframe-bridge': {},
    'monitor-common/utils/utils': {},
    'monitor-pc/components/time-range/utils': {},
    'monitor-pc/i18n/dayjs': {},
    'monitor-pc/pages/monitor-k8s/components/common-page-new': { default: 'CommonPage' },
    'vue-router': {},
    'monitor-pc/pages/monitor-k8s/components/common-nav-bar': {},
    '../../components/apm-common-nav-bar/apm-common-nav-bar': {},
    '../../components/list-menu/list-menu': {},
    '../../store/modules/application': {},
    './contents': serviceContents,
    './contents/profiling/constants': constants,
  }).default;
}

test('切换应用保留同名服务与时间，移除原应用的 Profiling 专属快照', async () => {
  const Service = loadServicePage('service');
  const { query } = host();
  const service = {
    appName: 'demo',
    serviceName: 'api',
    appSwitchRequestId: 0,
    serviceListRequestId: 0,
    routeList: [{}, {}, { selectOption: {} }],
    $route: { query: { ...query, from: 'now-1h', to: 'now' } },
    $router: {
      async replace(route) {
        service.$route = route;
      },
    },
    updateServiceList() {},
    refreshServicePage() {},
  };
  await Service.prototype.applyAppName.call(service, 'other');
  assert.equal(service.$route.query['filter-app_name'], 'other');
  assert.equal(service.$route.query['filter-service_name'], 'api');
  assert.equal(service.$route.query.dashboardId, query.dashboardId);
  assert.equal(service.$route.query.from, 'now-1h');
  assert.equal(service.$route.query.profilingQuery, undefined);
});

function loadCommonPage() {
  const filename = path.resolve(__dirname, '../src/monitor-pc/pages/monitor-k8s/components/common-page-new.tsx');
  const source = ts.createSourceFile(filename, fs.readFileSync(filename, 'utf8'), ts.ScriptTarget.Latest, true);
  const component = source.statements.find(n => ts.isClassDeclaration(n) && n.name.text === 'CommonPageNew');
  const methods = component.members.filter(n =>
    ['isApmServiceOverview', 'isCustomContentPanel', 'handleMenuTabChange', 'handleRouteQueryChange'].includes(
      n.name?.text
    )
  );
  // 直接执行 CommonPage 的分支，覆盖插槽实参和普通面板回退，避免在测试里重写分发逻辑。
  function findPanel(node) {
    if (ts.isConditionalExpression(node) && node.condition.getText(source) === 'this.isCustomContentPanel') return node;
    return ts.forEachChild(node, findPanel);
  }
  const panel = findPanel(component).getText(source);
  const code = ts.transpileModule(
    `class Page {
    ${methods.map(n => n.getText(source)).join('\n')}
    renderPanel() { return ${panel}; }
  } return Page;`,
    {
      fileName: filename,
      compilerOptions: {
        target: ts.ScriptTarget.ES2022,
        experimentalDecorators: true,
        jsx: ts.JsxEmit.React,
        jsxFactory: 'h',
      },
    }
  ).outputText;
  return new Function(
    'Watch',
    'PROFILING_QUERY_KEY',
    'customRouterQueryKeys',
    'APM_LOG_ROUTER_QUERY_KEYS',
    'APM_TRACE_ROUTER_QUERY_KEYS',
    'h',
    'DashboardPanel',
    code
  )(decorator, constants.PROFILING_QUERY_KEY, [constants.PROFILING_QUERY_KEY], [], [], h, 'DashboardPanel');
}

const Page = loadCommonPage();
for (const name of ['service', 'service-detail']) {
  test(`${name} 互斥挂载 Profiling 和 LLM 会话，普通面板继续由 DashboardPanel 渲染`, () => {
    const Service = loadServicePage(name);
    const view = Service.prototype.render.call({ $createElement: h });
    const { props } = view.children.find(child => child.type === 'CommonPage');
    const page = Object.assign(new Page(), props, { $scopedSlots: props.scopedSlots, sceneData: {} });
    for (const [type, expected] of [
      ['profiling', 'ApmProfilingExplore'],
      ['llm_session', 'LlmSession'],
    ]) {
      page.localPanels = [{ type }];
      assert.deepEqual(
        page.renderPanel().children.map(node => node.type),
        [expected]
      );
    }
    for (const types of [['trace'], ['graph'], ['profiling', 'graph']]) {
      page.localPanels = types.map(type => ({ type }));
      assert.equal(page.renderPanel().type, 'DashboardPanel');
    }
  });
}

test('切换页签和清空路由时均移除 Profiling 快照，保留其他条件', async () => {
  const page = Object.assign(new Page(), {
    sceneId: 'apm_service',
    customRouteQuery: { other: 'keep' },
    queryData: {},
    handleTableSearchConditon: () => [],
    handleTabChange() {
      assert.equal(this.customRouteQuery.profilingQuery, undefined);
    },
  });
  page.handleRouteQueryChange({ profilingQuery: '{"mode":"time"}' });
  assert.equal(page.customRouteQuery.profilingQuery, '{"mode":"time"}');
  await page.handleMenuTabChange({ id: 'service-default-trace', type: 'overview' });
  assert.deepEqual(page.customRouteQuery, { other: 'keep' });
  page.handleRouteQueryChange({ profilingQuery: '{"mode":"condition"}' });
  page.handleRouteQueryChange({});
  assert.deepEqual(page.customRouteQuery, { other: 'keep' });
});

test('Profiling 宿主按图表水印开关传递错位布局和用户名，缺少 user_name 时回退到 username', () => {
  const { vm, window } = host();
  const watermark = () => vm.render().children.find(node => node?.props?.['v-watermark'])?.props['v-watermark'];
  Object.assign(window, { graph_watermark: false, user_name: 'primary', username: 'fallback' });
  assert.equal(watermark(), undefined);
  window.graph_watermark = true;
  assert.deepEqual(watermark(), {
    text: 'primary',
    font: '12px Arial',
    textColor: 'rgba(0, 0, 0, 0.045)',
    width: 240,
    height: 160,
    rotate: -30,
    staggered: true,
  });
  window.user_name = '';
  assert.equal(watermark().text, 'fallback');
});
