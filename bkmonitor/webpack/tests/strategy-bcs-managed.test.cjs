const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

function page(file, methods, deps) {
  const source = fs.readFileSync(path.join(__dirname, '../src/monitor-pc/pages/strategy-config', file), 'utf8');
  const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  assert.deepEqual(ast.parseDiagnostics, []);
  const component = ast.statements.find(ts.isClassDeclaration);
  const members = methods.map(name => component.members.find(member => member.name?.text === name).getText(ast));
  const { outputText } = ts.transpileModule(`class Page { ${members.join('\n')} } return new Page();`, {
    compilerOptions: { target: ts.ScriptTarget.ES2022 },
  });
  return new Function(...Object.keys(deps), outputText)(...Object.values(deps));
}

test('mixed selection keeps enable/disable, share and export but blocks content updates and deletion', () => {
  const list = page('strategy-config-common/strategy-config.tsx',
    ['hasBcsManagedSelection', 'isBcsBatchRestricted', 'isBatchItemDisabled'], {});
  list.table = { select: [{}, { isBcsManaged: true }] };
  list.isSameObjectType = true;
  list.hasEditDetection = true;
  for (const id of [6, 19, 22, 23]) assert.equal(list.isBatchItemDisabled({ id }), false);
  for (const id of [7, 8, 14, 21]) assert.equal(list.isBatchItemDisabled({ id }), true);
  list.table.select.pop();
  for (const id of [7, 8, 14, 21]) assert.equal(list.isBatchItemDisabled({ id }), false);
});

test('only the strategy enable switch sends a managed update', async () => {
  const requests = [];
  const list = page('strategy-config-common/strategy-config.tsx', ['handlePreSwitchChange'], {
    updatePartialStrategyV2: async params => requests.push(params),
  });
  Object.assign(list, { authority: { MANAGE_AUTH: true }, $t: key => key, $bkMessage() {}, handleGetListData() {} });
  const row = { id: 1, isBcsManaged: true, enabled: false };
  assert.equal(await list.handlePreSwitchChange(row, 'noDataEnabled'), false);
  assert.equal(await list.handlePreSwitchChange(row, 'needPoll'), false);
  assert.equal(await list.handlePreSwitchChange(row, 'enabled'), true);
  assert.deepEqual(requests, [{ ids: [1], edit_data: { is_enabled: true } }]);
});

test('managed strategies are read-only on edit and editable on clone without changing legacy edit permissions', async () => {
  const detail = { is_bcs_managed: true, edit_allowed: false };
  const form = page('strategy-config-set-new/strategy-config-set.tsx',
    ['isClone', 'getStrategyConfigDetail', 'submitBtnDisabled'], {
      getTargetDetail: async () => ({}),
      getStrategyV2: async () => detail,
    });
  Object.assign(form, {
    $route: { name: 'strategy-config-edit', query: {} },
    monitorDataEditMode: 'Edit', metricData: [{ metric_id: 'sample' }], monitorDataLoading: false,
    updateRouteNavName() {}, handleProcessData() {},
  });
  await form.getStrategyConfigDetail(1);
  assert.equal(form.submitBtnDisabled, true);
  form.$route.name = 'strategy-config-clone';
  await form.getStrategyConfigDetail(1);
  assert.equal(form.submitBtnDisabled, false);
  delete detail.is_bcs_managed;
  await form.getStrategyConfigDetail(1);
  assert.equal(form.submitBtnDisabled, true);
  detail.edit_allowed = true;
  await form.getStrategyConfigDetail(1);
  assert.equal(form.submitBtnDisabled, false);
});
