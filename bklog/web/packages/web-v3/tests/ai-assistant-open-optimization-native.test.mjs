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
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software,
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
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = path => new URL('../src/' + path, import.meta.url);

const loadAiComponent = mockSdk =>
  loadTypeScript(
    source('shared/global/ai-assitant/index.tsx'),
    {
      vue: Vue,
      '@blueking/ai-blueking': { default: mockSdk },
      '@/platform/compat/native-sdk-vue': { configureNativeSdkComponent: () => {} },
      '@/shared/lib/util': { random: () => 'abcdef1234' },
      './ai-type': {
        AI_BLUEKING_SHORTCUTS: [
          {
            id: 'log_analysis',
            name: 'log_analysis',
            components: [
              { key: 'index_set_id', required: true, hide: true },
              { key: 'context_count', default: 10, required: true, hide: true },
              { key: 'index', required: true, hide: true },
              { key: 'log', required: true },
            ],
          },
        ],
        AI_BLUEKING_QUERY_STRING: [
          {
            id: 'query_string_generate',
            name: 'query_string_generate',
            components: [{ key: 'description', default: 'stale-desc' }],
          },
        ],
      },
      '@blueking/ai-blueking/dist/vue3/style.css': {},
      './ai-assistant.scss': {},
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  ).default;

test('preloadAiAssitant is idempotent and swallows transient preload errors', async () => {
  const helper = loadTypeScript(source('shared/global/ai-assitant/ai-assitant-helper.ts'), {
    vue: Vue,
    './ai-request': { requestAIResult: async () => ({}) },
  }).default;

  let loads = 0;
  helper.setAiAssitantLoader(async () => {
    loads += 1;
    if (loads === 1) throw new Error('transient network error');
    helper.getAiAssitantInstance().value = { updateOptions: async () => true };
  });

  await helper.preloadAiAssitant();
  assert.equal(loads, 1);
  await helper.preloadAiAssitant();
  assert.equal(loads, 2);
  await helper.preloadAiAssitant();
  assert.equal(loads, 2);
});

test('BklogAiAssitant reuses SDK instance, isolates context, blocks stale clicks, and stabilizes requestOptions', async () => {
  globalThis.window ??= { innerWidth: 1440, innerHeight: 900, AJAX_URL_PREFIX: '/api/v1/' };
  const events = [];
  const requestOptionRefs = [];
  const sessionContents = Vue.ref(['old-message']);
  let showResolvers = [];

  const mockSdk = {
    name: 'MockAIBlueking',
    props: ['requestOptions', 'shortcuts', 'defaultWidth', 'defaultLeft', 'defaultTop', 'defaultHeight', 'title'],
    setup(props, { expose }) {
      const api = {
        sessionContents,
        handleStop: async () => {
          events.push(['stop']);
        },
        handleShow: (...args) => {
          events.push(['show', args]);
          return new Promise(resolve => {
            showResolvers.push(resolve);
          });
        },
        addNewSession: async () => {
          events.push(['addNewSession']);
        },
        handleClose: () => {
          events.push(['close']);
        },
        setCiteText: text => {
          events.push(['cite', text]);
        },
        handleShortcutClick: payload => {
          events.push(['shortcut', payload.shortcut.components.map(c => [c.key, c.default])]);
        },
        updatePositionAndSize: (x, y, w, h) => {
          events.push(['geometry', x, y, w, h]);
        },
      };
      expose(api);
      return () => {
        requestOptionRefs.push(props.requestOptions);
        return null;
      };
    },
  };

  const Component = loadAiComponent(mockSdk);
  const exposed = {};
  const renderFn = Component.setup(
    {},
    {
      expose: obj => Object.assign(exposed, obj),
      emit: () => {},
    },
  );

  // Render twice to verify requestOptions keeps a stable reference.
  const vnode1 = renderFn();
  const child1 = vnode1.children[0];
  requestOptionRefs.push(child1.props.requestOptions);
  const vnode2 = renderFn();
  const child2 = vnode2.children[0];
  requestOptionRefs.push(child2.props.requestOptions);
  assert.strictEqual(requestOptionRefs[0], requestOptionRefs[1]);

  // Attach mock SDK instance directly to the exposed ref.
  let sdkInstance;
  mockSdk.setup(child1.props, { expose: api => (sdkInstance = api) });
  exposed.aiBluekingInstance.value = sdkInstance;

  // Updating options should sync geometry without destroying/recreating the SDK instance.
  await exposed.updateOptions({ defaultWidth: 520, defaultLeft: 100, defaultTop: 40, defaultHeight: 700 }, 'log_analysis');
  assert.deepEqual(events.at(-1), ['geometry', 100, 40, 520, 700]);
  assert.strictEqual(Vue.toRaw(exposed.aiBluekingInstance.value), sdkInstance);

  // Rapid consecutive clicks: rowA and rowB (with index=0 and omitted context_count).
  // Only rowB should emit shortcut, retaining template default context_count=10 so SDK autoSubmit triggers.
  const p1 = exposed.open(true, { index_set_id: '100', index: 3, log: { msg: '<mark>rowA</mark>' } });
  const p2 = exposed.open(true, { index_set_id: '100', index: 0, log: { msg: '<mark>rowB</mark>' } });
  await Vue.nextTick();
  await Promise.resolve();
  await Promise.resolve();
  // Resolve both pending handleShow promises (rowA resolves after rowB).
  while (showResolvers.length) showResolvers.shift()();
  await Promise.all([p1, p2]);

  // Fast-show branch: handleShow must be called without { isTemporary: true } so panel opens immediately.
  const showCalls = events.filter(([type]) => type === 'show');
  assert.ok(showCalls.length >= 1);
  assert.deepEqual(showCalls[0][1], []);

  assert.deepEqual(sessionContents.value, []);
  const shortcuts = events.filter(([type]) => type === 'shortcut');
  assert.equal(shortcuts.length, 1);
  assert.deepEqual(shortcuts[0][1], [
    ['index_set_id', '100'],
    ['context_count', 10],
    ['index', '0'],
    ['log', '{"msg":"rowB"}'],
  ]);
  // Mirror @blueking/ai-blueking autoSubmit check: every required component must have a non-empty default.
  assert.equal(
    shortcuts[0][1].every(([, val]) => val !== undefined && val !== null && val !== ''),
    true,
  );

  // Subsequent open must call addNewSession to isolate context from previous conversation.
  const p3 = exposed.open(true, { index_set_id: '100', index: 1, log: { msg: 'rowC' } });
  await Vue.nextTick();
  await Promise.resolve();
  while (showResolvers.length) showResolvers.shift()();
  await p3;
  assert.ok(events.some(([type]) => type === 'addNewSession'));
});

test('stale handleShow cannot wipe newer session, manual messages trigger addNewSession, and isAutoSubmitting resets on interruption/error/missing-required', async () => {
  globalThis.window ??= { innerWidth: 1440, innerHeight: 900, AJAX_URL_PREFIX: '/api/v1/' };
  const events = [];
  const sessionContents = Vue.ref(['manual-user-message']);
  const showResolvers = [];
  let shouldRejectShow = false;

  const mockSdk = {
    name: 'MockAIBlueking',
    props: ['requestOptions', 'shortcuts', 'extCls'],
    setup(_props, { expose }) {
      const api = {
        sessionContents,
        handleStop: async () => {},
        handleShow: () => {
          if (shouldRejectShow) return Promise.reject(new Error('network down'));
          return new Promise(resolve => showResolvers.push(resolve));
        },
        handleClose: () => {},
        setCiteText: text => events.push(['cite', text]),
        addNewSession: async () => events.push(['addNewSession']),
        handleShortcutClick: payload => events.push(['shortcut', payload.shortcut.id]),
        updatePositionAndSize: () => {},
      };
      expose(api);
      return () => null;
    },
  };

  const Component = loadAiComponent(mockSdk);
  const exposed = {};
  const renderFn = Component.setup({}, { expose: obj => Object.assign(exposed, obj), emit: () => {} });
  let sdkInstance;
  mockSdk.setup({}, { expose: api => (sdkInstance = api) });
  exposed.aiBluekingInstance.value = sdkInstance;

  // 1) Manual message exists before clicking row AI (needsNewSession is initially false).
  // clearTransientState clears sessionContents, yet addNewSession MUST still be called.
  const pManual = exposed.open(true, { index_set_id: '100', index: 0, log: { msg: 'after-manual' } });
  await Vue.nextTick();
  await Promise.resolve();
  showResolvers.shift()();
  await pManual;
  assert.equal(events.filter(([t]) => t === 'addNewSession').length, 1);

  // 2) Out-of-order race: rowA enters handleShow first, then rowB starts and resolves FIRST.
  // When stale rowA resolves later, it must NOT call addNewSession and wipe rowB's session.
  events.length = 0;
  const pA = exposed.open(true, { index_set_id: '100', index: 1, log: { msg: 'rowA' } });
  await Promise.resolve();
  const pB = exposed.open(true, { index_set_id: '100', index: 2, log: { msg: 'rowB' } });
  await Vue.nextTick();
  await Promise.resolve();
  assert.equal(showResolvers.length, 2);
  const [resolveA, resolveB] = showResolvers.splice(0, 2);
  resolveB();
  await pB;
  const addCountAfterB = events.filter(([t]) => t === 'addNewSession').length;
  assert.equal(addCountAfterB, 1);
  resolveA();
  await pA;
  assert.equal(events.filter(([t]) => t === 'addNewSession').length, addCountAfterB);

  // 3) Interruption by setCiteText resets isAutoSubmitting immediately.
  const pInterrupted = exposed.open(true, { index_set_id: '100', index: 3, log: { msg: 'rowC' } });
  await Vue.nextTick();
  assert.match(renderFn().children[0].props.extCls, /is-auto-submitting/);
  exposed.setCiteText('selected text');
  assert.doesNotMatch(renderFn().children[0].props.extCls, /is-auto-submitting/);
  while (showResolvers.length) showResolvers.shift()();
  await pInterrupted;

  // 4) Missing required field resets isAutoSubmitting (SDK renders form instead of streaming).
  const pMissing = exposed.open(true, { index_set_id: '100', index: 4 });
  await Vue.nextTick();
  await Promise.resolve();
  while (showResolvers.length) showResolvers.shift()();
  await pMissing;
  assert.doesNotMatch(renderFn().children[0].props.extCls, /is-auto-submitting/);

  // 5) Non-ignorable handleShow rejection resets isAutoSubmitting.
  shouldRejectShow = true;
  await assert.rejects(() => exposed.open(true, { index_set_id: '100', index: 5, log: { msg: 'err' } }), /network down/);
  assert.doesNotMatch(renderFn().children[0].props.extCls, /is-auto-submitting/);
});
