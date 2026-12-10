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
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const splitPane = new URL(
  '../src/features/retrieval/workspace/search-result/original-log/standalone-tab/related-log-split-pane.ts',
  import.meta.url,
);

for (const placement of ['bottom', 'top', 'left', 'right']) {
  test(`related resize (${placement}) preserves direction, bounds, collapse and cleanup`, async () => {
    const handlers = new Map();
    let dispose;
    const previousWindow = globalThis.window;
    globalThis.window = {
      addEventListener: (event, fn) => handlers.set(event, fn),
      removeEventListener: event => handlers.delete(event),
    };
    const scope = Vue.effectScope();
    try {
      const { default: component } = loadTypeScript(splitPane, {
        vue: { ...Vue, onBeforeUnmount: fn => { dispose = fn; } },
      });
      const props = Vue.reactive({ placement, initialDivide: 250, min: 42, max: 400 });
      const render = scope.run(() => component.setup(props, {
        slots: { main: () => 'main panel', aside: () => 'related logs' },
      }));
      const asideFirst = placement === 'left' || placement === 'top';
      const aside = () => render().children[asideFirst ? 0 : 1];
      const main = () => render().children[asideFirst ? 1 : 0];
      const trigger = () => aside().children[0];
      const dimension = placement === 'top' || placement === 'bottom' ? 'height' : 'width';
      assert.equal(main().children, 'main panel');
      assert.equal(aside().children[1].children, 'related logs');
      assert.equal(aside().props.style[dimension], '250px');
      assert.equal(trigger().props.class, 'bk-resize-trigger');
      const start = () => trigger().props.onPointerdown({ preventDefault() {}, clientX: 300, clientY: 300 });
      start();
      assert.match(trigger().props.class, /(?:^| )is-dragging(?: |$)/);
      handlers.get('pointermove')({ clientX: 200, clientY: 200 });
      assert.equal(aside().props.style[dimension], asideFirst ? '150px' : '350px');
      handlers.get('pointermove')({ clientX: -1000, clientY: -1000 });
      assert.equal(aside().props.style[dimension], asideFirst ? '42px' : '400px');
      handlers.get('pointerup')();
      assert.equal(trigger().props.class, 'bk-resize-trigger');
      assert.equal(handlers.size, 0);
      props.initialDivide = 42;
      await Vue.nextTick();
      assert.equal(aside().props.style[dimension], '42px');
      props.initialDivide = 250;
      await Vue.nextTick();
      assert.equal(aside().props.style[dimension], '250px');
      start();
      handlers.get('pointercancel')();
      assert.equal(handlers.size, 0);
      start();
      dispose();
      assert.equal(handlers.size, 0);
    } finally {
      scope.stop();
      globalThis.window = previousWindow;
    }
  });
}
