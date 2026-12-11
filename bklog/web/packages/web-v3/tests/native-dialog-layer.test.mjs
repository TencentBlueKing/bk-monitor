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
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
import { OverlayRegistry, createDialogVisibleState } from '../src/shared/global/overlay/overlay-registry.js';
function createHook() {
  const registry = new OverlayRegistry();
  const { useDialogVisible } = loadTypeScript(
    new URL('../src/shared/global/overlay/use-dialog-visible.ts', import.meta.url),
    {
      vue: { ...Vue, getCurrentInstance: () => null },
      './overlay-registry': { createDialogVisibleState, overlayRegistry: registry },
    }
  );
  return { registry, useDialogVisible };
}
test('native-dialog-uses-registry-layer-below-its-child-popover', () => {
  const { registry, useDialogVisible } = createHook(),
    dialog = useDialogVisible(false, { id: 'dialog', rootSelector: '.fixture-dialog' });
  assert.equal(dialog.visible.value, false);
  assert.equal(dialog.zIndex.value, undefined);
  dialog.setVisible(true);
  assert.equal(dialog.zIndex.value, registry.get('dialog').zIndex);
  registry.register('child', { parentId: 'dialog' });
  const child = registry.open('child');
  assert.ok(child.zIndex > dialog.zIndex.value, 'child must paint above the same layer passed to TDialog');
  const first = dialog.zIndex.value;
  dialog.setVisible(false);
  assert.equal(registry.isOpen('child'), false);
  dialog.setVisible(true);
  assert.ok(dialog.zIndex.value > first);
});
test('native-dialog-internal-close-keeps-visible-and-registry-in-sync', () => {
  const { registry, useDialogVisible } = createHook(),
    dialog = useDialogVisible(false, { id: 'dialog' });
  dialog.onValueChange(true);
  assert.equal(dialog.visible.value, true);
  assert.equal(dialog.zIndex.value, registry.get('dialog').zIndex);
  registry.hide('dialog');
  assert.equal(dialog.visible.value, false);
  dialog.setVisible(true);
  dialog.onValueChange(false);
  assert.equal(registry.isOpen('dialog'), false);
  assert.equal(dialog.visible.value, false);
});


test('native-dialog-initially-visible-allocates-registered-layer', () => {
  const {registry, useDialogVisible} = createHook();
  const dialog = useDialogVisible(true, {id: 'initial-dialog'});
  assert.equal(dialog.visible.value, true);
  assert.equal(registry.isOpen('initial-dialog'), true);
  assert.equal(typeof dialog.zIndex.value, 'number');
  assert.equal(dialog.zIndex.value, registry.get('initial-dialog').zIndex);
  registry.hide('initial-dialog');
  assert.equal(dialog.visible.value, false);
});
