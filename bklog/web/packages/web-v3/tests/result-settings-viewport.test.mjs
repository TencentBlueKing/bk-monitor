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
import { nextTick, shallowRef } from 'vue';

import { loadTypeScript } from './helpers/load-typescript.mjs';

const { useResultSettingsViewport } = loadTypeScript(new URL(
  '../src/features/retrieval/workbench/search-result-panel/log-result/use-result-settings-viewport.ts',
  import.meta.url,
));

test('shared viewport and buffer observers merge settings for rows returning to view', async t => {
  const original = globalThis.IntersectionObserver;
  const observers = [];
  globalThis.IntersectionObserver = class {
    targets = new Set();
    queued = [];
    disconnected = false;
    constructor(callback) {
      this.callback = callback;
      observers.push(this);
    }
    observe(target) { this.targets.add(target); }
    unobserve(target) { this.targets.delete(target); }
    disconnect() { this.disconnected = true; }
    takeRecords() { return this.queued.splice(0); }
    report(...entries) { this.callback(entries); }
  };
  t.after(() => { globalThis.IntersectionObserver = original; });

  const first = { expandLongFields: false, parseJson: true, jsonDepth: 1, formatDate: true };
  const settings = shallowRef(first);
  const viewport = useResultSettingsViewport(settings);
  t.after(() => viewport.dispose());
  const top = {};
  const bottom = {};
  const topSnapshots = [];
  const bottomSnapshots = [];
  const unobserveTop = viewport.observe(top, snapshot => topSnapshots.push(snapshot));
  viewport.observe(bottom, snapshot => bottomSnapshots.push(snapshot));

  assert.equal(observers.length, 2);
  const [observer, buffer] = observers;
  assert.deepEqual([...observer.targets], [top, bottom]);
  assert.deepEqual([...buffer.targets], [top, bottom]);
  const entry = (target, isIntersecting) => ({ target, isIntersecting });
  observer.report(entry(top, true));

  const second = { ...first, parseJson: false, expandLongFields: true };
  settings.value = second;
  await nextTick();
  assert.deepEqual(topSnapshots, [first, second]);
  assert.deepEqual(bottomSnapshots, []);

  observer.queued.push(entry(top, false), entry(bottom, true));
  const third = { ...second, formatDate: false };
  settings.value = third;
  await nextTick();
  assert.deepEqual(topSnapshots, [first, second]);
  assert.deepEqual(bottomSnapshots, [third]);

  const last = { ...third, parseJson: true, jsonDepth: 3 };
  settings.value = last;
  await nextTick();
  observer.report(entry(top, true), entry(top, false), entry(top, true));
  assert.deepEqual(topSnapshots, [first, second, last]);
  assert.equal(bottomSnapshots.at(-1), last);

  unobserveTop();
  observer.report(entry(top, true));
  assert.equal(observer.targets.has(top), false);
  assert.equal(buffer.targets.has(top), false);
  assert.deepEqual(topSnapshots, [first, second, last]);
  viewport.dispose();
  assert.equal(observer.disconnected, true);
  assert.equal(buffer.disconnected, true);
  settings.value = first;
  await nextTick();
  assert.equal(bottomSnapshots.at(-1), last);
});

test('visible tasks preempt buffered work, yield across frames and resume without replaying completed tasks', t => {
  const frames = new Map();
  const observers = [];
  let time = 0;
  let id = 0;
  const override = (key, value) => {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    });
  };
  override('performance', { now: () => time });
  override('requestAnimationFrame', fn => { frames.set(++id, fn); return id; });
  override('cancelAnimationFrame', key => frames.delete(key));
  override('IntersectionObserver', class {
    constructor(report) {
      observers.push((target, isIntersecting) => report([{ target, isIntersecting }]));
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  });
  const viewport = useResultSettingsViewport(shallowRef({ jsonDepth: 4 }));
  const [visible, near] = observers;
  const tick = () => {
    assert.equal(frames.size, 1);
    const [key, fn] = frames.entries().next().value;
    frames.delete(key);
    fn();
  };
  const top = {};
  const bottom = {};
  const a = viewport.createQueue();
  const b = viewport.createQueue();
  const output = [];
  viewport.observe(top, () => {}, a);
  const stopBottom = viewport.observe(bottom, () => {}, b);
  const leaf = () => output.push('leaf');
  b.add(leaf);
  b.add(leaf);
  assert.equal(frames.size, 0);
  near(bottom, true);
  visible(top, true);
  a.add(() => { output.push('tree'); time += 10; });
  a.add(() => output.push('next'));
  tick();
  assert.deepEqual(output, ['tree']);
  visible(top, false);
  tick();
  assert.deepEqual(output, ['tree', 'leaf']);
  assert.equal(frames.size, 0);
  visible(top, true);
  b.add(leaf);
  stopBottom();
  tick();
  assert.deepEqual(output, ['tree', 'leaf', 'next']);
  a.add(leaf);
  a.delete(leaf);
  tick();
  assert.equal(output.length, 3);
  a.add(leaf);
  viewport.dispose();
  assert.equal(frames.size, 0);
});

test('fast direction changes prioritize the new leading rows and postpone details until scrolling settles', t => {
  const frames = [];
  const original = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = callback => frames.push(callback);
  t.after(() => {
    if (original) globalThis.requestAnimationFrame = original;
    else delete globalThis.requestAnimationFrame;
  });
  const viewport = useResultSettingsViewport(shallowRef({ parseJson: true, jsonDepth: 4 }));
  const left = viewport.createQueue();
  const right = viewport.createQueue();
  const output = [];
  left.update(false, true, false, true);
  right.update(false, true, true, true);
  left.addDetail(() => output.push('segments'));
  left.add(() => output.push('left'));
  right.add(() => output.push('right'));
  right.update(false, true, false, true);
  left.update(false, true, true, true);
  frames.shift()();
  assert.deepEqual(output, ['left', 'right']);
  assert.equal(frames.length, 0);
  left.update(true, true, true, false);
  frames.shift()();
  assert.deepEqual(output, ['left', 'right', 'segments']);
  viewport.dispose();
});

test('paint only visible columns and cancel pending eviction when a row returns', t => {
  const frames = [];
  const original = globalThis.requestAnimationFrame;
  globalThis.requestAnimationFrame = fn => frames.push(fn);
  t.after(() => {
    if (original) globalThis.requestAnimationFrame = original;
    else delete globalThis.requestAnimationFrame;
  });
  const viewport = useResultSettingsViewport(shallowRef({ parseJson: true }));
  const queue = viewport.createQueue();
  const row = { ownerDocument: { activeElement: null }, contains: () => false };
  let released = 0;
  let painted = false;
  let resumed = 0;
  const unregister = queue.registerCell({
    column: () => 'a',
    paint: value => { painted = value; },
    release: () => released++,
    resume: () => resumed++,
  });
  queue.paint(true, new Set(['a']));
  assert(painted);
  queue.paint(true, new Set(['b']));
  assert(!painted);
  queue.evict(row);
  queue.update(true, true);
  frames.shift()();
  assert.equal(released, 0);
  queue.update(false, false);
  queue.evict(row);
  frames.shift()();
  assert.equal(released, 1);
  queue.update(true, true);
  assert.equal(resumed, 2);
  unregister();
  queue.dispose();
  viewport.dispose();
});

test('JSON view cancels queued leaves when replaced or destroyed, including when Vue cleared the DOM first', t => {
  const { default: JsonView } = loadTypeScript(new URL('../src/shared/global/json-view/index.ts', import.meta.url), {
    '@/shared/lib/util': {},
    '@/features/retrieval/retrieve-helper': {},
    '@/features/retrieval/core/page-highlight': { parseResultMarkedText: plainText => ({ plainText }) },
    '@/features/retrieval/core/marked-json': { isMarkedJsonLike: () => false },
  });
  const queue = new Set();
  queue.addDetail = task => queue.add(task);
  const listeners = new Map();
  const previous = globalThis.document;
  globalThis.document = {
    createElement: () => ({ isConnected: true, classList: { add() {} }, setAttribute() {} }),
  };
  t.after(() => {
    if (previous === undefined) delete globalThis.document;
    else globalThis.document = previous;
  });
  const target = {
    append(node) { this.leaf = node; },
    replaceChildren() { this.leaf = null; },
    addEventListener: (type, fn) => listeners.set(type, fn),
    removeEventListener: (type, fn) => { if (listeners.get(type) === fn) listeners.delete(type); },
    querySelector: () => null,
  };
  const output = [];
  const view = new JsonView(target, { queue, segmentRender: text => output.push(text) });
  view.initClickEvent();
  view.setValue('old');
  view.setValue('current');
  assert.equal(target.leaf.textContent, 'current');
  assert.equal(queue.size, 1);
  const [run] = queue;
  queue.delete(run);
  run();
  assert.deepEqual(output, ['current']);
  view.setValue('late');
  assert.equal(view.releaseNodes(), true);
  assert.equal(target.leaf, null);
  assert.equal(queue.size, 0);
  view.setValue('pending');
  view.destroy();
  assert.equal(queue.size, 0);
  assert.equal(listeners.size, 0);
});

test('rapid JSON node clicks cancel only the previous reset and keep the latest scroll guard', async t => {
  const { default: JsonFormatter } = loadTypeScript(new URL('../src/features/retrieval/core/json-formatter.ts', import.meta.url));
  const tasks = [];
  const previous = globalThis.window;
  globalThis.window = {
    scheduler: {
      postTask(callback, { signal }) {
        return new Promise((resolve, reject) => {
          signal.addEventListener('abort', () => reject(signal.reason));
          tasks.push(() => { callback(); resolve(); });
        });
      },
    },
  };
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  const helper = new JsonFormatter();
  helper.setIsExpandNodeClick(true);
  helper.setIsExpandNodeClick(true);
  await Promise.resolve();
  tasks[0]();
  assert.equal(helper.isExpandNodeClick, true);
  tasks[1]();
  assert.equal(helper.isExpandNodeClick, false);
});

test('four-level rendering shares the initial budget and reads large arrays only up to the requested page', t => {
  let parses = 0;
  let copied;
  const { default: JsonView } = loadTypeScript(new URL('../src/shared/global/json-view/index.ts', import.meta.url), {
    '@/shared/lib/util': { copyMessage: text => { copied = text; } },
    '@/features/retrieval/retrieve-helper': { jsonFormatter: { setIsExpandNodeClick() {} } },
    '@/features/retrieval/core/page-highlight': {
      parseResultMarkedText: value => ({ plainText: String(value), markRanges: [] }),
      highlightPlainTextIntoFragment: () => ({}),
    },
    '@/features/retrieval/core/marked-json': {
      isMarkedJsonLike: text => typeof text === 'string' && text.startsWith('{'),
      parseMarkedJson: (text, parse) => {
        parses++;
        return { isJson: true, value: parse(text) };
      },
      mergePrimitiveMarks() {},
      joinMarkedJsonPath: (path, name) => `${path}.${name}`,
    },
  });
  const previousDocument = globalThis.document;
  const previousWindow = globalThis.window;
  let expandMore;
  const create = () => ({
    isConnected: true,
    classList: { add() {} },
    setAttribute() {},
    append(child) { this.child = child; },
    appendChild() {},
    querySelector: () => null,
    replaceChildren() { this.child = null; },
    remove() {},
    addEventListener(type, handler) { if (type === 'click') expandMore = handler; },
  });
  globalThis.document = { createElement: create, createDocumentFragment: create };
  globalThis.window = { $t: value => value };
  t.after(() => {
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  });
  const queue = new Set();
  queue.addDetail = task => queue.add(task);
  const drain = () => {
    while (queue.size) {
      const [run] = queue;
      queue.delete(run);
      run();
    }
  };
  const output = [];
  const view = new JsonView(create(), { queue, segmentRender: text => output.push(text) });
  let reads = 0;
  const values = new Proxy(Array.from({ length: 501 }, (_, i) => String(i)), {
    get(target, key) {
      if (/^\d+$/.test(String(key))) reads++;
      return target[key];
    },
  });
  view.setValue({ a: { b: { c: values } } }, 4);
  assert.ok(reads > 0 && reads < 60);
  drain();
  assert.equal(reads, 500);
  assert.equal(output.length, 500);
  expandMore({ stopPropagation() {}, preventDefault() {} });
  drain();
  assert.deepEqual(output, Array.from({ length: 501 }, (_, i) => String(i)));
  assert.equal(view.releaseNodes(), false, 'preserve a manually expanded page');

  const nested = { a: '{"b":"x"}' };
  view.setValue(nested, 4);
  drain();
  assert.equal(view.releaseNodes(), true);
  view.setValue(nested, 4);
  drain();
  assert.equal(parses, 1, 'rebuilding the same row must reuse its nested JSON');
  assert.deepEqual(output.slice(-2), ['x', 'x']);
  view.handleTargetElementClick({
    target: {
      classList: { contains: name => name === 'bklog-json-view-copy' },
      closest: () => view.targetEl.child.child,
    },
  });
  assert.equal(copied, JSON.stringify(nested));
  view.setValue({ a: '{"b":"y"}' }, 4);
  drain();
  assert.equal(parses, 2);
  assert.equal(output.at(-1), 'y');
});
