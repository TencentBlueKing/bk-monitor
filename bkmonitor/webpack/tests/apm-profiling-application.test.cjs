const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const vue = require('../src/trace/node_modules/vue');

const root = path.resolve(__dirname, '../src/trace/pages/profiling-explore');
const compiled = new Map();
const flush = () => new Promise(resolve => setImmediate(resolve));

// 使用真实的 Vue 作用域、查询逻辑、快照转换和 APM 服务层。定时器按实例隔离，避免影响 Node 测试进程。
function loadModule(dependencies, document, timers) {
  const cache = new Map();
  function read(file) {
    if (cache.has(file)) return cache.get(file);
    if (!compiled.has(file)) {
      const { outputText, diagnostics } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        fileName: file,
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
        reportDiagnostics: true,
      });
      assert.deepEqual(diagnostics, []);
      compiled.set(
        file,
        new Function('require', 'exports', 'document', 'window', 'setInterval', 'clearInterval', outputText)
      );
    }
    const exports = {};
    cache.set(file, exports);
    compiled.get(file)(
      id => {
        if (id in dependencies) return dependencies[id];
        if (id.startsWith('.')) return read(path.resolve(path.dirname(file), `${id}.ts`));
        throw new Error(`未隔离的依赖 ${id}`);
      },
      exports,
      document,
      { i18n: { t: key => key } },
      (callback, delay) => {
        const timer = { callback, delay };
        timers.add(timer);
        return timer;
      },
      timer => timers.delete(timer)
    );
    return exports;
  }
  return name => read(path.join(root, name));
}

function mount(t, props = {}, api = {}) {
  const context = vue.shallowReactive({
    bizId: 2,
    appName: 'orders',
    serviceName: 'api',
    timeRange: [10000, 30000],
    timezone: 'Asia/Shanghai',
    readonly: false,
    lockTimeRange: false,
    refreshInterval: -1,
    refreshImmediate: '',
    ...props,
  });
  const calls = {};
  function track(name, fallback) {
    calls[name] = [];
    return (...args) => {
      calls[name].push(args);
      return (api[name] || fallback)(...args);
    };
  }
  const document = { hidden: false };
  const timers = new Set();
  const snapshots = [];
  const dependencies = {
    vue,
    'vue-i18n': { useI18n: () => ({ t: key => key }) },
    '@blueking/date-picker': {
      DateRange: class {
        constructor([start, end]) {
          this.startDate = new Date(start);
          this.endDate = new Date(end);
          this.isValidate = true;
        }
      },
    },
    '@/components/retrieval-filter/typing': { EFieldType: { keyword: 'keyword' }, EMethod: { eq: 'eq' } },
    'monitor-api/modules/apm_service': { serviceInfo: track('serviceInfo', async () => service()) },
    'monitor-api/modules/apm_meta': { start: track('start', () => assert.fail('不应开启 Profiling')) },
    '../services/profiling': {
      getServiceDetail: track('detail', async () => ({
        data_types: [
          { key: 'cpu', default_agg_method: 'AVG' },
          { key: 'memory', default_agg_method: 'SUM' },
        ],
      })),
      getLabelKeys: track('keys', async () => ['instance']),
      getLabelValues: track('values', async () => ['worker']),
    },
  };
  const { useProfilingApm } = loadModule(dependencies, document, timers)('composables/use-profiling-apm.ts');
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const apm = scope.run(() => useProfilingApm(context, snapshot => snapshots.push(structuredClone(snapshot))));
  return { ...apm, context, calls, document, timers, snapshots, scope, dependencies };
}

function service(enabled = true, reported = true, manage = true) {
  return {
    application_id: 42,
    is_enabled_profiling: enabled,
    is_profiling_data_normal: reported,
    permission: { manage_apm_application_v2: manage },
  };
}

test('从 APM 恢复到独立页时请求完全一致，首次加载中切换收藏后仍同步地址栏', async t => {
  const { query, dependencies, scope, document, timers } = mount(t, {
    exploreQuery: {
      dataType: 'memory',
      mode: 'time',
      baselineRange: [11000, 12000],
      comparisonRange: [18000, 24000],
      where: [{ key: 'instance', value: ['api'] }],
      comparisonWhere: [{ key: 'instance', value: ['worker'] }],
      view: { graphMode: 'flame', keyword: 'render' },
    },
  });
  await flush();
  const route = vue.shallowReactive({ query: { profiling: JSON.stringify(query.state.value) } });
  const firstDetail = Promise.withResolvers();
  let first = true;
  const profileApi = dependencies['../services/profiling'];
  const { useProfilingQuery } = loadModule(
    {
      ...dependencies,
      vue: { ...vue, onMounted: () => {} },
      'vue-router': {
        useRoute: () => route,
        useRouter: () => ({
          replace: async ({ query }) => {
            route.query = query;
          },
        }),
      },
      'bkui-vue': {},
      dayjs: { default: require('dayjs') },
      'monitor-common/utils/utils': {},
      '@/i18n/dayjs': { getDefaultTimezone: () => 'UTC', updateTimezone: () => {} },
      '@/store/modules/app': { useAppStore: () => ({ bizId: 2 }) },
      '../../rum-explore/utils': {},
      '../services/files': {},
      '../services/profiling': {
        ...profileApi,
        getApplications: async () => [{ app_name: 'orders', services: [{ name: 'api' }] }],
        getServiceDetail: (...args) => {
          if (!first) return profileApi.getServiceDetail(...args);
          first = false;
          return firstDetail.promise;
        },
      },
    },
    document,
    timers
  )('composables/use-profiling-query.ts');
  const standalone = scope.run(useProfilingQuery);
  const initial = standalone.initialize();
  await flush();
  assert.equal(first, false);
  await standalone.applyState(JSON.parse(route.query.profiling));
  firstDetail.resolve({ data_types: [{ key: 'stale' }] });
  await initial;
  await flush();
  assert.deepEqual(standalone.submitted.value, query.submitted.value);
  assert.deepEqual(standalone.state.value.view, query.state.value.view);
  standalone.patchView({ keyword: 'new-keyword' });
  await flush();
  assert.equal(JSON.parse(route.query.profiling).view.keyword, 'new-keyword');
});

test('服务和全局时间由 APM 决定，快照只能恢复分析条件，路由回写不重复查询', async t => {
  const { context, calls, query, status, snapshots, timers } = mount(t, {
    exploreQuery: {
      bizId: 99,
      appName: 'other',
      serviceName: 'wrong',
      timeRange: [1, 2],
      timezone: 'UTC',
      refreshInterval: 60000,
      view: { tab: 'file', graphMode: 'table' },
      dataType: 'memory',
      aggregation: 'LAST',
      where: [{ key: 'instance', method: 'equal', value: ['worker'] }],
    },
  });
  await flush();
  assert.equal(status.value, 'ready');
  const identity = { bk_biz_id: 2, app_name: 'orders', service_name: 'api' };
  assert.deepEqual(calls.serviceInfo[0][0], identity);
  assert.deepEqual(calls.detail[0][0], { ...identity, start_time: 10, end_time: 30 });
  assert.equal(query.state.value.view.tab, 'application');
  assert.equal(query.state.value.view.graphMode, 'table');
  assert.equal(query.state.value.timezone, 'Asia/Shanghai');
  assert.equal(timers.size, 0);
  assert.deepEqual(query.submitted.value, {
    ...identity,
    data_type: 'memory',
    agg_method: 'LAST',
    start: 10000000,
    end: 30000000,
    filter_labels: { instance: 'worker' },
    diff_filter_labels: {},
    is_compared: false,
  });

  query.selectDataType('cpu');
  await flush();
  const snapshot = snapshots.at(-1);
  assert.equal(snapshot.dataType, 'cpu');
  for (const key of [
    'appName',
    'serviceName',
    'timeRange',
    'timezone',
    'refreshInterval',
    'bizId',
    'file',
    'collection',
  ]) {
    assert.equal(key in snapshot, false, key);
  }
  const before = [query.revision.value, snapshots.length, calls.keys.length];
  Object.assign(context, { exploreQuery: structuredClone(snapshot), timeRange: [...context.timeRange] });
  await flush();
  assert.deepEqual([query.revision.value, snapshots.length, calls.keys.length], before);
  assert.equal(calls.serviceInfo.length, 1);
  assert.equal(calls.detail.length, 1);

  context.exploreQuery = { ...snapshot, dataType: 'memory', aggregation: 'SUM' };
  await flush();
  assert.equal(query.submitted.value.data_type, 'memory');
  assert.equal(query.submitted.value.agg_method, 'SUM');
  assert.equal(query.revision.value, before[0] + 1);
  assert.equal(snapshots.length, before[1]);
});

test('宿主延迟提供服务时恢复原始链接，连续回写的中间值不会覆盖最新视图', async t => {
  const { context, calls, query, snapshots } = mount(t, {
    serviceName: '',
    exploreQuery: { dataType: 'memory', view: { keyword: 'worker' } },
  });
  await flush();
  assert.equal(calls.serviceInfo.length, 0);
  context.serviceName = 'api';
  await flush();
  assert.equal(query.submitted.value.data_type, 'memory');
  assert.equal(query.state.value.view.keyword, 'worker');
  query.patchView({ keyword: 'abc' });
  await flush();
  const first = snapshots.at(-1);
  query.patchView({ keyword: 'abcdef' });
  await flush();
  const last = snapshots.at(-1);
  context.exploreQuery = first;
  await flush();
  assert.equal(query.state.value.view.keyword, 'abcdef');
  context.exploreQuery = last;
  await flush();
  assert.equal(calls.detail.length, 1);
  context.exploreQuery = first;
  await flush();
  assert.equal(query.state.value.view.keyword, 'abc');
});

test('未获取到有效数据类型时切换对比模式不会提交链接里的过期类型', async t => {
  const { query, calls } = mount(
    t,
    { exploreQuery: { dataType: 'old' } },
    {
      detail: async () => ({ data_types: [] }),
    }
  );
  await flush();
  query.changeMode('condition');
  await flush();
  assert.equal(query.submitted.value, null);
  assert.equal(calls.keys.length, 0);
});

test('开通失败可重试，成功后按服务状态区分未上报和已上报', async t => {
  let info = service(false, false);
  const opening = Promise.withResolvers();
  const api = { serviceInfo: async () => info, start: () => opening.promise };
  const apm = mount(t, {}, api);
  await flush();
  assert.equal(apm.status.value, 'disabled');
  assert.equal(apm.calls.detail.length, 0);
  const failed = apm.enable();
  assert.equal(apm.enabling.value, true);
  apm.enable();
  assert.equal(apm.calls.start.length, 1);
  assert.deepEqual(apm.calls.start[0][0], { application_id: 42, type: 'profiling' });
  opening.reject(new Error('开通失败'));
  await failed;
  assert.equal(apm.status.value, 'disabled');
  assert.equal(apm.enabling.value, false);
  assert.ok(apm.enableError.value);
  info = service(true, false);
  api.start = async () => {};
  await apm.enable();
  await flush();
  assert.equal(apm.calls.start.length, 2);
  assert.equal(apm.enableError.value, '');
  assert.equal(apm.status.value, 'unreported');
  assert.equal(apm.calls.detail.length, 0);
  info = service();
  await apm.checkStatus();
  await flush();
  assert.equal(apm.status.value, 'ready');
  assert.equal(apm.query.submitted.value.service_name, 'api');
  assert.equal(apm.calls.detail.length, 1);
});

test('只读或没有管理权限时不能开通，有数据时仍能检索', async t => {
  for (const readonly of [true, false]) {
    let info = service(false, false, readonly);
    const apm = mount(t, { readonly }, { serviceInfo: async () => info });
    await flush();
    assert.equal(apm.status.value, 'disabled');
    await apm.enable();
    assert.equal(apm.calls.start.length, 0);
    info = service(true, true, readonly);
    await apm.checkStatus();
    await flush();
    assert.equal(apm.query.submitted.value.app_name, 'orders');
    apm.scope.stop();
  }
});

test('开通期间切换应用会取消请求，旧应用的成功响应不能触发新应用重检', async t => {
  const opening = Promise.withResolvers();
  const apm = mount(
    t,
    {},
    {
      serviceInfo: async ({ app_name }) =>
        app_name === 'orders' ? service(false, false) : { ...service(false, false, false), application_id: 43 },
      start: () => opening.promise,
    }
  );
  await flush();
  const result = apm.enable();
  apm.context.appName = 'accounts';
  await flush();
  assert.equal(apm.calls.start[0][1].signal.aborted, true);
  assert.equal(apm.enabling.value, false);
  opening.resolve();
  await result;
  assert.equal(apm.calls.serviceInfo.length, 2);
  assert.equal(apm.serviceStatus.value.applicationId, 43);
  assert.equal(apm.serviceStatus.value.canManage, false);
  assert.equal(apm.status.value, 'disabled');
});

test('状态请求失败和无效应用 ID 都不能误报未开通，重试恢复后才查详情', async t => {
  const responses = [new Error('服务请求失败'), { ...service(false, false), application_id: -1 }, service()];
  const apm = mount(
    t,
    {},
    {
      serviceInfo: async () => {
        const response = responses.shift();
        if (response instanceof Error) throw response;
        return response;
      },
    }
  );
  await flush();
  assert.equal(apm.status.value, 'failed');
  await apm.checkStatus();
  assert.equal(apm.status.value, 'failed');
  await apm.enable();
  assert.equal(apm.calls.start.length, 0);
  assert.equal(apm.calls.detail.length, 0);
  await apm.checkStatus();
  await flush();
  assert.equal(apm.status.value, 'ready');
  assert.equal(apm.calls.detail.length, 1);
});

test('缺少服务时不回退到首个服务，连续切换时旧状态和旧详情均不能覆盖新服务', async t => {
  const oldStatus = Promise.withResolvers();
  const oldDetail = Promise.withResolvers();
  const { context, calls, query, status, snapshots } = mount(
    t,
    { serviceName: '' },
    {
      serviceInfo: async params => (params.service_name === 'first' ? oldStatus.promise : service()),
      detail: async params => (params.app_name === 'orders' ? oldDetail.promise : { data_types: [{ key: 'memory' }] }),
    }
  );
  await flush();
  assert.equal(calls.serviceInfo.length, 0);
  assert.equal(query.submitted.value, null);
  context.serviceName = 'first';
  await flush();
  context.serviceName = 'second';
  await flush();
  assert.equal(calls.serviceInfo[0][1].signal.aborted, true);
  assert.equal(calls.detail.length, 1);

  Object.assign(context, { bizId: 3, appName: 'accounts', timeRange: [30000, 50000] });
  await flush();
  assert.equal(calls.detail[0][1].aborted, true);
  assert.deepEqual(calls.detail[1][0], {
    bk_biz_id: 3,
    app_name: 'accounts',
    service_name: 'second',
    start_time: 30,
    end_time: 50,
  });
  const before = snapshots.length;
  oldStatus.resolve(service(false, false));
  oldDetail.resolve({ data_types: [{ key: 'old-cpu' }] });
  await flush();
  assert.equal(status.value, 'ready');
  assert.equal(query.submitted.value.data_type, 'memory');
  assert.equal(query.submitted.value.bk_biz_id, 3);
  assert.equal(calls.keys.length, 1);
  assert.equal(snapshots.length, before);
});

test('切换服务取消原标签值请求，清空条件、图表和已提交的查询', async t => {
  const values = Promise.withResolvers();
  const { context, calls, query, status } = mount(
    t,
    {},
    {
      serviceInfo: async params => (params.service_name === 'api' ? service() : service(true, false)),
      values: () => values.promise,
    }
  );
  await flush();
  query.changeFilters({ where: [{ key: 'instance', value: ['old-worker'] }] });
  query.patchView({ keyword: 'old-function' });
  await flush();
  const result = query.getFieldValues({ fields: ['instance'] });
  context.serviceName = 'worker';
  await flush();
  assert.equal(calls.values[0][3].aborted, true);
  values.resolve(['old-worker']);
  assert.deepEqual(await result, { count: 0, list: [] });
  assert.equal(status.value, 'unreported');
  assert.deepEqual(query.state.value.where, []);
  assert.equal(query.state.value.view.keyword, '');
  assert.equal(query.submitted.value, null);
  assert.equal(query.detail.value, null);
  assert.deepEqual(query.fields.value, []);
});

test('时间对比的两侧框选独立于全局时间，宿主范围和时区同时改变只刷新一次', async t => {
  const { context, query, snapshots } = mount(t);
  await flush();
  query.changeMode('time');
  const revision = query.revision.value;
  query.selectRange('baseline', [12000, 15000]);
  query.selectRange('comparison', [22000, 26000]);
  await flush();
  assert.equal(query.revision.value, revision);
  assert.deepEqual(context.timeRange, [10000, 30000]);
  assert.deepEqual(query.submitted.value.filter_labels, { start: 12000000, end: 15000000 });
  assert.deepEqual(query.submitted.value.diff_filter_labels, { start: 22000000, end: 26000000 });
  const snapshot = snapshots.at(-1);
  assert.deepEqual(snapshot.resolvedTimeRange, context.timeRange);
  assert.deepEqual(snapshot.baselineRange, [12000, 15000]);
  assert.deepEqual(snapshot.comparisonRange, [22000, 26000]);

  Object.assign(context, { timeRange: [50000, 90000], timezone: 'UTC', exploreQuery: structuredClone(snapshot) });
  await flush();
  assert.equal(query.state.value.timezone, 'UTC');
  assert.equal(query.revision.value, revision + 1);
  assert.deepEqual(query.state.value.baselineRange, [50000, 70000]);
  assert.deepEqual(query.state.value.comparisonRange, [70000, 90000]);
  assert.equal(query.submitted.value.start, 50000000);
  assert.equal(query.submitted.value.end, 90000000);
});

test('趋势与图表独立重试，时间框选只重查图表，切服务取消旧请求', async t => {
  const { query, scope, context, dependencies, document, timers } = mount(t, { exploreQuery: { mode: 'time' } });
  await flush();
  const requests = { trends: [], graphs: [] };
  const api = dependencies['../services/profiling'];
  api.getProfile = async (params, signal) => {
    requests.graphs.push({ params, signal });
    if (requests.graphs.length === 1) throw new Error('graph');
    return { unit: 'bytes' };
  };
  api.getTrend = async (params, signal) => {
    requests.trends.push({ params, signal });
    if (requests.trends.length <= 2) throw new Error('trend');
    return { series: [] };
  };
  const { useProfileResults } = loadModule(dependencies, document, timers)('composables/use-profile-results.ts');
  const results = scope.run(() =>
    useProfileResults({
      query: query.submitted,
      active: query.active,
      revision: query.revision,
      graphMode: vue.shallowRef('combined'),
      traceMode: vue.shallowRef(false),
      timeComparison: vue.shallowRef(true),
    })
  );
  await flush();
  assert.equal(results.graphError.value, 'graph');
  assert.equal(results.trendError.value, 'trend');
  await results.retryGraph();
  assert.equal(results.graph.value.unit, 'bytes');
  assert.equal(results.trendError.value, 'trend');
  assert.equal(requests.trends.length, 2);
  await results.retryTrends();
  assert.equal(results.trendError.value, '');
  assert.equal(requests.graphs.length, 2);
  query.selectRange('baseline', [11000, 15000]);
  await flush();
  assert.equal(requests.trends.length, 4);
  assert.equal(requests.graphs.length, 3);
  assert.equal(requests.graphs.at(-1).params.filter_labels.start, 11000000);
  const oldGraph = requests.graphs.at(-1);
  const oldTrend = requests.trends.at(-1);
  context.serviceName = 'other';
  await flush();
  assert.equal(oldGraph.signal.aborted, true);
  assert.equal(oldTrend.signal.aborted, true);
  assert.equal(requests.graphs.at(-1).params.service_name, 'other');
});

test('自动刷新只有一个定时器，繁忙或页面不可见时跳过，停用和卸载时清理', async t => {
  const { context, document, timers, query, scope, calls } = mount(t, { refreshInterval: 60000 });
  await flush();
  assert.equal(timers.size, 1);
  const [first] = timers;
  assert.equal(first.delay, 60000);
  const revision = query.revision.value;
  document.hidden = true;
  first.callback();
  document.hidden = false;
  query.refreshBusy.value = true;
  first.callback();
  assert.equal(query.revision.value, revision);
  query.refreshBusy.value = false;
  first.callback();
  assert.equal(query.revision.value, revision + 1);

  Object.assign(context, { refreshInterval: 300000, refreshImmediate: 'manual' });
  await flush();
  assert.equal(query.revision.value, revision + 2);
  assert.equal(timers.size, 1);
  assert.equal(timers.has(first), false);
  assert.equal([...timers][0].delay, 300000);
  context.refreshInterval = -1;
  await flush();
  assert.equal(timers.size, 0);
  context.refreshInterval = 60000;
  await flush();
  assert.equal(timers.size, 1);
  scope.stop();
  assert.equal(timers.size, 0);
  assert.equal(calls.serviceInfo.at(-1)[1].signal.aborted, true);
  assert.equal(calls.keys.at(-1)[1].aborted, true);
});
