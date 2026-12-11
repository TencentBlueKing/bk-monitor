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

import assert from 'node:assert/strict';
import test from 'node:test';

import { loadTypeScript } from './helpers/load-typescript.mjs';

test('hover popup cancels pending cells and removes the mounted popup when leaving or unmounting', t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const roots = new Set();
  let explicitLayerAllocations = 0;
  const originalDocument = Object.getOwnPropertyDescriptor(globalThis, 'document');
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const document = Object.assign(new EventTarget(), {
    body: { appendChild: root => roots.add(root) },
    createElement: () => {
      const root = { remove: () => roots.delete(root) };
      return root;
    },
  });
  Object.defineProperty(globalThis, 'document', { configurable: true, value: document });
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    value: { __bk_zIndex_manager: { nextZIndex: () => ++explicitLayerAllocations } },
  });
  t.after(() => {
    if (originalDocument) Object.defineProperty(globalThis, 'document', originalDocument);
    else delete globalThis.document;
    if (originalWindow) Object.defineProperty(globalThis, 'window', originalWindow);
    else delete globalThis.window;
  });
  const { bindHoverPopup, refreshHoverPopup, unbindHoverPopup } = loadTypeScript(
    new URL('../src/shared/directives/log-popup.ts', import.meta.url),
    { vue: { h: (type, props) => ({ type, props }), render: (node, root) => { root.node = node; } },
      'tdesign-vue-next': { Popup: 'Popup' } },
  );
  const cell = textContent => Object.assign(new EventTarget(), {
    isConnected: true,
    ownerDocument: document,
    scrollWidth: 200,
    clientWidth: 40,
    scrollHeight: 20,
    clientHeight: 20,
    textContent,
    setAttribute() {},
    removeAttribute() {},
  });
  const first = cell('Synthetic first cell');
  const second = cell('Synthetic second cell');
  const binding = { value: { delay: [100, 500] } };
  bindHoverPopup(first, binding, true);
  bindHoverPopup(second, binding, true);

  first.dispatchEvent(new Event('mouseenter'));
  first.dispatchEvent(new Event('mouseleave'));
  t.mock.timers.tick(100);
  assert.equal(roots.size, 0);

  first.dispatchEvent(new Event('mouseenter'));
  t.mock.timers.tick(50);
  second.dispatchEvent(new Event('mouseenter'));
  t.mock.timers.tick(50);
  assert.equal(roots.size, 0);
  t.mock.timers.tick(50);
  assert.equal(roots.size, 1);
  const [root] = roots;
  assert.equal(root.node.props.content, second.textContent);

  refreshHoverPopup(second, { value: { content: 'Updated synthetic cell' } }, true);
  assert.equal(roots.size, 1);
  assert.equal(root.node.props.content, 'Updated synthetic cell');
  assert.equal(root.node.props.zIndex, undefined);
  assert.equal(explicitLayerAllocations, 0);

  second.dispatchEvent(new Event('mouseleave'));
  assert.equal(root.node, null);
  assert.equal(roots.size, 0);

  first.dispatchEvent(new Event('mouseenter'));
  document.dispatchEvent(new Event('scroll'));
  t.mock.timers.tick(100);
  assert.equal(roots.size, 0);

  first.dispatchEvent(new Event('mouseenter'));
  t.mock.timers.tick(100);
  assert.equal(roots.size, 1);
  document.dispatchEvent(new Event('scroll'));
  assert.equal(roots.size, 0);

  first.dispatchEvent(new Event('mouseenter'));
  t.mock.timers.tick(100);
  assert.equal(roots.size, 1);
  unbindHoverPopup(first);
  assert.equal(roots.size, 0);

  second.dispatchEvent(new Event('mouseenter'));
  unbindHoverPopup(second);
  t.mock.timers.tick(100);
  assert.equal(roots.size, 0);

  const multiline = Object.assign(cell('Synthetic line'), {
    scrollWidth: 40,
    children: [{ scrollWidth: 200, clientWidth: 40, scrollHeight: 20, clientHeight: 20 }],
  });
  const multilineBinding = { value: { delay: 100, checkChildOverflow: true, content: 'Expand sample' } };
  bindHoverPopup(multiline, multilineBinding, true);
  multiline.dispatchEvent(new Event('mouseenter'));
  t.mock.timers.tick(100);
  assert.equal(roots.size, 1);
  assert.equal([...roots][0].node.props.content, 'Expand sample');

  const expanded = { value: { ...multilineBinding.value, disabled: true } };
  refreshHoverPopup(multiline, expanded, true);
  assert.equal(roots.size, 0);

  refreshHoverPopup(multiline, multilineBinding, true);
  multiline.dispatchEvent(new Event('mouseenter'));
  refreshHoverPopup(multiline, expanded, true);
  refreshHoverPopup(multiline, multilineBinding, true);
  t.mock.timers.tick(100);
  assert.equal(roots.size, 0);
  unbindHoverPopup(multiline);
});
