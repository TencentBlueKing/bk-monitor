/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import ts from 'typescript';
import * as Vue from 'vue';
import { loadScriptSetup } from './helpers/load-script-setup.mjs';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const base = new URL('../src/features/retrieval/workspace/search-result/original-log/', import.meta.url);
function wrapper(mode, parent) {
  const type = mode === 'context-log' ? 'contextLog' : 'realTimeLog';
  const key = mode === 'context-log' ? 'isShowContextLog' : 'isShowRealTimeLog';
  const component = loadTypeScript(
    new URL(mode + '/index.tsx', base),
    {
      vue: Vue,
      'tdesign-vue-next': {Dialog: 'fixture-native-dialog'},
      '@/shared/global/overlay/index': {
        useDialogVisible: () => {
          const visible = Vue.ref(false);
          const change = value => {
            visible.value = value;
          };
          return { visible, zIndex: Vue.ref(2010), setVisible: change, onValueChange: change };
        },
      },
      '../standalone-tab/related-log-dialog-panel': { RelatedLogDialogPanel: 'fixture-related-panel' },
      '../standalone-tab/index.scss': {},
      './index.scss': {},
    },
    { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' },
  ).default;
  const props = {
    get isShow() {
      return parent[key];
    },
    get rowKey() {
      return parent.logDialog.rowKey;
    },
    retrieveParams: {},
    targetFields: [],
    indexSetId: 900101,
    rowIndex: 0,
    logParams: {},
  };
  return component.setup(props, {
    emit: (name, value) => {
      if (name === 'update:isShow') parent[key] = value;
      if (name === 'close-dialog') parent.handleDialogClosed(type);
    },
  });
}

test('context and realtime dialogs sync internal close, reopen the same row, and ignore stale leave events', async () => {
  const component = loadScriptSetup(
    new URL('../src/features/retrieval/workbench/search-result-panel/log-result/log-result.vue', import.meta.url),
    {},
  );
  const parent = Vue.reactive({ ...component.data(), ...component.methods });
  const scope = Vue.effectScope();
  const [context, realtime] = scope.run(() => [wrapper('context-log', parent), wrapper('real-time-log', parent)]);
  try {
    parent.openLogDialog('contextLog', 'row-one');
    await Vue.nextTick();
    const old = context();
    assert.equal(old.props.visible, true);
    assert.equal(old.props.mode, 'full-screen');
    assert.equal(old.props.zIndex, 2010);
    assert.equal(old.props.header, false);
    assert.equal(old.props.footer, false);
    assert.equal(old.props.closeOnOverlayClick, false);
    assert.equal(old.props.closeOnEscKeydown, true);
    assert.equal(realtime().props.visible, false);
    old.props.onClose({trigger: 'close-btn'});
    await Vue.nextTick();
    assert.equal(parent.isShowContextLog, false);
    parent.openLogDialog('contextLog', 'row-one');
    await Vue.nextTick();
    assert.equal(context().props.visible, true);
    old.props.onClosed();
    assert.equal(parent.isShowContextLog, true, 'stale leave cannot close a reopened instance');
    parent.openLogDialog('realTimeLog', 'row-one');
    await Vue.nextTick();
    assert.equal(context().props.visible, false);
    assert.equal(realtime().props.visible, true);
    assert.equal(parent.isShowContextLog, false);
    old.props.onClosed();
    assert.equal(parent.isShowRealTimeLog, true, 'context leave cannot close realtime');
    const active = realtime();
    assert.equal(active.children[0].props.isRealTime, true);
    active.props.onClose({trigger: 'close-btn'});
    await Vue.nextTick();
    assert.equal(parent.isShowRealTimeLog, false);
    active.props.onClosed();
    assert.equal(parent.logDialog.rowKey, '');
    assert.equal(parent.logDialog.type, '');
  } finally {
    scope.stop();
  }
});
