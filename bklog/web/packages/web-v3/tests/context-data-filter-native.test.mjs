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
import ts from 'typescript';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const file = new URL(
  '../src/features/retrieval/workspace/search-result/original-log/components/data-filter/index.tsx',
  import.meta.url
);
const paletteSource = readFileSync(new URL('../src/shared/lib/util.js', import.meta.url), 'utf8').match(
  /export const contextHighlightColor = (\[[\s\S]*?\n\]);/
)[1];
const palette = new Function('return ' + paletteSource)();
function setup(realTime = false) {
  const events = [],
    disposers = [];
  const component = loadTypeScript(
    file,
    {
      vue: { ...Vue, onBeforeUnmount: (fn) => disposers.push(fn) },
      'tdesign-vue-next': {
        Checkbox: 'native-checkbox',
        Select: 'native-select',
        Button: 'native-button',
        TagInput: 'native-tag-input',
        Tag: 'native-tag',
        InputNumber: 'native-number',
      },
      '@/shared/lib/util': {
        contextHighlightColor: palette,
        deepClone: (value) => JSON.parse(JSON.stringify(value)),
      },
      '@/shared/composables/use-locale': () => ({ t: (key) => key }),
      lodash: { cloneDeep: structuredClone },
      '@/shared/global/overlay/index': {
        createRawTippyOverlay: () => {
          throw Error('POPOVER_REQUIRES_BROWSER');
        },
      },
      './fields-config/index': { default: 'fields-config' },
      './highlight-control/index': { default: 'highlight-control' },
      './index.scss': {},
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' }
  ).default;
  const scope = Vue.effectScope();
  let exposed;
  const render = scope.run(() =>
    component.setup(
      { isRealTime: realTime },
      {
        emit: (...args) => events.push(JSON.parse(JSON.stringify(args))),
        expose: (value) => {
          exposed = value;
        },
      }
    )
  );
  const flatten = (node) =>
    Array.isArray(node)
      ? node.flatMap(flatten)
      : node && typeof node === 'object'
      ? [node, ...flatten(node.children)]
      : [];
  const nodes = () => flatten(render());
  const control = (cls) => {
    const matches = nodes().filter((n) => n.props?.class === cls);
    assert.equal(matches.length, 1, cls);
    return matches[0];
  };
  return {
    events,
    control,
    nodes,
    exposed,
    close: () => {
      for (const fn of disposers) fn();
      scope.stop();
    },
  };
}
async function run(fn, realTime = false) {
  const h = setup(realTime);
  try {
    await fn(h);
  } finally {
    h.close();
  }
}
function enter(node, value) {
  node.props.onChange([...node.props.value, value], { trigger: 'enter', item: value });
}
function paste(node, value) {
  let prevented = 0;
  node.props.onPaste({ pasteValue: value, e: { preventDefault: () => prevented++ } });
  assert.equal(prevented, 1);
}
const lastEvent = (h, key) => h.events.filter((e) => e[0] === 'handle-filter' && e[1] === key).at(-1);

test('context-filter-paste-preserves-source-phrase-and-deduplication', () =>
  run((h) => {
    paste(h.control('filter-key-input'), '  failed to parse\ncontext  ');
    assert.deepEqual(h.control('filter-key-input').props.value, ['failed to parse\ncontext']);
    assert.deepEqual(lastEvent(h, 'filterKey'), ['handle-filter', 'filterKey', ['failed to parse\ncontext']]);
    const before = h.events.length;
    paste(h.control('filter-key-input'), 'failed to parse\ncontext');
    assert.equal(h.events.length, before);
  }));
test('context-filter-enter-rejects-duplicate-without-changing-source-payload', () =>
  run((h) => {
    enter(h.control('filter-key-input'), 'error');
    enter(h.control('filter-key-input'), 'error');
    assert.deepEqual(h.control('filter-key-input').props.value, ['error']);
    assert.deepEqual(lastEvent(h, 'filterKey'), ['handle-filter', 'filterKey', ['error']]);
  }));
test('context-highlight-paste-limit-and-existing-color-retention', () =>
  run((h) => {
    for (const key of ['a', 'b', 'c', 'd', 'e', 'f']) paste(h.control('highlight-tag-input'), key);
    const input = h.control('highlight-tag-input');
    assert.equal(input.props.max, 5);
    assert.deepEqual(input.props.value, ['a', 'b', 'c', 'd', 'e']);
    const before = lastEvent(h, 'highlightList')[2];
    assert.deepEqual(
      before.map((v) => v.colorIndex),
      [0, 1, 2, 3, 4]
    );
    input.props.onChange(['a', 'c', 'd', 'e'], { trigger: 'tag-remove', item: 'b' });
    paste(h.control('highlight-tag-input'), 'replacement');
    const after = lastEvent(h, 'highlightList')[2];
    assert.deepEqual(
      after.slice(0, 4).map((v) => v.colorIndex),
      [0, 2, 3, 4]
    );
    assert.equal(after[4].colorIndex, 1);
  }));
test('context-highlight-native-tag-color-and-removal-use-public-contract', () =>
  run((h) => {
    paste(h.control('highlight-tag-input'), 'alpha');
    const input = h.control('highlight-tag-input');
    let removed;
    const tags = input.props.valueDisplay(null, {
      value: ['alpha'],
      onClose: (index) => {
        removed = index;
      },
    });
    assert.equal(tags[0].props.style.backgroundColor, palette[0].light);
    assert.equal(tags[0].props.closable, true);
    tags[0].props.onClose();
    assert.equal(removed, 0);
    input.props.onChange([], { trigger: 'clear' });
    assert.deepEqual(lastEvent(h, 'highlightList')[2], []);
  }));
test('context-source-empty-paste-is-preserved-not-silently-normalized', () =>
  run((h) => {
    paste(h.control('filter-key-input'), '   ');
    assert.deepEqual(lastEvent(h, 'filterKey')[2], ['']);
  }));
test('context-native-interval-range-clear-and-disabled-interval-payload', () =>
  run(async (h) => {
    let numbers = h.nodes().filter((n) => n.type === 'native-number');
    assert.equal(numbers.length, 2);
    for (const n of numbers) {
      assert.equal(n.props.min, 0);
      assert.equal(n.props.max, 100);
      assert.equal(n.props.theme, 'normal');
    }
    numbers[0].props.onChange('12');
    await Vue.nextTick();
    assert.deepEqual(lastEvent(h, 'interval')[2], { prev: 12, next: 0 });
    const checkboxes = h.nodes().filter((n) => n.type === 'native-checkbox');
    checkboxes[1].props.onChange(false);
    assert.deepEqual(lastEvent(h, 'interval')[2], { prev: 0, next: 0 });
    numbers[1].props.onChange('7');
    await Vue.nextTick();
    assert.deepEqual(lastEvent(h, 'interval')[2], { prev: 0, next: 0 });
    h.nodes()
      .filter((n) => n.type === 'native-checkbox')[1]
      .props.onChange(true);
    assert.deepEqual(lastEvent(h, 'interval')[2], { prev: 12, next: 7 });
    h.nodes()
      .filter((n) => n.type === 'native-number')[0]
      .props.onChange('');
    await Vue.nextTick();
    assert.equal(lastEvent(h, 'interval')[2].prev, 0);
  }));
test('context-filter-mode-preserves-state-and-hides-interval-controls', () =>
  run((h) => {
    h.control('filter-select-main').props.onChange('uninclude');
    assert.equal(h.nodes().filter((n) => n.type === 'native-number').length, 0);
    assert.deepEqual(lastEvent(h, 'filterType'), ['handle-filter', 'filterType', 'uninclude']);
    h.control('filter-select-main').props.onChange('include');
    assert.equal(h.nodes().filter((n) => n.type === 'native-number').length, 2);
  }));
test('context-default-locate-button-retains-v2-theme-and-event', () =>
  run((h) => {
    const button = h.nodes().find((n) => n.type === 'native-button');
    assert.equal(button.props.theme, 'default');
    assert.equal(button.props.variant, 'outline');
    button.props.onClick();
    assert.deepEqual(h.events.at(-1), ['fix-current-row']);
  }));
test('context-reset-restores-local-input-mode-and-interval', () =>
  run(async (h) => {
    paste(h.control('filter-key-input'), 'error');
    paste(h.control('highlight-tag-input'), 'error');
    h.control('filter-select-main').props.onChange('uninclude');
    h.exposed.reset();
    await Vue.nextTick();
    assert.deepEqual(h.control('filter-key-input').props.value, []);
    assert.deepEqual(h.control('highlight-tag-input').props.value, []);
    assert.equal(h.control('filter-select-main').props.value, 'include');
    assert.deepEqual(
      h
        .nodes()
        .filter((n) => n.type === 'native-number')
        .map((n) => n.props.value),
      [0, 0]
    );
  }));
test('context-realtime-polling-toggle-and-copy-remain-source-events', () =>
  run((h) => {
    const play = h.control('control-item play-pause');
    play.props.onClick();
    assert.deepEqual(h.events.at(-1), ['toggle-poll', false]);
    h.control('control-item play-pause').props.onClick();
    assert.deepEqual(h.events.at(-1), ['toggle-poll', true]);
    h.control('control-item').props.onClick();
    assert.deepEqual(h.events.at(-1), ['copy']);
  }, true));
