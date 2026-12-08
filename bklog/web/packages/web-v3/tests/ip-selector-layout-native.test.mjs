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
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { h, ref } from 'vue';

test('IP selector seeds placeholder rootRef and relocates Vue2 app via Options render ref', () => {
  const rootRef = ref(null);
  const vue2El = { id: 'vue2-root', parentNode: null };
  const app = { $el: vue2El };
  const props = {};
  const events = ['confirm', 'change'];

  const previousDocument = globalThis.document;
  const created = [];
  globalThis.document = {
    createElement: tag => {
      const el = {
        tagName: String(tag).toUpperCase(),
        nodeType: 1,
        attrs: {},
        childNodes: [],
        setAttribute(name, value) {
          this.attrs[name] = value;
        },
        getAttribute(name) {
          return this.attrs[name] ?? null;
        },
        appendChild(child) {
          this.childNodes.push(child);
          child.parentNode = this;
          return child;
        },
      };
      created.push(el);
      return el;
    },
  };

  try {
    const factory = loadTypeScript(new URL('../src/features/collection/ip-selector/bk-ip-selector-vue3.ts', import.meta.url), {
      vue: { h },
      '@blueking/ip-selector/dist/vue3.x': () => ({
        name: 'bk-ip-selector',
        props,
        emits: events,
        render: () => h('div', { role: 'sdk-default' }),
        setup: () => ({ rootRef, app }),
      }),
    }).default;

    const component = factory({});
    assert.equal(component.props, props);
    assert.equal(component.emits, events);
    assert.equal(typeof component.render, 'function');

    const state = component.setup({ mode: 'dialog' }, {});
    assert.equal(typeof state.mountRoot, 'function');
    assert.equal(created.length, 1);
    assert.ok(rootRef.value);
    assert.equal(rootRef.value.getAttribute('data-bk-ip-selector-placeholder'), '');

    const host = document.createElement('div');
    host.nodeType = 1;

    for (const showDialog of [false, true]) {
      const dialog = component.render.call({
        mode: 'dialog',
        showDialog,
        mountRoot: state.mountRoot,
        hostMode: state.hostMode,
      });
      assert.equal(dialog.props.style.height, 'auto');
      assert.equal(dialog.props.role, 'bk-ip-selector');
      assert.equal(dialog.ref?.r || dialog.ref, state.mountRoot);
    }

    state.mountRoot(host);
    assert.equal(vue2El.parentNode, host);
    assert.ok(host.childNodes.includes(vue2El));

    const section = component.render.call({
      mode: 'section',
      mountRoot: state.mountRoot,
      hostMode: () => 'section',
    });
    assert.equal(section.props.style.height, 'inherit');
  } finally {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});
