const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const babel = require('@babel/core');
const vue = require('../src/trace/node_modules/vue');
const { parse } = require('../src/trace/node_modules/@vue/compiler-dom');
const { renderToString } = require('../src/trace/node_modules/vue/server-renderer');

// 用真实的 Vue JSX 转换和服务端渲染执行插槽，记录传给按钮和筛选器的事件，隔离浏览器及网络。
const compiled = new Map();
function load(name, imports = {}, window = {}) {
  if (!compiled.has(name)) {
    const filename = path.resolve(__dirname, '../src/trace/pages/profiling-explore/components', name + '.tsx');
    const { code } = babel.transformSync(fs.readFileSync(filename, 'utf8'), {
      filename, configFile: false, babelrc: false,
      plugins: [
        [require('@babel/plugin-transform-typescript'), { isTSX: true }],
        require('@vue/babel-plugin-jsx'),
        [require('@babel/plugin-transform-modules-commonjs'), { noInterop: true }],
      ],
    });
    compiled.set(name, new Function('require', 'exports', 'window', code));
  }
  const output = {};
  compiled.get(name)(id => {
    if (id === 'vue') return vue;
    if (id === 'vue-i18n') return { useI18n: () => ({ t: key => key }) };
    if (id.endsWith('.scss')) return {};
    if (Object.hasOwn(imports, id)) return imports[id];
    throw new Error(`未隔离的依赖 ${id}`);
  }, output, window);
  return output;
}

const skeleton = load('profiling-skeleton');
const empty = load('profiling-empty-state');
async function renderState(status, props = {}) {
  const buttons = [];
  const calls = [];
  const { default: State } = load('profiling-apm-state', {
    './profiling-skeleton': skeleton,
    './profiling-empty-state': empty,
    'bkui-vue': { Button: (button, { slots }) => {
      buttons.push(button);
      return vue.h('button', slots.default());
    } },
    '../services/profiling-apm': { MANAGE_APPLICATION: 'manage_apm_application_v2' },
    '@/components/authority-modal/authority-modal': { default: () => vue.h('aside') },
    '@/store/modules/authority': { useAuthorityStore: () => ({
      getIntanceAuthDetail: (...args) => calls.push(args),
      setShowAuthortyDialog() {},
    }) },
    'monitor-common/utils/docs': { skipToDocsLink: (...args) => calls.push(args) },
  }, { docUrlMap: { profiling_docs: 'guide' } });
  const html = await renderToString(vue.createSSRApp(State, {
    status, bizId: 3, info: { applicationId: 42, canManage: true },
    onEnable: () => calls.push('enable'), onRetry: () => calls.push('retry'), ...props,
  }));
  return { html, buttons, calls };
}

test('状态检测中渲染骨架，检测失败只提供重试', async () => {
  const pending = await renderState('pending');
  assert.match(pending.html, /aria-busy="true"/);
  for (const name of ['filter', 'trend', 'flame']) assert.ok(pending.html.includes('profiling-skeleton-' + name));
  assert.equal(pending.buttons.length, 0);
  const failed = await renderState('failed');
  assert.match(failed.html, /应用服务加载失败/);
  assert.equal(failed.buttons.length, 1);
  failed.buttons[0].onClick();
  assert.deepEqual(failed.calls, ['retry']);
});

test('未开启时允许管理员开启和失败重试，开启期间禁用操作', async () => {
  const failed = await renderState('disabled', { enableError: '开启失败，请重试' });
  assert.match(failed.html, /开启失败，请重试/);
  assert.match(failed.html, /立即开启/);
  failed.buttons[0].onClick();
  assert.deepEqual(failed.calls, ['enable']);
  const busy = await renderState('disabled', { enabling: true });
  assert.equal(busy.buttons[0].disabled, true);
  assert.equal(busy.buttons[0].loading, true);
});

test('无管理权限时申请当前应用权限，只读分享不显示开启和权限操作', async () => {
  const denied = await renderState('disabled', { info: { applicationId: 71, canManage: false } });
  assert.match(denied.html, /申请权限/);
  assert.equal(denied.buttons.length, 1);
  denied.buttons[0].onClick();
  assert.deepEqual(denied.calls, [['manage_apm_application_v2', [{ type: 'apm_application', id: 71 }], 3]]);
  for (const canManage of [true, false]) {
    const shared = await renderState('disabled', { readonly: true, info: { applicationId: 71, canManage } });
    assert.match(shared.html, /暂未开启 Profiling 功能/);
    assert.equal(shared.buttons.length, 0);
    assert.doesNotMatch(shared.html, /<aside/);
  }
});

test('已开启但未上报时显示接入指引和重新检测', async () => {
  const page = await renderState('unreported');
  assert.match(page.html, /查看接入指引/);
  assert.match(page.html, /重新检测/);
  page.buttons.forEach(button => button.onClick());
  assert.deepEqual(page.calls, [['profiling_docs', { profiling_docs: 'guide' }], 'retry']);
});

function createApplication(ui = {}) {
  const filters = [];
  const calls = [];
  const filter = load('profiling-filter', {
    './profiling-skeleton': skeleton,
    'monitor-common/utils/utils': {},
    '@/components/retrieval-filter/typing': { EMode: { ui: 'ui' }, EFieldType: {}, EMethod: {} },
    '@/components/retrieval-filter/retrieval-filter': { default: attrs => {
      filters.push(attrs);
      return null;
    } },
    '@/hooks/useUserConfig': { default: () => ({
      handleGetUserConfig: async key => { calls.push(['read', key]); return ['node']; },
      handleSetUserConfig: async value => { calls.push(['write', value]); return true; },
    }) },
  });
  const { shallowRef } = vue;
  const { default: Application } = load('profiling-application', {
    './profiling-filter': filter, './profiling-trend': { default: () => null },
    './profile-visualization/profile-visualization': { default: () => null },
    'bkui-vue': ui, '../services/profiling': {},
    '../composables/use-profile-results': { useProfileResults: () => ({
      graphLoading: shallowRef(false), trendLoading: shallowRef(false),
      graph: shallowRef({}), trends: shallowRef([]), graphError: shallowRef(''), trendError: shallowRef(''),
      callGraph: shallowRef(''), graphMode: shallowRef('combined'), traceMode: shallowRef(false),
    }) },
  });
  const query = {
    state: shallowRef({
      appName: 'orders', serviceName: 'api', mode: 'condition', dataType: 'cpu', view: {},
      commonWhere: [{ key: 'zone', value: ['a'] }], comparisonCommonWhere: [{ key: 'host', value: ['b'] }],
    }),
    detail: shallowRef({ data_types: [] }), fields: shallowRef([]), getFieldValues: async () => ({}),
    loading: shallowRef(false), labelsLoading: shallowRef(false), refreshBusy: shallowRef(false),
    submitted: shallowRef(null), error: shallowRef(''), labelError: shallowRef(''), bounds: shallowRef(null),
  };
  return { Application, query, filters, calls };
}

async function renderFilters(props) {
  const { Application, query, filters, calls } = createApplication();
  await renderToString(vue.createSSRApp(Application, { query, ...props }));
  assert.equal(filters.length, 2);
  return { filters, calls };
}

test('APM 数据类型行承载对比、详情和检索操作，独立页保持原结构', async () => {
  const switches = [];
  const buttons = [];
  const calls = [];
  const radio = (_, { slots }) => vue.h('span', slots.default());
  const ui = {
    Radio: { Group: radio, Button: radio },
    Switcher: props => { switches.push(props); return vue.h('input'); },
    Button: (props, { slots }) => { buttons.push(props); return vue.h('button', slots.default()); },
    Sideslider: () => null,
  };
  const { Application, query } = createApplication(ui);
  query.changeMode = value => calls.push(value);
  query.detail.value = { data_types: [{ key: 'cpu', name: 'CPU' }] };
  query.submitted.value = {};
  const tools = load('profiling-application-tools', { 'bkui-vue': ui, '@blueking/date-picker': {} });
  const { default: Apm } = load('../profiling-explore-apm', {
    'bkui-vue': ui, 'monitor-common/utils/profiling-url': { PROFILING_EXPLORE_PATH: '/trace/profiling-explore' },
    './components/profiling-apm-state': {}, './components/profiling-empty-state': empty,
    './components/profiling-application': { default: Application }, './components/profiling-application-tools': tools,
    './composables/use-profiling-apm': { useProfilingApm: () => ({ status: 'ready', query }) },
    '@/utils/app-link': { getAppLink: value => value },
  }, { open: url => calls.push(url) });

  async function renderRow() {
    const app = vue.createSSRApp(Apm, { context: { readonly: true } });
    app.directive('tippy', {});
    const html = await renderToString(app);
    assert.doesNotMatch(html, /profiling-explore-header|<header/);
    // 按节点验证包含关系，避免工具栏仅排在数据类型之后也能通过。
    function findRow(node) {
      if (node.props?.some(prop => prop.value?.content === 'profiling-options-row')) return node.loc.source;
      return node.children?.map(findRow).find(Boolean);
    }
    return findRow(parse(html));
  }
  const row = await renderRow();
  assert.match(row, /数据类型.*CPU.*汇聚方法.*profiling-application-tools.*对比模式.*时间对比.*profiling-service-detail-trigger.*Profiling 检索/);
  assert.equal(buttons[0]['aria-label'], '服务详情');
  assert.equal(buttons[0].disabled, false);
  switches[0].onChange(false);
  switches[1].onChange(true);
  buttons[1].onClick();
  assert.deepEqual(calls, ['none', 'time', '#/trace/profiling-explore?profiling=' + encodeURIComponent(JSON.stringify(query.state.value))]);

  const standalone = await renderToString(vue.createSSRApp(Application, { query }));
  assert.match(standalone, /profiling-data-options/);
  assert.doesNotMatch(standalone, /profiling-options-row|profiling-application-tools/);
  query.loading.value = true;
  query.detail.value = null;
  assert.match(await renderRow(), /profiling-options-skeleton.*profiling-application-tools/);
  query.loading.value = false;
  query.submitted.value = null;
  query.detail.value = { data_types: [] };
  assert.match(await renderRow(), /profiling-application-tools.*Profiling 检索/);
});

test('只读分享两侧常驻条件各自可见，配置仅存内存且无收藏入口', async () => {
  const { filters, calls } = await renderFilters({ readonly: true });
  for (const [index, filter] of filters.entries()) {
    assert.equal(filter.isShowFavorite, false);
    assert.deepEqual(await filter.handleGetUserConfig(filter.residentSettingOnlyId), [index ? 'host' : 'zone']);
    assert.equal(await filter.handleSetUserConfig('["new"]'), true);
    assert.deepEqual(await filter.handleGetUserConfig(filter.residentSettingOnlyId), ['new']);
  }
  assert.deepEqual(calls, []);
});

test('独立检索保留两侧收藏，合并常驻字段并持久化设置', async () => {
  const favorites = [];
  const { filters, calls } = await renderFilters({ onFavorite: edit => favorites.push(edit) });
  for (const [index, filter] of filters.entries()) {
    assert.equal(filter.isShowFavorite, true);
    filter.onFavorite(!index);
    assert.deepEqual(await filter.handleGetUserConfig(filter.residentSettingOnlyId), ['node', index ? 'host' : 'zone']);
  }
  assert.deepEqual(favorites, [true, false]);
  await filters[0].handleSetUserConfig('["new"]');
  assert.deepEqual(calls, [
    ['read', 'orders_api_PROFILING_RESIDENT_SETTING'],
    ['read', 'orders_api_PROFILING_COMPARISON_RESIDENT_SETTING'],
    ['write', '["new"]'],
  ]);
});
