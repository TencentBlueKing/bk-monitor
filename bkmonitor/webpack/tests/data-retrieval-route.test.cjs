const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const overview = require('../../packages/monitor_web/scene_view/builtin/view_configs/apm_service-service-default-overview.json');
const read = file => fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
const compilerOptions = { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 };
const utils = { deepClone: structuredClone, random: () => 'test-id' };

function loadModule(file, dependencies = {}) {
  const code = ts.transpileModule(read(file), { compilerOptions }).outputText;
  const exports = {};
  new Function('exports', 'require', code)(exports, name => {
    if (name === 'monitor-common/utils/utils') return utils;
    assert.ok(name in dependencies, `Unexpected import: ${name}`);
    return dependencies[name];
  });
  return exports;
}

const { VariablesService } = loadModule('monitor-ui/chart-plugins/utils/variable.ts');
const metricTypes = loadModule('monitor-pc/pages/strategy-config/strategy-config-set-new/typings/index.ts', {
  '../../../../constant/constant': { INTERVAL_LIST: [] },
});
const { DataRetrievalQueryItem } = loadModule('monitor-pc/pages/data-retrieval/typings/index.ts', {
  '../../strategy-config/strategy-config-set-new/typings': metricTypes,
});

// 直接运行页面的路由还原和查询方法，保留真实的指标模型及表达式处理。
const file = 'monitor-pc/pages/data-retrieval/data-retrieval.tsx';
const source = ts.createSourceFile(file, read(file), ts.ScriptTarget.Latest, true);
const component = source.statements.find(ts.isClassDeclaration);
const methods = [
  'handleBeforeRouteEnter', 'handleRouteQueryData', 'getRoutePromqlData', 'handleInterval', 'handleFilterExpression',
  'handleDefaultCompareValue',
  'handleUpdateAlias', 'createItemName', 'handleQuery', 'getQueryParams', 'getQueryConfgs', 'getExpressions',
  'getFunctions', 'getCompare', 'getTargets',
].map(name => component.members.find(member => member.name?.getText(source) === name).getText(source));
const code = ts.transpileModule(`class Page { ${methods.join('\n')} } return Page;`, { compilerOptions }).outputText;

function createPage(requests = []) {
  const dependencies = {
    DataRetrievalQueryItem,
    NAME_CHAR: 'abcdefghijklmnopqrstuvwxyz',
    random: utils.random,
    localStorage: { setItem() {} },
    CancelToken: class {},
    getDefaultTimezone: () => 'Asia/Shanghai',
    handleTransformToTimestamp: () => [1000000, 1604800],
    getMetricListV2: async ({ conditions }) => ({
      metric_list: [{ metric_id: 'custom.test.bk_apm_count', ...Object.fromEntries(conditions.map(c => [c.key, c.value])) }],
    }),
    getGraphQueryConfig: async params => {
      requests.push(params);
      return { panels: [] };
    },
  };
  const Page = new Function(...Object.keys(dependencies), code)(...Object.values(dependencies));
  return Object.assign(new Page(), {
    compareValue: { tools: {} }, target: { targetType: 'INSTANCE' }, expandedData: [], routerParamsUpdate() {},
  });
}

test('APM 服务概览错误数跳转后自动检索三条指标，并保留错误率表达式与筛选条件', async () => {
  const panel = overview.overview_panels.find(item => item.options?.apm_time_series?.metric === 'error_count');
  const variables = new VariablesService({ table_id: 'test', app_name: 'demo', service_name: 'web', interval: 'auto' });
  const targets = panel.targets.map(target => variables.transformVariables(target));
  const requests = [];
  const page = createPage(requests);
  page.$route = { query: { targets: encodeURIComponent(JSON.stringify(targets)), from: 'now-7d', to: 'now' } };
  // 路由钩子没有返回异步任务，捕获它以等待指标回填并直接暴露解析异常。
  let pending;
  const restore = page.handleRouteQueryData.bind(page);
  page.handleRouteQueryData = (...args) => {
    pending = restore(...args);
    return pending;
  };
  page.handleBeforeRouteEnter(page.$route, { name: '' });
  await pending;

  assert.deepEqual(page.compareValue.tools.timeRange, ['now-7d', 'now']);
  assert.equal(requests.length, 1);
  const { query_configs: queries, expressions } = requests[0];
  assert.deepEqual(queries.map(q => q.alias), ['a', 'b', 'c']);
  assert.deepEqual(expressions, { d: 'b / c' });
  for (const query of queries) {
    assert.equal(query.interval, 'auto');
    assert.equal(query.metric, 'bk_apm_count');
    assert.equal(query.table, 'test');
    assert.equal(query.method, 'SUM');
    assert.deepEqual(query.where.find(item => item.key === 'service_name').value, ['web']);
  }
  assert.deepEqual(queries.map(q => q.where.find(item => item.key === 'status_code')?.value), [['2'], ['2'], undefined]);
});

test('缺失、空或无法解析的路由周期使用自动聚合', () => {
  const page = createPage();
  for (const interval of [undefined, null, '', 'auto', '$interval', 'invalid', 'bad5s', '1w', NaN, Infinity]) {
    assert.equal(page.handleInterval(interval), 'auto', String(interval));
  }
});

test('显式指定的秒数、数字字符串与带单位周期保留原有换算', () => {
  const page = createPage();
  assert.equal(page.handleInterval(60), 60);
  assert.equal(page.handleInterval('120'), 120);
  assert.equal(page.handleInterval('2', 'h'), 7200);
  assert.equal(page.handleInterval('30s', 'h'), 30);
  assert.equal(page.handleInterval('1d'), 86400);
});
