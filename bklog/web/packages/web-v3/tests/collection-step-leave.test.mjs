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
import { test } from 'node:test';
import ts from 'typescript';
import * as vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const root = new URL('../src/features/collection/current/components/create-operation/', import.meta.url);
const changes = loadTypeScript(new URL('../src/shared/lib/change-detector.ts', import.meta.url));
const clone = loadTypeScript(new URL('../src/shared/lib/clone-reactive-data.ts', import.meta.url));

function setup(t, file, props = {}, services = {}, emit = () => {}) {
  const scope = vue.effectScope();
  const dialogs = [];
  const leaves = [];
  const route = {
    name: props.isEdit ? 'collectEdit' : 'collectAdd',
    params: props.isEdit ? { collectorId: '1' } : {},
    query: { typeKey: props.scenarioId },
  };
  let beforeMount, mounted, dispose, exposed, detector, cards;
  const { default: component } = loadTypeScript(new URL(`${file}.tsx`, root), {
    vue: {
      ...vue,
      onBeforeMount(fn) { beforeMount = fn; },
      onMounted(fn) { mounted = fn; },
      onBeforeUnmount(fn) { dispose = fn; },
      defineAsyncComponent: () => ({}),
    },
    'vue-router': { useRoute: () => route, useRouter: () => ({ replace() {} }) },
    'tdesign-vue-next': { Steps: 'steps', StepItem: 'item', Button: 'button', InputNumber: 'input' },
    '@/shared/composables/use-locale': () => ({ t: text => text }),
    '@/shared/composables/use-router': () => ({ replace() {} }),
    '@/shared/composables/use-page-change-detector': { usePageChangeDetector(d) { detector = d; } },
    '@/shared/lib/change-detector': changes,
    '@/shared/lib/clone-reactive-data': clone,
    '@/shared/lib/collector-api-error': {},
    '@/shared/utils/typed-record': { asDictionary: value => value },
    '@/shared/ui/dialog/show-confirmation': { showConfirmation(options) { dialogs.push(options); } },
    '@/shared/ui/form/validate': { assertValidForm: async () => {} },
    '@/shared/ui/loading/route-view-skeleton': {},
    '@/shared/ui/loading/native': { Loading: 'section' },
    '@/shared/global/overlay/z-index-manager.js': { Z_INDEX_LAYERS: {} },
    '@/app/state/domains/application-store': { useApplicationStore: () => ({}) },
    '@/app/state/domains/collection-store': { useCollectionStore: () => ({ setCurCollect() {}, updateCurCollect() {} }) },
    '@/app/state/domains/globals-store': {},
    '@/platform/services': { ServicesInstance: services },
    '../../../../clusters/current/cluster-manage/cluster-type-tabs.tsx': {},
    '../../../../clusters/current/cluster-manage/use-cluster-type': {
      CLUSTER_TYPES: { ES: 'es' },
      useClusterType: ({ onTabChange }) => ({
        activeTab: vue.ref('es'), isDorisMode: vue.ref(false), checkDorisAccess() {},
        handleTabClick: () => onTabChange('es', '', true),
      }),
    },
    '../../hook/useOperation': { useOperation: () => ({
      cardRender(value) { cards = value; }, sortByPermission: value => value,
    }) },
    '../../hook/useCollectList': { useCollectList: () => ({
      bkBizId: vue.ref(1), spaceUid: vue.ref(''),
      goListPage: () => leaves.push(detector ? detector.hasChanges() : exposed.hasConfigChanged(true)),
    }) },
    '../../utils': { showMessage() {}, showCollectSaveFailure() {}, showUnshownRequestError() {} },
    '../../save-failure': {},
    '../business-comp/step4/cluster-table': {},
    '@/features/collection/ip-selector/ip-selector-nodes': {},
    '../business-comp/step2/device-metadata': {},
    '../business-comp/step2/event-filter': {},
    '../business-comp/step2/line-rule-config': {},
    '../business-comp/step2/log-filter': {},
    '../business-comp/step2/container-collection/append-log-tags': {},
    '../business-comp/step2/container-collection/configuration-item-list': {},
    '../business-comp/step2/index-config-import-dialog': {},
    '../common-comp/input-add-group': {},
    './defaultConfig': {},
    '../business-comp/step2/base-info': {},
    '../business-comp/step2/third-party-logs/bkdata-select-dialog': {},
    '../business-comp/step2/third-party-logs/es-select-dialog': {},
    '../common-comp/drag-tag': {},
    '../common-comp/info-tips': {},
    '../common-comp/table-component': {},
    './route-utils': { isCollectionEditRoute: name => name === 'collectEdit' },
    './step1-classify': {}, './preload': { preloadCreateStepByType() {} }, './form-skeleton': {},
  }, { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' });
  const render = scope.run(() => component.setup(props, { emit, expose(api) { exposed = api; } }));
  beforeMount?.();
  t.after(() => scope.stop());
  const active = () => render().children.at(-1);
  const steps = () => render().children.find(n => n?.props?.class === 'create-step').children[0].children[0].props;
  return {
    mounted, dispose, exposed, dialogs, leaves, active, steps, render,
    setStep(api) { active().ref.r.value = api; },
    dirty: () => detector.hasChanges(),
    card(key) { render(); return cards.find(c => c.key === key).renderFn(); },
  };
}

const edit = { isEdit: true, scenarioId: 'custom_report' };
const dirty = { hasConfigChanged: () => true };

test('step bar: one prompt, explicit discard only, failed save stays, obsolete callbacks cannot navigate', async t => {
  const w = setup(t, 'index', edit);
  const saves = [];
  w.setStep({ ...dirty, handleSubmitSave: options => saves.push(options) });
  const change = () => w.steps().onChange(2);
  w.steps().onChange(1);
  change();
  change();
  assert.equal(w.dialogs.length, 1);
  assert.equal(w.dialogs[0].cancelText, '丢弃');
  w.dialogs[0].closeFn();
  assert.equal(w.steps().current, 1);
  change();
  const saving = w.dialogs[1].confirmFn();
  w.dialogs[1].confirmFn();
  assert.equal(saves.length, 1);
  assert.equal(saves[0].action, 'saveOnly');
  saves[0].callback(false);
  await saving;
  assert.equal(w.steps().current, 1);
  assert.equal(w.dirty(), true);
  change();
  saves[0].callback(true);
  w.dialogs[0].cancelFn();
  assert.equal(w.steps().current, 1);
  w.dialogs[2].cancelFn();
  assert.equal(w.steps().current, 2);
});

test('new third-party collection: previous never submits; closing keeps changes and cancel routes with a dirty page', t => {
  const w = setup(t, 'index');
  w.active().props.onHandle('choose', { value: 'bkdata' });
  w.active().props.onNext();
  const prev = w.active().props.onPrev;
  w.setStep({ hasPageChanges: () => true, handleSubmitSave: () => assert.fail('unexpected save') });
  prev();
  assert.equal(w.steps().current, 2);
  w.dialogs[0].closeFn();
  w.active().props.onCancel();
  assert.deepEqual(w.leaves, [true]);
  prev();
  w.dialogs[1].confirmFn();
  assert.equal(w.steps().current, 1);
  prev();
  assert.equal(w.steps().current, 1);
});

test('a closed save prompt and an unmounted wizard ignore late successes', async t => {
  const w = setup(t, 'index', edit);
  let finish;
  w.setStep({ ...dirty, handleSubmitSave: ({ callback }) => { finish = callback; } });
  w.steps().onChange(2);
  const first = w.dialogs[0].confirmFn();
  w.dialogs[0].closeFn();
  finish(true);
  await first;
  assert.equal(w.steps().current, 1);
  w.steps().onChange(2);
  const second = w.dialogs[1].confirmFn();
  w.dispose();
  finish(true);
  await second;
  assert.equal(w.steps().current, 1);
});

test('step bar honors an in-flight submit, then moves once on a successful save without leaving the page', async t => {
  const w = setup(t, 'index', edit);
  let busy = true;
  w.setStep({
    ...dirty, isSubmitting: () => busy,
    handleSubmitSave({ callback }) { callback(true); callback(true); },
  });
  w.steps().onChange(2);
  assert.equal(w.dialogs.length, 0);
  assert.equal(w.steps().current, 1);
  busy = false;
  w.steps().onChange(2);
  await w.dialogs[0].confirmFn();
  assert.equal(w.steps().current, 2);
  assert.deepEqual(w.leaves, []);
});

test('configuration submit protects newer edits during the request, then routes clean on the next save', async t => {
  const entered = Promise.withResolvers();
  const first = Promise.withResolvers();
  const step = setup(t, 'step2-configuration', {
    scenarioId: 'winevent', configData: { collector_config_id: 1, target_nodes: [{}] },
  }, {
    linkConfiguration: { getLinkList: async () => ({ data: [] }) },
    collect: { updateCollection() { entered.resolve(); return first.promise; } },
  });
  step.mounted();
  await vue.nextTick();
  const base = step.card('baseInfo');
  base.ref.r.value = { validate: async () => {} };
  base.props.onChange({ index_set_name: 'a' });
  const saving = step.exposed.handleSubmitSave({ action: 'back' });
  await entered.promise;
  assert.equal(step.exposed.hasConfigChanged(true), true);
  base.props.onChange({ index_set_name: 'b' });
  first.resolve({ result: true });
  await saving;
  assert.deepEqual(step.leaves, []);
  assert.equal(step.exposed.hasConfigChanged(true), true);
  await step.exposed.handleSubmitSave({ action: 'back' });
  assert.deepEqual(step.leaves, [false]);
  base.props.onChange({ index_set_name: 'c' });
  assert.equal(step.exposed.hasConfigChanged(true), true);
});

test('custom report draft survives failed storage save, then successful submission leaves clean and detects later edits', async t => {
  const w = setup(t, 'index', edit);
  const draft = { collector_config_id: 1, storage_cluster_id: 1, description: 'draft' };
  w.setStep(dirty);
  const { onNext, onDetail } = w.active().props;
  onNext(draft);
  onNext(draft);
  onDetail({ description: 'stale' });
  assert.equal(w.steps().current, 2);
  const saves = [];
  const props = w.active().props;
  const storage = setup(t, 'step4-storage', props, {
    collect: { getStorage: async () => ({ data: [] }) },
    custom: { setCustom({ data }) {
      saves.push(data);
      return Promise.resolve({ result: saves.length === 2 });
    } },
  }, (event, data) => props[`on${event[0].toUpperCase()}${event.slice(1)}`](data));
  w.setStep(storage.exposed);
  await storage.mounted();
  assert.equal(w.dirty(), true);
  await storage.exposed.handleSubmitSave();
  assert.equal(saves[0].description, 'draft');
  assert.equal(w.dirty(), true);
  assert.deepEqual(w.leaves, []);
  await storage.exposed.handleSubmitSave();
  assert.deepEqual(w.leaves, [false]);
  assert.equal(w.dirty(), false);
  const input = node => {
    if (node?.props?.value === 7 && node.props.onChange) return node.props;
    if (Array.isArray(node)) return node.map(input).find(Boolean);
    if (node?.children) return input(node.children);
  };
  input(storage.card('storage')).onChange(8);
  assert.equal(w.dirty(), true);
  props.onPrev();
  assert.equal(w.steps().current, 2);
  w.dialogs[0].closeFn();
  assert.equal(w.dirty(), true);
});

test('custom report validates once, saves once, and does not clear changes until a successful result', async t => {
  const request = Promise.withResolvers();
  const entered = Promise.withResolvers();
  const events = [];
  let count = 0;
  const step = setup(t, 'step2-custom-report', edit, {
    collect: { details: async () => ({ data: { collector_config_id: 1 } }) },
    linkConfiguration: { getLinkList: async () => ({ data: [] }) },
    custom: { setCustom() { count++; entered.resolve(); return request.promise; } },
  }, name => events.push([name, step.exposed.hasConfigChanged(true)]));
  step.mounted();
  await vue.nextTick();
  const base = step.card('baseInfo');
  base.ref.r.value = { validate: async () => {} };
  base.props.onChange({ index_set_name: 'draft' });
  const saving = step.exposed.handleSubmitSave({ action: 'back' });
  step.exposed.handleSubmitSave({ action: 'back' });
  await entered.promise;
  assert.equal(count, 1);
  assert.equal(step.exposed.hasConfigChanged(true), true);
  request.resolve({ result: true });
  await saving;
  assert.deepEqual(events.at(-1), ['cancel', false]);
  base.props.onChange({ index_set_name: 'other' });
  assert.equal(step.exposed.hasConfigChanged(true), true);
});

test('third-party save clears the baseline before cancel; ordinary cancel leaves the draft dirty', async t => {
  const state = [];
  const step = setup(t, 'step2-bk-data-collection', { scenarioId: 'bkdata' }, {
    indexSet: { create: async () => ({ result: true }) },
  }, () => state.push(step.exposed.hasPageChanges()));
  step.card('baseInfo').props.onChange({ indexes: [{}] });
  const buttons = step.render().children[1].children;
  buttons.at(-1).props.onClick();
  await buttons[1].props.onClick();
  assert.deepEqual(state, [true, false]);
  assert.equal(step.exposed.hasPageChanges(), false);
});
