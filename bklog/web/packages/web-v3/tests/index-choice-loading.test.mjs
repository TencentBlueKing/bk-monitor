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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const root = new URL('../src/features/retrieval/workbench/components/index-set-choice/', import.meta.url);

test('index selection survives delayed/failed metadata without undefined render items or loss of route IDs', async () => {
  const previousWindow = globalThis.window,
    previousDocument = globalThis.document;
  globalThis.window = { __IS_MONITOR_APM__: true };
  globalThis.document = { body: {} };
  const calls = [],
    events = [],
    scope = Vue.effectScope();
  const tags = { name: 'fixture-tags' };
  try {
    const component = loadTypeScript(
      new URL('index.tsx', root),
      {
        vue: { ...Vue, inject: () => null, onMounted() {}, onBeforeUnmount() {} },
        '../../../../../shared/lib/util': { getOsCommandLabel: () => 'Cmd' },
        '../../../../../shared/ui/bklog-popover/index': { __esModule: true, default: { name: 'fixture-popover' } },
        '../../../../../shared/ui/ellipsis-tag-list/index': { __esModule: true, default: tags },
        './content': { __esModule: true, default: { name: 'fixture-content' } },
        './format-display-name': loadTypeScript(new URL('format-display-name.ts', root)),
        '@/app/state/domains/application-store': {
          useApplicationStore: () => ({ updateSpace: item => calls.push(item) }),
        },
        './index.scss': {},
      },
      { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
    ).default;
    const props = Vue.reactive({
      indexSetValue: ['1'],
      indexSetList: [],
      activeTab: 'single',
      activeType: 'single',
      height: 32,
      width: 400,
      maxWidth: 600,
      minWidth: 400,
      contentWidth: 800,
      zIndex: 101,
      spaceUid: 'fixture-space',
    });
    const render = scope.run(() => component.setup(props, { emit: (...args) => events.push(args) }));
    const tagProps = () => render().children.find(node => node?.type === tags).props;
    assert.deepEqual(tagProps().list, []);
    assert.deepEqual(props.indexSetValue, ['1']);
    assert.deepEqual(calls, []);
    const entry = { unique_id: '#_1', index_set_id: 1, index_set_name: '[采集项]Demo', lightenName: 'source' };
    props.indexSetList = [entry];
    await Vue.nextTick();
    assert.deepEqual(tagProps().list, [entry]);
    assert.deepEqual(calls, [entry]);
    props.indexSetList = [];
    await Vue.nextTick();
    assert.deepEqual(tagProps().list, []);
    assert.deepEqual(props.indexSetValue, ['1']);
    assert.deepEqual(calls, [entry]);
    props.indexSetList = [entry];
    props.indexSetValue = ['#_1', '#_missing'];
    await Vue.nextTick();
    const selected = tagProps();
    assert.deepEqual(selected.list, [entry]);
    assert.deepEqual(props.indexSetValue, ['#_1', '#_missing']);
    assert.deepEqual(events, []);
    const tag = selected['v-slots'].item(selected.list[0]);
    assert.deepEqual(tag.children.map(child => child.children), ['[采集项] Demo', 'source']);
    assert.equal(entry.index_set_name, '[采集项]Demo');
    render().props['v-slots'].content().props.onValueChange(entry, 'single', 1);
    assert.deepEqual(events, [['value-change', '#_1', 'single', 1]]);
  } finally {
    scope.stop();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});
