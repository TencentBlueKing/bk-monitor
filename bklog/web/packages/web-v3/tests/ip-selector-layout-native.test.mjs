/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { Teleport } from 'vue';
import { createZIndexManager } from '../src/shared/global/overlay/z-index-manager.js';
import { patchIpSelectorVue3 } from '../tools/runtime-warning-patches.mjs';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { createBlock, createRenderer, h, nextTick, openBlock, ref, useAttrs } =
  loadTypeScript(new URL('../src/platform/compat/vue-runtime.mjs', import.meta.url));

test('UI query keeps dialog clicks outside the IP tag and only submits on confirm', () => {
  const component = loadScriptSetup(
    new URL('../src/features/retrieval/workbench/search-bar/components/ip-selector.vue', import.meta.url),
    { useLocale: () => ({ $t: key => key }) },
    { inlineTemplate: true },
  );
  const events = [];
  const props = { bkBizId: 'unit', isShow: true, value: {} };
  const render = component.setup(props, { emit: (...args) => events.push(args) });
  const dialog = () => {
    const portal = render({}, []).children.find(child => child.type === Teleport);
    assert.equal(portal?.props.to, 'body');
    return portal.children[0].props;
  };

  const selected = { host_list: [{}] };
  const first = dialog();
  assert.equal(first['show-dialog'], true);
  first.onChange(selected);
  first['onUpdate:showDialog'](false);
  assert.deepEqual(events, [['update:value', selected], ['change', selected], ['update:isShow', false]]);

  events.length = 0;
  props.value = selected;
  props.isShow = false;
  assert.equal(dialog()['show-dialog'], false);
  props.isShow = true;
  const reopened = dialog();
  assert.equal(reopened['show-dialog'], true);
  assert.equal(reopened.value, selected);
  reopened['onUpdate:showDialog'](false);
  assert.deepEqual(events, [['update:isShow', false]]);
});

test('IP selector Vue3 wrapper allocates pagination layers on demand and keeps host messages and MODE 3', () => {
  const props = { mode: { type: String, default: 'dialog' } };
  const emits = ['change', 'close-dialog'];
  const setup = () => () => null;
  const messages = [];
  const manager = createZIndexManager();
  const initialLayer = manager.getCurrent();
  let receivedOptions = null;

  const factory = loadTypeScript(new URL('../src/features/collection/ip-selector/bk-ip-selector-vue3.ts', import.meta.url), {
    '@/shared/global/overlay': {
      allocateOverlayZIndex(layer) {
        assert.equal(layer, 'DROPDOWN');
        return manager.nextLayerZIndex(layer);
      },
    },
    '@/shared/lib/message': { showMessage: message => messages.push(message) },
    '@blueking/ip-selector-vue3/dist/index.js': options => {
      receivedOptions = options;
      return {
        __name: 'entry',
        props,
        emits,
        setup,
      };
    },
  }).default;

  const options = { version: '3', serviceConfigError: false };
  const component = factory(options);

  const { messageHandler, paginationZIndex, ...receivedConfig } = receivedOptions;
  assert.deepEqual(receivedConfig, options);
  assert.equal(manager.getCurrent(), initialLayer);
  const dialog = manager.nextLayerZIndex('DIALOG');
  assert.ok(paginationZIndex() > dialog);
  const nestedDialog = manager.nextLayerZIndex('DIALOG');
  assert.ok(paginationZIndex() > nestedDialog);
  const feedback = { message: 'Copied', theme: 'success', delay: 3000 };
  messageHandler(feedback);
  assert.deepEqual(messages, [feedback]);
  assert.equal(component.name, 'bk-ip-selector');
  assert.equal(component.props, props);
  assert.equal(component.emits, emits);
  assert.equal(component.setup, setup);
  assert.deepEqual(component.compatConfig, { MODE: 3 });
});

const renderer = createRenderer({
  createElement: () => ({}),
  createText: () => ({}),
  createComment: () => ({}),
  insert: (node, parent) => { node.parent = parent; },
  remove: node => { node.parent = null; },
  parentNode: node => node.parent,
  nextSibling: () => null,
  patchProp() {},
  setText() {},
  setElementText() {},
});

test('host keeps undeclared slot listeners on an SDK child without a local compat override', () => {
  const calls = [];
  const keys = ['onClear', 'onChange', 'onSyncDataDetail', 'onOutputFieldChange'];
  const listeners = Object.fromEntries(keys.map(key => [key, payload => calls.push([key, payload])]));
  const observed = [];
  const PreviewContent = {
    props: { field: String },
    emits: ['clear', 'change', 'syncDataDetail', 'outputFieldChange'],
    setup(props, { emit }) {
      for (const event of ['clear', 'change', 'syncDataDetail', 'outputFieldChange']) emit(event, props.field);
      return () => h('div');
    },
  };
  // The SDK marks its public entry MODE 3, but its private preview does not
  // inherit that setting. Its listeners must survive useAttrs() forwarding.
  const Receiver = {
    inheritAttrs: false,
    props: { field: String },
    setup(props) {
      const attrs = useAttrs();
      return () => h(PreviewContent, { field: props.field, ...attrs });
    },
  };
  const SlotContainer = { compatConfig: { MODE: 3 }, setup: (_, { slots }) => () => slots.default()[0] };
  const app = renderer.createApp({
    render: () => h(SlotContainer, null, {
      default: () => {
        openBlock();
        const vnode = createBlock(Receiver, { field: 'label', ...listeners });
        observed.push(...keys.map(key => vnode.props[key]));
        return vnode;
      },
    }),
  });
  app.mount({});
  assert.deepEqual(observed, keys.map(key => listeners[key]));
  assert.deepEqual(calls, keys.map(key => [key, 'label']));
  app.unmount();
});

test('host passes default and named Vue 3 models without rewriting props or listeners', async () => {
  const value = ref('initial');
  const visible = ref(true);
  let update;
  const observations = [];
  const Child = {
    props: ['modelValue', 'visible'],
    emits: ['update:modelValue', 'update:visible'],
    setup(props, { emit, attrs }) {
      update = () => {
        emit('update:modelValue', 'updated');
        emit('update:visible', false);
      };
      return () => {
        observations.push([props.modelValue, props.visible, Object.keys(attrs)]);
        return h('div');
      };
    },
  };
  const app = renderer.createApp({
    render: () => h(Child, {
      modelValue: value.value,
      'onUpdate:modelValue': next => { value.value = next; },
      visible: visible.value,
      'onUpdate:visible': next => { visible.value = next; },
    }),
  });
  app.mount({});
  update();
  await nextTick();
  assert.deepEqual(observations, [['initial', true, []], ['updated', false, []]]);
  app.unmount();
});

test('V3 and V2 LogIpSelector fetchConfig return all CMDB URLs with normalized rootUrl', async () => {
  const passthroughDecorator = () => target => target;
  const noopComponent = () => ({ name: 'stub-ip-selector' });
  const v3Module = loadTypeScript(
    new URL('../src/features/collection/ip-selector/log-ip-selector.tsx', import.meta.url),
    {
      '@/app/state/domains/application-store': { useApplicationStore: () => ({ bkBizId: 100, spaceUid: 'space_100' }) },
      '@/app/state/domains/globals-store': { useGlobalsStore: () => ({ globalsData: {} }) },
      '@/platform/services': {
        ServicesInstance: {
          ipChooser: {
            globalConfig: async () => ({ data: { CC_ROOT_URL: 'https://cmdb.example.com/' } }),
          },
        },
      },
      'vue-property-decorator': { Component: passthroughDecorator, Prop: passthroughDecorator },
      'vue-tsx-support': { Component: class {} },
      './bk-ip-selector-vue3': { __esModule: true, default: noopComponent },
      './ip-selector-nodes': { toSelectorNode: () => [], toTransformNode: () => [] },
      vue: { h },
    },
    { experimentalDecorators: true },
  );

  const v3Config = await v3Module.default.prototype.fetchConfig.call({});
  assert.deepEqual(v3Config, {
    bk_cmdb_dynamic_group_url: 'https://cmdb.example.com/#/business/100/custom-query',
    bk_cmdb_static_topo_url: 'https://cmdb.example.com/#/business/100/index',
    bk_cmdb_service_template_url: 'https://cmdb.example.com/#/business/100/service/template',
    bk_cmdb_set_template_url: 'https://cmdb.example.com/#/business/100/set/template',
  });

  const v2Module = loadTypeScript(
    new URL('../../web-v2/src/components/log-ip-selector/log-ip-selector.tsx', import.meta.url),
    {
      'vue-property-decorator': { Component: target => target, Prop: passthroughDecorator },
      'vue-tsx-support': { Component: class {} },
      '@blueking/ip-selector/dist/index.esm': { __esModule: true, default: noopComponent },
      '../../api': {
        __esModule: true,
        default: {
          request: async key => {
            assert.equal(key, 'ipChooser/globalConfig');
            return { data: { CC_ROOT_URL: 'https://cmdb.example.com/' } };
          },
        },
      },
    },
    { experimentalDecorators: true, jsx: 2 },
  );

  const v2Config = await v2Module.default.prototype.fetchConfig.call({
    $store: { state: { bkBizId: 100 } },
  });
  assert.deepEqual(v2Config, v3Config);
});

test('V3 static topo patch hides zero-host nodes while preserving keyword descendant display', () => {
  const require = createRequire(import.meta.url);
  const sdkPath = require.resolve('@blueking/ip-selector-vue3/dist/index.js');
  const rawSource = readFileSync(sdkPath, 'utf8');
  const patchedSource = patchIpSelectorVue3(rawSource);
  assert.notEqual(patchedSource, rawSource, 'patchIpSelectorVue3 must transform the SDK tree filter');

  const match = patchedSource.match(/function a\(e,t\)\{var n=t\.filterKey[\s\S]*?return c\.forEach[\s\S]*?\}\),a\}/);
  assert.ok(match, 'patched SDK must keep the tree filter function');

  const flatten = roots => {
    const out = [];
    const walk = list => list.forEach(node => {
      out.push(node);
      if (node.children.length) walk(node.children);
    });
    walk(roots);
    return out;
  };
  const runFilter = new Function('o', `${match[0]}; return a;`)(flatten);

  const createNode = (id, name, count, parent = null) => ({
    id,
    name,
    parent,
    parents: parent ? [...parent.parents, parent] : [],
    data: { payload: { count } },
    children: [],
  });

  const bizA = createNode('#biz#1', 'biz-a', 10);
  const idlePool = createNode('#set#1', 'idle-pool', 6, bizA);
  const recycle = createNode('#module#1', 'recycle', 4, idlePool);
  const fault = createNode('#module#2', 'fault', 0, idlePool);
  idlePool.children = [recycle, fault];
  const emptySet = createNode('#set#2', 'empty-set', 0, bizA);
  bizA.children = [idlePool, emptySet];

  const bizB = createNode('#biz#2', 'biz-b', 0);
  const bizBEmpty = createNode('#set#3', 'biz-b-empty', 0, bizB);
  bizB.children = [bizBEmpty];

  const makeFilterMethod = filterWithCount => (keyword, node) => {
    const key = keyword.slice(1);
    const nameOk = new RegExp(key, 'i').test(node.name);
    const countOk = node.parents.length > 0
      ? !node.parents.some(parent => filterWithCount[parent.id]) || node.data.payload.count > 0
      : true;
    return nameOk && countOk;
  };

  // Hide empty ON + empty search: zero-host nodes under bizA are hidden, root stays visible, bizB unaffected.
  const hideOnly = runFilter([bizA, bizB], {
    filterKey: '#',
    filterMethod: makeFilterMethod({ '#biz#1': true }),
    displayMatchedNodeDescendants: true,
  });
  assert.deepEqual([...hideOnly].map(node => node.name).sort(), ['biz-a', 'biz-b', 'biz-b-empty', 'idle-pool', 'recycle']);

  // Hide empty ON + keyword matching parent: non-empty descendants stay visible, zero-host child stays hidden.
  const hideAndSearch = runFilter([bizA], {
    filterKey: '#idle-pool',
    filterMethod: makeFilterMethod({ '#biz#1': true }),
    displayMatchedNodeDescendants: true,
  });
  assert.deepEqual([...hideAndSearch].map(node => node.name).sort(), ['biz-a', 'idle-pool', 'recycle']);

  // Hide empty OFF + keyword matching parent: original display-matched-node-descendants behavior is preserved.
  const searchOnly = runFilter([bizA], {
    filterKey: '#idle-pool',
    filterMethod: makeFilterMethod({}),
    displayMatchedNodeDescendants: true,
  });
  assert.deepEqual([...searchOnly].map(node => node.name).sort(), ['biz-a', 'fault', 'idle-pool', 'recycle']);

  // Hide empty ON + keyword matching a zero-host node: hidden completely.
  const searchEmptyNode = runFilter([bizA], {
    filterKey: '#fault',
    filterMethod: makeFilterMethod({ '#biz#1': true }),
    displayMatchedNodeDescendants: true,
  });
  assert.deepEqual([...searchEmptyNode], []);

  // All children empty: root remains visible so the user can toggle back.
  const allEmptyBiz = runFilter([bizB], {
    filterKey: '#',
    filterMethod: makeFilterMethod({ '#biz#2': true }),
    displayMatchedNodeDescendants: true,
  });
  assert.deepEqual([...allEmptyBiz].map(node => node.name), ['biz-b']);
});

test('V2 webpack loader disables display-matched-node-descendants while hiding empty nodes', () => {
  const require = createRequire(import.meta.url);
  const { patchIpSelectorSource } = require('../../web-v2/webpack/patch-ip-selector-loader.js');
  const sample = 'attrs: { data: _setup.rendertopoTreeData, "display-matched-node-descendants": "", "expand-on-click": false }';
  const patched = patchIpSelectorSource(sample);
  assert.notEqual(patched, sample);

  const evalAttr = new Function('_setup', `return ({ ${patched} }).attrs["display-matched-node-descendants"];`);
  assert.equal(evalAttr({ filterKey: '', filterWithCountMap: {} }), false);
  assert.equal(evalAttr({ filterKey: '', filterWithCountMap: { '#biz#1': true } }), false);
  assert.equal(evalAttr({ filterKey: 'idle', filterWithCountMap: { '#biz#1': true } }), false);
  assert.equal(evalAttr({ filterKey: 'idle', filterWithCountMap: {} }), true);
  assert.equal(evalAttr({ filterKey: 'idle', filterWithCountMap: { '#biz#1': false } }), true);
});
