/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
test('graph editor retains Monaco class identity and private object graph under Vue3 reactivity', async () => {
  let mount, unmount, changed, keyHandler;
  const effects = [];
  class Editor {
    #value = 'SELECT 1';
    graph = {};
    getValue() {
      return this.#value;
    }
    layout() {
      effects.push('layout');
    }
    onKeyDown(cb) {
      keyHandler = cb;
      return { dispose: () => effects.push('key-dispose') };
    }
    onDidChangeModelContent(cb) {
      changed = cb;
      return { dispose: () => effects.push('change-dispose') };
    }
    dispose() {
      effects.push('editor-dispose');
    }
  }
  const editor = new Editor();
  editor.graph.owner = editor;
  const useEditor = loadTypeScript(
    new URL(
      '../src/features/retrieval/workbench/search-result-panel/graph-analysis/sql-editor/use-editor.ts',
      import.meta.url,
    ),
    {
      vue: {
        ...Vue,
        onMounted: (fn) => {
          mount = fn;
        },
        onBeforeUnmount: (fn) => {
          unmount = fn;
        },
      },
      '@/shared/composables/use-store': { __esModule: true, default: () => ({ getters: { filteredFieldList: [] } }) },
      'lodash-es': { debounce: (fn) => Object.assign(fn, { cancel: () => effects.push('cancel') }) },
      'monaco-editor': { editor: { create: () => editor } },
      '../../../../../../shared/composables/use-resize-observe': { __esModule: true, default: () => {} },
      './lang': {
        setDorisFields: (fn) => {
          fn();
          return () => effects.push('suggest-clear');
        },
      },
    },
  ).default;
  const { editorInstance } = useEditor({
    refRootElement: Vue.shallowRef({}),
    sqlContent: Vue.ref('SELECT 1'),
    onValueChange: (value) => effects.push(value),
  });
  await mount();
  assert.equal(editorInstance.value, editor);
  assert.equal(Vue.isProxy(editorInstance.value), false);
  assert.equal(editorInstance.value.graph.owner, editor);
  assert.equal(editorInstance.value.getValue(), 'SELECT 1');
  assert.equal(typeof keyHandler, 'function');
  changed();
  assert.deepEqual(effects, ['SELECT 1', 'layout']);
  unmount();
  assert.equal(editorInstance.value, undefined);
  assert.deepEqual(effects.slice(2), [
    'cancel',
    'cancel',
    'key-dispose',
    'change-dispose',
    'suggest-clear',
    'editor-dispose',
  ]);
});

test('an editor closed during lazy imports never creates Monaco or registers stale completion fields', async () => {
  let mount,
    unmount,
    created = 0,
    registered = 0;
  const useEditor = loadTypeScript(
    new URL(
      '../src/features/retrieval/workbench/search-result-panel/graph-analysis/sql-editor/use-editor.ts',
      import.meta.url,
    ),
    {
      vue: {
        ...Vue,
        onMounted: (fn) => {
          mount = fn;
        },
        onBeforeUnmount: (fn) => {
          unmount = fn;
        },
      },
      '@/app/state/domains/application-store': { useApplicationStore: () => ({ filteredFieldList: [] }) },
      'lodash-es': { debounce: (fn) => Object.assign(fn, { cancel() {} }) },
      'monaco-editor': {
        editor: {
          create() {
            created++;
          },
        },
      },
      '../../../../../../shared/composables/use-resize-observe': { __esModule: true, default() {} },
      './lang': {
        setDorisFields() {
          registered++;
        },
      },
    },
  ).default;
  const { editorInstance } = useEditor({ refRootElement: Vue.shallowRef({}), sqlContent: Vue.ref('SELECT 1') });
  const pending = mount();
  unmount();
  await pending;
  assert.equal(created, 0);
  assert.equal(registered, 0);
  assert.equal(editorInstance.value, undefined);
});
