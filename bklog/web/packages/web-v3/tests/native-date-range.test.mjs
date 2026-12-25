import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { parse } from '@vue/compiler-sfc';
import ts from 'typescript';

test('native range presets and confirmed dates update Vue 3 models before requesting a search', async () => {
  const file = new URL('../src/features/retrieval/workbench/condition-comp/select-date.vue', import.meta.url);
  const { descriptor, errors } = parse(readFileSync(file, 'utf8'));
  assert.deepEqual(errors, []);
  assert.match(descriptor.template.content, /<t-date-range-picker-panel/);
  assert.match(descriptor.template.content, /<t-date-range-picker\s/);
  const { outputText } = ts.transpileModule(descriptor.script.content, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  const exports = {};
  const cache = {};
  const imports = {
    'tdesign-vue-next': {},
    '@/app/state/domains/retrieve-store': {
      useRetrieveStore: () => ({
        updateCachePickerValue: date => { cache.date = date; },
        updateCacheTimeRange: range => { cache.range = range; },
      }),
    },
    '@/shared/global/overlay': {
      allocateOverlayZIndex: layer => {
        assert.equal(layer, 'DROPDOWN');
        return 4200;
      },
    },
  };
  new Function('require', 'exports', outputText)(name => imports[name], exports);
  const events = [];
  const vm = {
    ...exports.default.methods,
    isShowDatePicker: false,
    timeRange: '1h',
    datePickerValue: ['2020-01-01 10:00:00', '2020-01-01 11:00:00'],
    shortTextEnum: { 'Synthetic preset': '5m' },
    $emit: (...args) => events.push(args),
    $nextTick: async () => {},
  };
  vm.handleOpenChange(true);
  assert.equal(vm.pickerZIndex, 4200);
  const range = ['2020-01-01 10:55:00', '2020-01-01 11:00:00'];
  vm.handleDateChange(range, { trigger: 'pick' });
  vm.handleDateChange(range, { trigger: 'preset' });
  assert.deepEqual(events, []);
  await vm.handlePresetClick({ preset: { 'Synthetic preset': range } });
  assert.equal(vm.isShowDatePicker, false);
  assert.deepEqual(cache, { date: range, range: '5m' });
  assert.deepEqual(events.splice(0), [
    ['update:datePickerValue', range], ['update:timeRange', '5m'], ['date-picker-change'],
  ]);
  await vm.handleDateChange(range, { trigger: 'confirm' });
  assert.deepEqual(events, [
    ['update:datePickerValue', range], ['update:timeRange', 'customized'], ['date-picker-change'],
  ]);
});
