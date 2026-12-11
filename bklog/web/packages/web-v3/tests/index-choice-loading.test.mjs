/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import ts from 'typescript';
import { loadTypeScript } from './helpers/load-typescript.mjs';

test('index selection survives delayed/failed metadata without undefined render items or loss of route IDs', async () => {
  const previousWindow = globalThis.window,
    previousDocument = globalThis.document;
  globalThis.window = { __IS_MONITOR_APM__: true };
  globalThis.document = { body: {} };
  const calls = [],
    scope = Vue.effectScope();
  const tags = { name: 'fixture-tags' };
  try {
    const component = loadTypeScript(
      new URL('../src/features/retrieval/workbench/components/index-set-choice/index.tsx', import.meta.url),
      {
        vue: { ...Vue, onMounted() {}, onBeforeUnmount() {} },
        '../../../../../shared/lib/util': { getOsCommandLabel: () => 'Cmd' },
        '../../../../../shared/ui/bklog-popover/index': { __esModule: true, default: { name: 'fixture-popover' } },
        '../../../../../shared/ui/ellipsis-tag-list/index': { __esModule: true, default: tags },
        './content': { __esModule: true, default: { name: 'fixture-content' } },
        '@/shared/composables/use-store': {
          __esModule: true,
          default: () => ({ commit: (...args) => calls.push(args) }),
        },
        './index.scss': {},
      },
      { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
    ).default;
    const props = Vue.reactive({
      indexSetValue: ['41067'],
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
    const render = scope.run(() => component.setup(props, { emit() {} }));
    const list = () => render().children.find(node => node?.type === tags).props.list;
    assert.deepEqual(list(), []);
    assert.deepEqual(props.indexSetValue, ['41067']);
    assert.deepEqual(calls, []);
    const entry = { unique_id: '#_41067', index_set_id: 41067, index_set_name: 'owned', lightenName: 'source' };
    props.indexSetList = [entry];
    await Vue.nextTick();
    assert.equal(list().length, 1);
    assert.equal(list()[0].index_set_name, 'owned');
    assert.equal(calls[0][0], 'updateSpace');
    assert.equal(calls[0][1].index_set_id, 41067);
    props.indexSetList = [];
    await Vue.nextTick();
    assert.deepEqual(list(), []);
    assert.deepEqual(props.indexSetValue, ['41067']);
    props.indexSetList = [entry];
    props.indexSetValue = ['#_41067', '#_missing'];
    await Vue.nextTick();
    assert.equal(list().length, 1);
    assert.deepEqual(props.indexSetValue, ['#_41067', '#_missing']);
    assert.doesNotThrow(() =>
      render()
        .children.find(node => node?.type === tags)
        .props['v-slots'].item(list()[0]),
    );
  } finally {
    scope.stop();
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
  }
});
