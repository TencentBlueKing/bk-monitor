const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const ts = require('typescript');

const file = path.join(__dirname, '../src/components/filter-rule/operators.ts');
const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 },
});
const exportsObject = {};
vm.runInNewContext(outputText, { exports: exportsObject, TextEncoder });
const {
  clusteringFilterValues,
  defaultMatchMissing,
  hasValidFilterValue,
  serializeClusteringFilterRules,
  valuesAfterFilterOperatorChange,
} = exportsObject;
const normalize = value => JSON.parse(JSON.stringify(value));

test('existence and boolean rules require no value and survive serialization', () => {
  const ops = ['exists', 'not_exists', 'is_true', 'is_false'];
  for (const op of ops) {
    assert.ok(hasValidFilterValue(op, []));
    assert.deepEqual(normalize(valuesAfterFilterOperatorChange('=', op, ['previous'])), []);
    assert.deepEqual(normalize(clusteringFilterValues(op)), []);
  }
  assert.deepEqual(
    normalize(serializeClusteringFilterRules(ops.map(op => ({ field_name: 'field', op, logic_operator: 'and' })))),
    ops.map(op => ({ fields_name: 'field', logic_operator: 'and', op, value: [] })),
  );
});

test('numeric comparisons require one decimal value and preserve its full precision', () => {
  const values = ['0', '-2.50', '1e-1024', '9007199254740993'];
  for (const value of values) {
    assert.ok(hasValidFilterValue('>=', [value]));
    assert.deepEqual(normalize(serializeClusteringFilterRules([{ fields_name: 'amount', op: '>=', value }])), [
      { fields_name: 'amount', op: '>=', value: [value] },
    ]);
  }
  assert.deepEqual(normalize(clusteringFilterValues('>', 0)), ['0']);
  for (const invalid of [[], [''], [' 0'], ['0\n'], ['1e1025'], ['NaN'], ['Infinity'], ['0', '1']]) {
    assert.equal(hasValidFilterValue('<', invalid), false);
  }
});

test('wildcards preserve all values and reject an unpaired final escape', () => {
  const patterns = ['a*', 'A\\?b', 'z\\\\'];
  assert.ok(hasValidFilterValue('wildcard', patterns));
  assert.equal(hasValidFilterValue('not_wildcard', ['x\\']), false);
  assert.deepEqual(
    normalize(serializeClusteringFilterRules([{ fields_name: 'field', op: 'wildcard', value: patterns }])),
    [{ fields_name: 'field', op: 'wildcard', value: patterns }],
  );
});

test('editing rules preserves explicit missing-field behavior while leaving legacy defaults implicit', () => {
  assert.ok(defaultMatchMissing('!=', 'object.child'));
  assert.equal(defaultMatchMissing('!=', 'field'), false);
  assert.equal(defaultMatchMissing('not_wildcard', 'object.child'), false);
  const rules = [
    { fields_name: 'object.child', op: '!=', value: ['x'], match_missing: false },
    { fields_name: 'field', op: 'not_wildcard', value: ['y*'], match_missing: true },
    { fields_name: 'field', op: 'exclude', value: ['z'] },
    { fields_name: 'other', op: 'exists', value: [], match_missing: true },
    { fields_name: '', op: '=', value: [] },
  ];
  assert.deepEqual(normalize(serializeClusteringFilterRules(rules)), [
    rules[0],
    rules[1],
    rules[2],
    { fields_name: 'other', op: 'exists', value: [] },
  ]);
});

test('the access preview sends the same conditions as the save request', () => {
  const view = path.join(
    __dirname,
    '../src/views/retrieve-v3/search-result/log-clustering/quick-open-cluster/cluster-access/preview-result/index.tsx',
  );
  const source = ts.createSourceFile(view, fs.readFileSync(view, 'utf8'), ts.ScriptTarget.Latest, true);
  function find(node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(source) === 'generateQueryData') {
      return node.initializer;
    }
    return ts.forEachChild(node, find);
  }
  const callback = find(source);
  assert.ok(callback);
  const js = ts.transpileModule('(' + callback.getText(source) + ')', {
    compilerOptions: { target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const generateQueryData = vm.runInNewContext(js, {
    getCurrentWeekRange: () => ({ start: 1, end: 2 }),
    props: {
      ruleList: [
        { field_name: 'object.child', op: 'not_exists' },
        { fields_name: 'text', op: 'not_wildcard', value: ['x?'], match_missing: false, logic_operator: 'or' },
      ],
    },
    serializeClusteringFilterRules,
  });
  assert.deepEqual(normalize(generateQueryData().addition), [
    { field: 'object.child', operator: 'not_exists', value: [] },
    { field: 'text', operator: 'not_wildcard', value: ['x?'], match_missing: false, condition: 'or' },
  ]);
});
