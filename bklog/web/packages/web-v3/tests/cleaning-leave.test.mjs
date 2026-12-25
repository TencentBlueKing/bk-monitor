/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import { setImmediate as flush } from 'node:timers/promises';

import { cloneDeep } from 'lodash-es';
import ts from 'typescript';
import * as Vue from 'vue';
import { parse } from 'vue/compiler-sfc';

import { loadTypeScript } from './helpers/load-typescript.mjs';

const read = name => readFileSync(new URL(`../src/features/collection/${name}`, import.meta.url), 'utf8');
const detector = loadTypeScript(new URL('../src/shared/lib/change-detector.ts', import.meta.url));
const depth = loadTypeScript(new URL('../src/features/collection/access/ext-json-expand-depth.ts', import.meta.url));
const compile = source => {
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.React },
  });
  return new Function('exports', 'require', 'window', outputText);
};
const classic = compile(parse(read('access/step-field.vue')).descriptor.script.content);
// 仅在测试中暴露输入与操作，执行组件自己的 setup、挂载、请求和离开判定。
const current = compile(read('current/components/create-operation/step3-clean.tsx').replace(
  'expose({',
  'expose({ getDataLog, logOriginal, pathExample, formData, templateName, handleTempConfirm, handleCollectorChange,',
));

async function setup(component, props = { isCleanField: true }) {
  const samples = [];
  const events = [];
  const app = { checkAndGetData: async () => ({ isAllowed: true }) };
  const collection = Vue.reactive({ curCollect: {}, setCurCollect(data) { this.curCollect = data; } });
  const services = {
    source: { dataList: () => {
      const request = Promise.withResolvers();
      samples.push((log, path) => request.resolve({ data: [{ etl: { data: log, items: [{}] }, origin: { filename: path } }] }));
      return request.promise;
    } },
    collect: { getAllCollectors: async () => ({ data: [] }), getStorage: async () => ({ data: [] }) },
    clean: { getCleanStash: async () => ({ data: null }) },
  };
  let mount;
  let dirty;
  let vm;
  const emit = event => events.push([event, dirty()]);
  const deps = {
    vue: { ...Vue, onMounted: fn => { mount = fn; }, onBeforeUnmount() {} },
    pinia: { mapState: () => ({}) },
    'vue-router': { useRoute: () => ({ params: {}, query: {} }) },
    'lodash-es': { cloneDeep },
    '@/shared/lib/change-detector': detector,
    '@/shared/lib/clone-reactive-data': loadTypeScript(new URL('../src/shared/lib/clone-reactive-data.ts', import.meta.url)),
    '@/shared/lib/util': { deepClone: cloneDeep, judgeNumber: () => false },
    '@/shared/composables/use-page-change-detector': { usePageChangeDetector: guard => { dirty = guard.hasChanges; } },
    '@/shared/composables/use-locale': { default: () => ({ t: text => text }) },
    '@/shared/composables/use-feature-toggle': { isFeatureToggleOn: () => false },
    '@/shared/composables/use-space-selector': { useSpaceSelector: () => ({}) },
    '@/shared/global/overlay': { useOverlayZIndex() {} },
    '@/platform/services': { ServicesInstance: services },
    '@/app/state/domains/application-store': { useApplicationStore: () => app },
    '@/app/state/domains/collection-store': { useCollectionStore: () => collection },
    '@/features/collection/access/ext-json-expand-depth': depth,
    './ext-json-expand-depth': depth,
    '@/features/collection/shared/specified-log-time': { shouldValidateSpecifiedLogTime: () => false },
    '../../hook/useOperation': { useOperation: () => ({}) },
    '../../hook/useCollectList': { useCollectList: () => ({ goListPage: () => emit('leave') }) },
    '../../utils': { showMessage() {}, showCollectSaveFailure() {} },
    './log-timezone': { useLogTimeZone: () => ({}) },
    './route-utils': { isCollectionEditRoute: () => false },
    './storage-submit-params': { resolveCleanStorageSubmitFields: () => ({}) },
    '@/shared/lib/permission-actions': { checkPermission: async (s, p) => s.checkAndGetData(p) },
  };
  const exports = {};
  component(exports, id => deps[id] ?? {}, {});
  const page = exports.default;
  if (component === current) {
    page.setup({ configData: {}, ...props }, { emit, expose: state => { vm = Vue.proxyRefs(state); } });
    await mount();
  } else {
    const fieldTable = { tableList: [], getData: () => cloneDeep(fieldTable.tableList) };
    vm = Vue.reactive({
      ...props, ...page.methods, $t: text => text, $emit: emit, $refs: { fieldTable },
      $route: { query: {} }, $router: { push: () => emit('leave') }, $nextTick: Vue.nextTick,
      get curCollect() { return collection.curCollect; }, messageSuccess() {},
    });
    Object.assign(vm, page.data.call(vm));
    dirty = () => vm.getIsUpdateSubmitValue(true);
    await page.mounted.call(vm);
  }
  await flush();
  assert.equal(dirty(), false);
  return { vm, app, services, samples, dirty, events, collection };
}

for (const [name, component, refresh] of [['current', current, 'refresh'], ['classic', classic, 'logOriginRefresh']]) {
  test(`${name}: 自动样例只填未编辑字段，显式刷新保留另一字段和请求期间的新输入`, async () => {
    const { vm, samples, dirty } = await setup(component);
    vm.getDataLog('init');
    vm.logOriginal = 'edit';
    samples.shift()('a', 'b');
    await flush();
    assert.deepEqual([vm.logOriginal, vm.pathExample, dirty()], ['edit', 'b', true]);
    vm.pathExample = 'path';
    vm.getDataLog(refresh);
    samples.shift()('c', 'd');
    await flush();
    assert.deepEqual([vm.logOriginal, vm.pathExample, dirty()], ['c', 'path', true]);
    vm.getDataLog('pathRefresh');
    vm.pathExample = 'later';
    samples.shift()('e', 'f');
    await flush();
    assert.equal(vm.pathExample, 'later');
    vm.getDataLog('pathRefresh');
    samples.shift()('g', 'h');
    await flush();
    assert.equal(vm.pathExample, 'h');
    assert.equal(dirty(), false);
  });

  test(`${name}: 乱序的旧样例不回写，刷新不重置配置`, async () => {
    const { vm, samples, dirty } = await setup(component);
    vm.formData.etl_params.path_regexp = 'x';
    vm.getDataLog('init');
    vm.getDataLog(refresh);
    samples[1]('new', 'b');
    await flush();
    samples[0]('old', 'a');
    await flush();
    assert.equal(vm.logOriginal, 'new');
    assert.equal(dirty(), true);
    vm.formData.etl_params.path_regexp = '';
    assert.equal(dirty(), false);
  });

  test(`${name}: 模板失败保留修改，保存成功后离开时已更新基线`, async () => {
    const { vm, services, dirty, events } = await setup(component, { isTempField: true });
    vm[component === current ? 'templateName' : 'saveTempName'] = 'x';
    vm.logOriginal = 'edit';
    const save = () => component === current ? vm.handleTempConfirm() : vm.fieldCollection(false);
    services.clean.createTemplate = async () => ({ code: 1, result: false });
    await save();
    await flush();
    assert.equal(dirty(), true);
    assert.deepEqual(events, []);
    services.clean.createTemplate = async () => ({ code: 0, result: true });
    await save();
    await flush();
    assert.deepEqual(events[0], ['change-submit', false]);
    assert.equal(dirty(), false);
  });

  test(`${name}: 提交后继续编辑仅以已提交的配置和样例为基线`, async () => {
    const { vm, services, dirty } = await setup(component);
    const request = Promise.withResolvers();
    services.collect.fieldCollection = () => request.promise;
    vm.formData.etl_params.path_regexp = 'x';
    vm.logOriginal = 'a';
    let canSwitch;
    const callback = allowed => { canSwitch = allowed; };
    if (component === current) assert.equal(vm.isSubmitting(), false);
    if (component === current) await vm.handleSubmitSave({ action: 'saveOnly', callback });
    else vm.fieldCollection(true, callback);
    await flush();
    if (component === current) assert.equal(vm.isSubmitting(), true);
    vm.formData.etl_params.path_regexp = 'y';
    vm.logOriginal = 'b';
    request.resolve({ result: true, code: 0 });
    await flush();
    if (component === current) assert.equal(vm.isSubmitting(), false);
    assert.equal(canSwitch, false);
    assert.equal(dirty(), true);
    vm.formData.etl_params.path_regexp = 'x';
    assert.equal(dirty(), true);
    vm.logOriginal = 'a';
    assert.equal(dirty(), false);
  });

  test(`${name}: 入库失败保留编辑，重试成功才允许切换步骤`, async () => {
    const { vm, services, dirty } = await setup(component);
    const allowed = [];
    const callback = value => allowed.push(value);
    const save = () => component === current
      ? vm.handleSubmitSave({ action: 'saveOnly', callback })
      : vm.fieldCollection(true, callback);
    vm.logOriginal = 'manual';
    vm.formData.etl_params.path_regexp = 'x';
    services.collect.fieldCollection = async () => ({ result: false, code: 1 });
    await save();
    await flush();
    if (component === current) assert.equal(vm.isSubmitting(), false);
    assert.deepEqual(allowed, [false]);
    assert.equal(dirty(), true);
    services.collect.fieldCollection = async () => ({ result: true, code: 0 });
    await save();
    await flush();
    assert.deepEqual(allowed, [false, true]);
    assert.equal(dirty(), false);
  });

  test(`${name}: 切换采集项后，晚到的旧详情不能覆盖新项或触发旧样例`, async () => {
    const { vm, services, samples, collection } = await setup(component);
    const older = Promise.withResolvers();
    const newer = Promise.withResolvers();
    services.collect.details = ({ params }) => params.collector_config_id === 1 ? older.promise : newer.promise;
    vm.cleanCollectorList = [1, 2].map(collector_config_id => ({ collector_config_id, create_clean_able: true }));
    vm.handleCollectorChange(1);
    await flush();
    vm.handleCollectorChange(2);
    await flush();
    newer.resolve({ data: { collector_config_id: 2, fields: [], etl_params: {} } });
    await flush();
    older.resolve({ data: { collector_config_id: 1 } });
    await flush();
    assert.equal(collection.curCollect.collector_config_id, 2);
    assert.equal(samples.length, 1);
  });

  test(`${name}: 暂存配置晚到不能覆盖手动编辑，样例和入库仍可继续`, async () => {
    const { vm, services, samples, dirty, events } = await setup(component);
    const stash = Promise.withResolvers();
    services.collect.details = async () => ({ data: { collector_config_id: 1, etl_config: 'bk_log_text' } });
    services.clean.getCleanStash = () => stash.promise;
    vm.cleanCollectorList = [{ collector_config_id: 1, create_clean_able: true }];
    vm.handleCollectorChange(1);
    await flush();
    vm.formData.etl_params.path_regexp = 'edit';
    stash.resolve({ data: { clean_type: 'bk_log_text', etl_params: { path_regexp: 'auto' }, etl_fields: [] } });
    await flush();
    samples[0]('a', 'b');
    await flush();
    assert.equal(vm.formData.etl_params.path_regexp, 'edit');
    assert.equal(dirty(), true);
    services.collect.fieldCollection = async () => ({ result: true, code: 0 });
    if (component === current) await vm.handleSubmitSave();
    else vm.fieldCollection(true);
    await flush();
    assert.equal(dirty(), false);
    assert.ok(events.some(([event, changed]) => event === 'change-submit' && !changed));
  });

  test(`${name}: 另存为模板不能标记当前采集配置已保存`, async () => {
    const { vm, services, dirty, events } = await setup(component);
    services.clean.createTemplate = async () => ({ code: 0, result: true });
    vm.formData.etl_params.path_regexp = 'x';
    vm[component === current ? 'templateName' : 'saveTempName'] = 'template';
    if (component === current) await vm.handleTempConfirm();
    else vm.fieldCollection(false);
    await flush();
    assert.equal(dirty(), true);
    assert.deepEqual(events, []);
  });
}

test('classic: 取消不发提交事件，保存成功才允许干净离开', async () => {
  const { vm, services, events } = await setup(classic);
  vm.formData.etl_params.path_regexp = 'x';
  vm.handleCancel();
  assert.deepEqual(events.splice(0), [['leave', true]]);
  services.collect.fieldCollection = async () => ({ code: 0 });
  vm.fieldCollection(true);
  await flush();
  assert.deepEqual(events, [['change-submit', false], ['leave', false]]);
});

test('classic: 预览完成时保留表格内刚修改的字段', async () => {
  const { vm, services } = await setup(classic);
  vm.logOriginal = 'a';
  vm.params.etl_config = 'bk_log_json';
  vm.$refs.fieldTable.tableList = [{ field_name: 'a', alias_name: 'first' }];
  services.collect.getEtlPreview = async () => ({ data: { fields: [{ field_name: 'a', value: 'v' }] } });
  vm.requestEtlPreview('init');
  vm.$refs.fieldTable.tableList[0].alias_name = 'edited';
  await flush();
  assert.equal(vm.formData.fields[0].alias_name, 'edited');
  assert.equal(vm.formData.fields[0].value, 'v');
});

test('classic: 显式调试保留触发调试前的字段配置', async () => {
  const { vm, services } = await setup(classic);
  vm.logOriginal = 'a';
  vm.params.etl_config = vm.formData.etl_config = 'bk_log_json';
  vm.$refs.fieldTable.tableList = [{ field_name: 'a', alias_name: 'edited' }];
  services.collect.getEtlPreview = async () => ({ data: { fields: [{ field_name: 'a', value: 'v' }] } });
  vm.debugHandler();
  vm.$refs.fieldTable.tableList = [];
  await flush();
  assert.equal(vm.formData.fields[0].alias_name, 'edited');
});
