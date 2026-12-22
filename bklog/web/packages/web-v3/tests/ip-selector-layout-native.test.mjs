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
import { Teleport } from 'vue';
import { createZIndexManager } from '../src/shared/global/overlay/z-index-manager.js';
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
