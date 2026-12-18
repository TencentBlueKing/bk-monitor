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
import { getEventListeners } from 'node:events';
import { test } from 'node:test';
import { effectScope } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const { useDimensionResize } = loadTypeScript(new URL('../src/shared/composables/use-dimension-resize.ts', import.meta.url));
const event = (type, screenX, screenY) => Object.assign(new Event(type), { screenX, screenY });

function setupDrag(t, useResize) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, 'window');
  const scope = effectScope();
  const target = new EventTarget();
  Object.defineProperty(globalThis, 'window', { configurable: true, value: target });
  t.after(() => {
    try {
      scope.stop();
    } finally {
      if (previous) Object.defineProperty(globalThis, 'window', previous);
      else delete globalThis.window;
    }
  });
  return {
    hook: scope.run(useResize),
    scope,
    dispatch: (type, x, y) => target.dispatchEvent(event(type, x, y)),
    assertListeners(count) {
      assert.equal(getEventListeners(target, 'mousemove').length, count, 'mousemove listeners');
      assert.equal(getEventListeners(target, 'mouseup').length, count, 'mouseup listeners');
    },
  };
}

function assertEditorStopped(hook) {
  assert.equal(hook.isChanging.value, false);
  assert.equal(hook.currentScreenX.value, null);
  assert.equal(hook.currentScreenY.value, null);
  assert.equal(hook.currentBoxWidth.value, null);
  assert.equal(hook.currentBoxHeight.value, null);
}

for (const axis of ['dragX', 'dragY']) {
  for (const [delta, size, active] of [
    [-500, 160, false],
    [-140, 160, true],
    [50, 350, true],
    [300, 600, true],
    [500, 600, true],
  ]) {
    test(`editor ${axis} clamps and stops only below the minimum: delta=${delta}`, t => {
      const { hook, scope, dispatch, assertListeners } = setupDrag(t, useDimensionResize);
      const horizontal = axis === 'dragX';
      const expected = horizontal ? [size, 300] : [300, size];
      hook.collectHeight.value = 300;
      hook.collectWidth.value = 300;
      const down = event('mousedown', 100, 200);
      hook.dragBegin(down, axis);
      assert.equal(down.cancelBubble, true);
      assert.equal(hook.isChanging.value, true);
      assertListeners(1);

      dispatch('mousemove', horizontal ? 100 + delta : 90, horizontal ? 190 : 200 + delta);
      assert.deepEqual([hook.collectWidth.value, hook.collectHeight.value], expected);
      assert.equal(hook.currentDragType.value, axis);
      assert.equal(hook.isChanging.value, active);
      if (active) {
        assert.equal(hook.currentBoxWidth.value, 300);
        assert.equal(hook.currentBoxHeight.value, 300);
        assert.equal(hook.currentScreenX.value, horizontal ? 100 : null);
        assert.equal(hook.currentScreenY.value, horizontal ? null : 200);
        assertListeners(1);
      } else {
        assertEditorStopped(hook);
        assertListeners(0);
      }

      dispatch('mouseup', 100, 200);
      assertEditorStopped(hook);
      assertListeners(0);
      dispatch('mousemove', 120, 220);
      assert.deepEqual([hook.collectWidth.value, hook.collectHeight.value], expected);

      hook.dragBegin(event('mousedown', 100, 200), axis);
      assertListeners(1);
      scope.stop();
      assertListeners(0);
      dispatch('mousemove', 80, 180);
      assert.deepEqual([hook.collectWidth.value, hook.collectHeight.value], expected);
    });
  }
}

test('editor defaults to horizontal resizing and explicit stop resets the drag', t => {
  const { hook, assertListeners, dispatch } = setupDrag(t, useDimensionResize);
  assertEditorStopped(hook);
  assert.deepEqual([hook.collectWidth.value, hook.collectHeight.value], [160, 160]);
  hook.dragBegin(event('mousedown', 0, 0));
  dispatch('mousemove', 40, 80);
  hook.dragStop();
  assertEditorStopped(hook);
  assertListeners(0);
  assert.deepEqual([hook.collectWidth.value, hook.collectHeight.value], [200, 160]);
});

test('intro pane expands left, clamps without stopping and notifies charts only on release', t => {
  let chartUpdates = 0;
  const { useIntroResize } = loadTypeScript(new URL('../src/shared/composables/use-intro-resize.ts', import.meta.url), {
    '@/app/state/domains/application-store': {
      useApplicationStore: () => ({ updateChartSize: () => chartUpdates++ }),
    },
  });
  const { hook, scope, dispatch, assertListeners } = setupDrag(t, useIntroResize);
  assert.deepEqual([hook.minIntroWidth.value, hook.introWidth.value, hook.maxIntroWidth.value], [300, 400, 480]);
  hook.maxIntroWidth.value = 720;
  hook.dragBegin(event('mousedown', 100, 100));
  assert.equal(hook.isDraging.value, false);
  assertListeners(1);
  for (const [x, width] of [[-400, 720], [120, 380], [800, 300], [80, 420]]) {
    dispatch('mousemove', x, 100);
    assert.equal(hook.introWidth.value, width);
    assert.equal(hook.currentScreenX.value, 100);
    assert.equal(hook.currentTreeBoxWidth.value, 400);
    assert.equal(hook.isDraging.value, true);
    assert.equal(chartUpdates, 0);
  }
  dispatch('mouseup', 80, 100);
  assert.equal(hook.isDraging.value, false);
  assert.equal(hook.currentScreenX.value, null);
  assert.equal(hook.currentTreeBoxWidth.value, null);
  assert.equal(chartUpdates, 1);
  assertListeners(0);
  dispatch('mousemove', 0, 100);
  dispatch('mouseup', 0, 100);
  assert.equal(hook.introWidth.value, 420);
  assert.equal(chartUpdates, 1);

  hook.dragBegin(event('mousedown', 100, 100));
  assertListeners(1);
  scope.stop();
  assertListeners(0);
  dispatch('mousemove', 0, 100);
  dispatch('mouseup', 0, 100);
  assert.equal(hook.introWidth.value, 420);
  assert.equal(chartUpdates, 1);
});
