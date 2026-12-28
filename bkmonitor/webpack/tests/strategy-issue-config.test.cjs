const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const root = path.join(__dirname, '../src/monitor-pc/pages/strategy-config');
const compilerOptions = { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.CommonJS };
const issueSource = fs.readFileSync(path.join(root, 'strategy-config-set-new/alarm-handling/issue-config.ts'), 'utf8');
const issueHelpers = {};
new Function('exports', ts.transpileModule(issueSource, { compilerOptions }).outputText)(issueHelpers);

function loadPage(file, names, dependencies = {}) {
  const source = fs.readFileSync(path.join(root, file), 'utf8');
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  assert.deepEqual(ast.parseDiagnostics, []);
  const page = ast.statements.find(ts.isClassDeclaration);
  const methods = names.map(name => page.members.find(member => member.name?.text === name).getText(ast));
  const { outputText } = ts.transpileModule(`class Page { ${methods.join('\n')} } return new Page();`, { compilerOptions });
  const context = { ...issueHelpers, ...dependencies };
  return new Function(...Object.keys(context), outputText)(...Object.values(context));
}

const disabled = { is_enabled: false, aggregate_dimensions: [], conditions: [], alert_levels: [1, 2, 3] };
const draft = { aggregate_dimensions: ['host'], conditions: [], alert_levels: [2] };

async function edit(issueConfig, isClone = false) {
  let request;
  const form = loadPage('strategy-config-set-new/strategy-config-set.tsx',
    ['handleProcessData', 'handleSubmitStrategyConfig'], {
      MetricType: { TimeSeries: 'time_series', MultivariateAnomalyDetection: 'multivariate', HostAnomalyDetection: 'host' },
      PROMETHEUS: 'prometheus', DEFAULT_TIME_RANGE: [], RecoveryConfigStatusSetter: { RECOVERY: 'recovery' },
      deepClone: structuredClone, random: () => 'key', transformDataKey: value => value,
      saveStrategyV2: async params => { request = params; return {}; },
    });
  Object.assign(form, {
    id: 10, isClone, analyzingConditions: { triggerConfig: {}, recoveryConfig: {}, noDataConfig: {} },
    metricData: [], legalDimensionList: [], metricSelector: {}, sourceData: {}, detectionConfig: {}, record: {},
    monitorDataEditMode: 'Edit',
    handleDetectionRulesUnit() {}, initDetectionUnit() {}, handleValidateStrategyConfig: async () => true,
    handleQueryConfig: () => [], handleGetTargetParams: () => [], getAlgorithmList: () => [],
    handleMetricName: () => 'metric', getLevelDetects: () => [], $bkMessage() {}, $emit() {}, $t: key => key,
  });
  await form.handleProcessData({
    name: 'sample', actions: [], issue_config: issueConfig,
    items: [{ expression: 'a', query_configs: [], algorithms: [] }],
    notice: { config: { notify_interval: 60 }, options: { converge_config: {} }, user_groups: [] },
  });
  return { form, save: async () => { await form.handleSubmitStrategyConfig(); return request; } };
}

test('编辑与克隆均忽略关闭配置中的默认级别，保存时不启用聚合', async () => {
  for (const clone of [false, true]) {
    const { form, save } = await edit(disabled, clone);
    const params = await save();
    assert.equal('issue_config' in params, false);
    assert.equal(form.issueConfig, null);
    assert.equal('id' in params, !clone);
  }
});

test('修改普通处理套餐时回传空配置，不能删除原本已关闭的聚合', async () => {
  const { form, save } = await edit({ ...disabled, aggregate_dimensions: ['host'] });
  form.issueConfig = null;
  assert.equal('issue_config' in await save(), false);
});

test('主动重新开启时只提交用户选择的配置', async () => {
  const { form, save } = await edit(disabled);
  form.issueConfig = draft;
  assert.deepEqual((await save()).issue_config, { ...draft, is_enabled: true });
});

test('无聚合配置的策略继续按原逻辑保存', async () => {
  for (const config of [null, undefined, { ...draft, alert_levels: [], aggregate_dimensions: [] }]) {
    const { form, save } = await edit(config);
    assert.equal(form.issueConfig, null);
    assert.equal((await save()).issue_config, null);
  }
});

test('已开启和未提供开关的有效配置仍可编辑，主动移除时提交 null', async () => {
  for (const config of [draft, { ...draft, is_enabled: true }]) {
    const { form, save } = await edit(config);
    assert.deepEqual(form.issueConfig, config);
    assert.deepEqual((await save()).issue_config, { ...draft, is_enabled: true });
    form.issueConfig = null;
    assert.equal((await save()).issue_config, null);
  }
});

test('只读详情隐藏已关闭的聚合，保留普通处理套餐和已开启的聚合', () => {
  const page = loadPage('strategy-config-detail/strategy-config-detail-common.tsx', ['getActionsData']);
  const actions = [{ config_id: 1, options: { converge_config: { timedelta: 60 } } }];
  for (const config of [disabled, null, undefined, draft, { ...draft, is_enabled: true }]) {
    page.getActionsData({ actions, issue_config: config });
    assert.equal(page.issueConfig, config === disabled ? null : config ?? null);
    assert.equal(page.actionsData[0].config_id, 1);
  }
});
