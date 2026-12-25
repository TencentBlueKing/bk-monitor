/* Copyright (C) 2026 Tencent. BlueKing PaaS, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const require = createRequire(import.meta.url);

test('user selector uses the official Vue3 entry and ID update contract', () => {
  const entry = require.resolve('@blueking/bk-user-selector/vue3').replaceAll('\\', '/');
  assert.match(entry, /\/@blueking\/bk-user-selector\/vue3\/index\.es\.min\.js$/);

  const wrapper = readFileSync(resolve(root, 'src/shared/ui/user-selector/index.tsx'), 'utf8');
  assert.match(wrapper, /from '@blueking\/bk-user-selector\/vue3'/);
  assert.match(wrapper, /h\(BkUserSelector,\s*\{/);
  assert.doesNotMatch(wrapper, /<bk-user-selector/);
  assert.match(wrapper, /'onUpdate:modelValue': handleChange/);
  assert.doesNotMatch(wrapper, /@blueking\/bk-user-selector\/vue2/);

  const sdk = readFileSync(entry, 'utf8');
  assert.match(sdk, /emits:\s*\["update:modelValue",\s*"change"/);
  assert.match(sdk, /emit\(\s*"update:modelValue"/);
  assert.match(sdk, /from "bkui-vue"/);

  const adapter = readFileSync(resolve(root, 'src/platform/compat/tdesign/bkui-vue.ts'), 'utf8');
  assert.match(adapter, /name: 'SdkPopover'/);
  assert.match(adapter, /visible: props\.isShow/);
  assert.match(adapter, /overlayClassName: props\.extCls/);
  assert.match(adapter, /const popupTriggers = new Set\(\['hover', 'click', 'focus', 'mousedown', 'context-menu'\]\)/);
  assert.match(adapter, /trigger: \(popupTriggers\.has\(props\.trigger\) \? props\.trigger : 'click'\) as 'hover'/);
  assert.match(adapter, /emit\('clickoutside', \{ event: context\.e \}\)/);
  assert.match(adapter, /name: 'SdkTag'/);
  assert.match(adapter, /closable: props\.closable === '' \|\| props\.closable === true/);
  assert.match(adapter, /disabled: props\.disabled === true/);
  assert.match(adapter, /emit\('close', context\)/);
});

test('application entries and validation styling use the Vue3 selector DOM contract', () => {
  for (const file of ['src/app/bootstrap/start.js', 'src/app/entries/monitor-bootstrap.ts']) {
    const source = readFileSync(resolve(root, file), 'utf8');
    assert.match(source, /@blueking\/bk-user-selector\/vue3\/vue3\.css/);
    assert.doesNotMatch(source, /@blueking\/bk-user-selector\/vue2/);
  }
  const style = readFileSync(resolve(root, 'src/shared/ui/user-selector/index.scss'), 'utf8');
  assert.match(style, /\.is-error\.bk-user-selector/);
});
