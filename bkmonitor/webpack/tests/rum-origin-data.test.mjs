import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
import path from 'node:path';
import test from 'node:test';
import ts from 'typescript';

const file = path.resolve(import.meta.dirname, '../src/trace/pages/rum-explore/detail/composables/use-origin-data.ts');
const traceRequire = createRequire(file);
const { shallowRef } = traceRequire('vue');
const code = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true },
}).outputText;
const imports = {
  '../../constants': { RumModeEnum: { VIEW: 'view' } },
  '../../utils': {},
  '../constants': { ORIGIN_NESTED_KEYS: new Set(['attributes', 'resource', 'events', 'links']) },
};
const originModule = {};
new Function('require', 'exports', code)(id => imports[id] ?? traceRequire(id), originModule);
const { useOriginData } = originModule;

test('View 属性和搜索摘要只隐藏未上报的 timing 字段，保留 0 和 false', () => {
  const attributes = {
    'timing.fetch_start': null,
    'timing.connect_end': undefined,
    'timing.start_time': 0,
    'timing.response_start': 12,
    'timing.incomplete': false,
    'view.loading_time': null,
  };
  const { blocks, keywords } = useOriginData({ attributes }, [], 'view');
  const panel = () => blocks.value.find(block => block.key === 'attributes');
  const rows = panel().rows.map(row => [row.key, row.displayValue]);
  assert.deepEqual(rows, [
    ['timing.start_time', '0'],
    ['timing.response_start', '12'],
    ['timing.incomplete', 'false'],
    ['view.loading_time', ''],
  ]);
  assert.doesNotMatch(panel().summary, /fetch_start|connect_end/);
  keywords.value = { attributes: 'fetch_start' };
  assert.deepEqual(panel().rows, []);
  assert.equal(attributes['timing.fetch_start'], null);
});

test('切换到 View 时隐藏只含空时序的 Attributes 块，其他视角和 Resource 不受影响', () => {
  const mode = shallowRef('span');
  const data = { attributes: { 'timing.start_time': null }, resource: { 'timing.start_time': null } };
  const { blocks } = useOriginData(data, [], mode);
  const keys = () => blocks.value.map(block => block.key);
  assert.deepEqual(keys(), ['attributes', 'resource']);
  mode.value = 'view';
  assert.deepEqual(keys(), ['resource']);
  mode.value = 'session';
  assert.deepEqual(keys(), ['attributes', 'resource']);
});
