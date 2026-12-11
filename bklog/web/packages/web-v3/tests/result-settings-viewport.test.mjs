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

test('one observer updates visible rows and merges settings for rows returning to view', async t => {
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

  assert.equal(observers.length, 1);
  const [observer] = observers;
  assert.deepEqual([...observer.targets], [top, bottom]);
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
  assert.deepEqual(topSnapshots, [first, second, last]);
  viewport.dispose();
  assert.equal(observer.disconnected, true);
  settings.value = first;
  await nextTick();
  assert.equal(bottomSnapshots.at(-1), last);
});
