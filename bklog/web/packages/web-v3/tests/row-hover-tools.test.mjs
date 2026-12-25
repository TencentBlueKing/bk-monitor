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
import test from 'node:test';

import { effectScope, nextTick, shallowRef } from 'vue';

import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { default: useRowHoverTools, getHorizontalWheelDelta } = loadTypeScript(
  new URL('../src/features/retrieval/workbench/search-result-panel/log-result/use-row-hover-tools.ts', import.meta.url),
);

class Element extends EventTarget {
  constructor(parent, { index, top = 100, host } = {}) {
    super();
    this.parentNode = parent;
    this.parentElement = parent;
    this.host = host;
    this.ownerDocument = (parent ?? host)?.ownerDocument ?? this;
    this.dataset = index === undefined ? {} : { rowIndex: String(index) };
    this.top = top;
    this.isConnected = true;
  }

  closest() {
    return this.dataset.rowIndex === undefined ? this.parentElement?.closest() ?? null : this;
  }

  contains(node) {
    for (let element = node; element; element = element.parentNode) {
      if (element === this) return true;
    }
    return false;
  }

  matches() {
    return Boolean(this.focusWithin);
  }

  getBoundingClientRect() {
    return { top: this.top, bottom: this.top + 30, left: this.left ?? 0, right: this.right ?? 1000 };
  }

  getRootNode() {
    return this.parentNode?.getRootNode() ?? this;
  }

  fire(type, { target = this, ...data } = {}) {
    const event = Object.assign(new Event(type, { cancelable: true }), data);
    Object.defineProperty(event, 'target', { value: target });
    this.dispatchEvent(event);
    return event;
  }
}

async function setup(t, { shadow = false } = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const document = new Element(null);
  document.defaultView = { innerWidth: 1000 };
  const scrollParent = new Element(document);
  const host = shadow ? new Element(scrollParent) : null;
  const tree = shadow ? new Element(null, { host }) : document;
  const container = new Element(shadow ? tree : scrollParent);
  const box = new Element(container);
  const overlay = new Element(container);
  const first = new Element(box, { index: 0 });
  const second = new Element(box, { index: 1, top: 130 });
  const rows = [
    { key: 'row-a', data: { message: 'A' } },
    { key: 'row-b', data: { message: 'B' } },
  ];
  const scope = effectScope();
  t.after(() => scope.stop());
  const root = shallowRef();
  const rowBox = shallowRef();
  const toolbar = shallowRef(null);
  const enabled = shallowRef(true);
  let hit = first;
  let testedPoint;
  tree.elementFromPoint = (x, y) => {
    testedPoint = { x, y };
    return hit;
  };
  const hover = scope.run(() =>
    useRowHoverTools({ root, rowBox, toolbar, enabled: () => enabled.value, resolveRow: index => rows[index] }),
  );
  root.value = container;
  rowBox.value = box;
  await nextTick();
  const move = (target, x = 200, y = 110, pointerType = 'mouse') =>
    container.fire('pointermove', { target, clientX: x, clientY: y, pointerType });

  return {
    hover,
    move,
    document,
    scrollParent,
    first,
    second,
    container,
    box,
    overlay,
    rows,
    toolbar,
    scope,
    enabled,
    setHit: target => {
      hit = target;
    },
    getTestedPoint: () => testedPoint,
    tick: ms => t.mock.timers.tick(ms),
  };
}

test('keeps the measured toolbar inside both edges of the result pane after horizontal scroll', async t => {
  const f = await setup(t);
  f.box.left = 240;
  f.box.right = 850;
  f.first.left = -400;
  f.first.right = 1600;
  f.move(f.first, 241);
  f.overlay.offsetWidth = 220;
  f.toolbar.value = f.overlay;
  await nextTick();
  assert.equal(f.hover.position.value.left - 110, 248);

  f.box.fire('scroll');
  f.move(f.first, 849);
  f.tick(120);
  assert.equal(f.hover.position.value.left + 110, 842);
  f.move(f.second, 500);
  assert.equal(f.hover.position.value.left, 500);
});

test('clips the result pane to the window and reduces padding when space is tight', async t => {
  const f = await setup(t);
  f.box.left = -100;
  f.box.right = 1200;
  f.move(f.first, 1);
  assert.equal(f.hover.position.value.left, 88);
  f.move(f.second, 999);
  assert.equal(f.hover.position.value.left, 912);
  f.box.left = 300;
  f.box.right = 470;
  f.move(f.first, 301);
  assert.equal(f.hover.position.value.left, 385);
});

test('repositions on pane and toolbar resize without changing the active row or pointer anchor', async t => {
  const f = await setup(t);
  const observed = new Set();
  let resize;
  f.document.defaultView.ResizeObserver = class {
    constructor(callback) { resize = callback; }
    observe(element) { observed.add(element); }
    disconnect() { observed.clear(); }
  };
  f.move(f.first, 350);
  f.toolbar.value = f.overlay;
  await nextTick();
  assert.ok(observed.has(f.box) && observed.has(f.overlay));
  const row = f.hover.getActive();
  f.box.left = 300;
  resize();
  assert.equal(f.hover.position.value.left, 388);
  f.overlay.offsetWidth = 240;
  resize();
  assert.equal(f.hover.position.value.left, 428);
  f.box.left = 100;
  resize();
  assert.equal(f.hover.position.value.left, 350);
  assert.equal(f.hover.getActive(), row);
  f.toolbar.value = null;
  await nextTick();
  assert.equal(observed.size, 0);
});

test('wheel over the toolbar invalidates its actions immediately; momentum settles on the row below the stationary pointer', async t => {
  const f = await setup(t);
  f.move(new Element(f.first));
  const staleActionRow = f.hover.getActive();
  assert.equal(staleActionRow.data, f.rows[0].data);
  f.toolbar.value = f.overlay;

  const wheel = f.container.fire('wheel', { target: f.overlay, clientX: 210, clientY: 112, deltaY: 20 });
  assert.equal(wheel.defaultPrevented, false);
  assert.equal(f.hover.active.value, null);
  assert.equal(f.hover.getActive(), null);
  f.setHit(new Element(f.second));
  f.tick(100);
  f.scrollParent.fire('scroll');
  f.tick(119);
  assert.equal(f.hover.active.value, null);
  f.tick(1);

  assert.deepEqual(f.getTestedPoint(), { x: 210, y: 112 });
  assert.equal(f.hover.getActive().data, f.rows[1].data);
  assert.notEqual(f.hover.getActive(), staleActionRow);
  assert.equal(f.hover.position.value.top, f.second.top);
});

test('horizontal scroll and viewport scroll share the same task and use the latest pointer', async t => {
  const f = await setup(t);
  f.move(f.first);
  f.box.fire('scroll');
  f.move(f.second, 410, 145);
  f.setHit(f.second);
  f.tick(100);
  f.document.fire('scroll');
  f.tick(119);
  assert.equal(f.hover.getActive(), null);
  f.tick(1);
  assert.deepEqual(f.getTestedPoint(), { x: 410, y: 145 });
  assert.equal(f.hover.getActive().index, 1);
});

test('does not reopen on a header, detached row, nested table, or after the pointer leaves', async t => {
  const f = await setup(t);
  const nestedRow = new Element(new Element(f.second), { index: 1 });
  const detached = new Element(f.box, { index: 1 });
  detached.isConnected = false;
  for (const target of [new Element(f.container), nestedRow, detached]) {
    f.move(f.first);
    f.setHit(target);
    f.box.fire('scroll');
    f.tick(120);
    assert.equal(f.hover.getActive(), null);
  }
  f.move(f.first);
  f.box.fire('scroll');
  f.container.fire('pointerleave', { pointerType: 'mouse' });
  f.setHit(f.first);
  f.tick(120);
  assert.equal(f.hover.getActive(), null);
});

test('switches rows without re-anchoring repeated moves and never uses a recycled row action', async t => {
  const f = await setup(t);
  f.move(f.first);
  const original = f.hover.getActive();
  f.move(f.first, 400);
  assert.equal(f.hover.getActive(), original);
  assert.equal(f.hover.position.value.left, 200);

  f.rows[0] = { key: original.key, data: { message: 'replacement' } };
  assert.equal(f.hover.getActive(), null);
  f.hover.refresh();
  assert.equal(f.hover.active.value, null);
  f.move(f.first, 400);
  assert.equal(f.hover.getActive().data, f.rows[0].data);
  f.move(f.second, 500);
  assert.equal(f.hover.getActive().index, 1);
});

test('all tool actions, including the internal Trace action, reject an obsolete toolbar', async t => {
  const f = await setup(t);
  const { methods } = loadScriptSetup(
    new URL('../src/features/retrieval/workbench/components/result-cell-element/operator-tools.vue', import.meta.url),
    {
      mapPiniaState: () => ({}),
      useApplicationStore: () => ({ indexSetFieldConfig: { apm_relation: { is_active: true, extra: {} } } }),
    },
  );
  const actions = [];
  f.move(f.first);
  const old = f.hover.getActive();
  const toolsFor = hovered => ({
    canHandleClick: () => f.hover.getActive() === hovered,
    handleClick: type => actions.push([type, hovered.data.message]),
    isMonitorApm: true,
    getTraceIdFromRowData: () => hovered.data.message,
    handleRelatedTraceClick: ({ traceId }) => actions.push(['trace_id', traceId]),
  });
  const oldTools = toolsFor(old);
  f.scrollParent.fire('scroll');
  f.setHit(f.second);
  for (const type of ['contextLog', 'fullRow', 'trace_id']) methods.handleCheckClick.call(oldTools, type, true);
  assert.deepEqual(actions, []);

  f.tick(120);
  const newTools = toolsFor(f.hover.getActive());
  methods.handleCheckClick.call(oldTools, 'trace_id', true);
  for (const type of ['contextLog', 'fullRow', 'trace_id']) methods.handleCheckClick.call(newTools, type, true);
  assert.deepEqual(actions, [['contextLog', 'B'], ['fullRow', 'B'], ['trace_id', 'B']]);
});

test('crossing the gap into the toolbar keeps the row; leaving and disposing cancel pending work', async t => {
  const f = await setup(t);
  f.move(f.first);
  f.move(f.container);
  f.tick(50);
  f.toolbar.value = f.overlay;
  f.move(new Element(f.overlay));
  f.tick(100);
  assert.equal(f.hover.getActive().index, 0);

  f.container.fire('pointerleave', { pointerType: 'mouse' });
  f.tick(80);
  assert.equal(f.hover.getActive(), null);

  f.move(f.first);
  f.box.fire('scroll');
  f.scope.stop();
  f.tick(200);
  f.move(f.second);
  assert.equal(f.hover.active.value, null);
});

test('works within a shadow root using outer ancestor scroll, but ignores touch hover and unrelated scrollers', async t => {
  const f = await setup(t, { shadow: true });
  f.move(f.first, 200, 110, 'touch');
  assert.equal(f.hover.active.value, null);
  f.move(f.first);
  new Element(f.container).fire('scroll');
  assert.equal(f.hover.getActive().index, 0);

  f.scrollParent.fire('scroll');
  f.setHit(f.second);
  f.tick(120);
  assert.equal(f.hover.getActive().index, 1);
  f.enabled.value = false;
  assert.equal(f.hover.getActive(), null);
  f.hover.refresh();
  assert.equal(f.hover.active.value, null);
});

test('diagonal vertical scrolling and pinch zoom are not taken over by the horizontal scrollbar', () => {
  assert.equal(getHorizontalWheelDelta({ deltaX: 2, deltaY: 40 }), 0);
  assert.equal(getHorizontalWheelDelta({ deltaX: 20, deltaY: 20 }), 0);
  assert.equal(getHorizontalWheelDelta({ deltaX: -40, deltaY: 2 }), -40);
  assert.equal(getHorizontalWheelDelta({ deltaX: 0, deltaY: 40, shiftKey: true }), 40);
  assert.equal(getHorizontalWheelDelta({ deltaX: 40, deltaY: 0, ctrlKey: true }), 0);
});
