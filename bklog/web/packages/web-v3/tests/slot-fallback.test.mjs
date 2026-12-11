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

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createSSRApp, h } from 'vue';
import { renderToString } from '@vue/server-renderer';
import * as Vue from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';
const slotsModule = loadTypeScript(new URL('../src/platform/compat/tdesign/legacy-slot.ts', import.meta.url), {vue: Vue});
const { createLegacySlotRenderer } = slotsModule;
async function run(slots, fallback, props, bind) {
  const child = {
    setup(_, context) {
      return () => createLegacySlotRenderer(context.slots)('default', fallback, props, bind);
    },
  };
  return renderToString(createSSRApp({ render: () => h(child, null, slots) }));
}
test('Vue2.6 arrays and Vue2.7 lazy function fallback render identically', async () => {
  const expected = await run({}, [h('span', 'source')]);
  assert.equal(await run({}, () => [h('span', 'source')]), expected);
  assert.match(expected, /<span>source<\/span>/);
});
test('provided slots stay lazy and receive merged legacy slot bindings', async () => {
  const html = await run(
    { default: props => [h('b', props.name)] },
    () => {
      throw new Error('unused fallback');
    },
    { name: 'original' },
    { name: 'bound' },
  );
  assert.match(html, /<b>bound<\/b>/);
});
test('empty slot uses function fallback without malformed Fragment children', async () => {
  const html = await run({ default: () => [] }, () => [h('i', 'fallback')]);
  assert.match(html, /<i>fallback<\/i>/);
});

test('column registration avoids evaluating scoped row slots and preserves grouped-column rendering', async () => {
  const { initializeLegacySlots } = slotsModule;
  const instance = {
    $options: {
      name: 'bk-table-column',
      render() {
        throw new Error('scoped row slot must not run during registration');
      },
    },
    $attrs: { nativeCellSlot: true },
    $: {},
  };
  initializeLegacySlots.call(instance);
  assert.equal(instance.$.render().type, 'div');
  const grouped = {
    $options: {
      name: 'bk-table-column',
      render(createElement) {
        return createElement('div', ['nested columns']);
      },
    },
    $attrs: {},
    $: {},
    $createElement: h,
  };
  initializeLegacySlots.call(grouped);
  const captured = grouped.$.render;
  grouped.$options.render = () => {
    throw new Error('another column must not overwrite captured render');
  };
  assert.deepEqual(captured.call(grouped).children, ['nested columns']);
});

test('vendor slot adaptation is local, idempotent and preserves lifecycle order', async () => {
  const { patchLegacyComponentSlots } = slotsModule;
  const calls=[];
  const options={name:'fixture-control',render(){},beforeCreate(){calls.push('original-create');},beforeMount(){calls.push('original-mount');}};
  patchLegacyComponentSlots(options);patchLegacyComponentSlots(options);
  assert.equal(options.beforeCreate.length,2);assert.equal(options.beforeMount.length,2);
  const instance={$: {ctx:{},slots:{},accessCache:{}},$options:options,$attrs:{},_t(){}};
  for(const hook of options.beforeCreate)hook.call(instance);
  assert.equal(instance.$.ctx._renderProxy,instance);
  for(const hook of options.beforeMount)hook.call(instance);
  assert.deepEqual(calls,['original-create','original-mount']);
  assert.equal(typeof instance.$.ctx._t,'function');
});

test('column options without an initial render still receive registration hooks', () => {
  const options={name:'bk-table-column'};
  slotsModule.patchLegacyComponentSlots(options);
  assert.equal(options.beforeCreate.length,1);
  assert.equal(options.beforeMount.length,1);
  // The real vendor component assigns its registration render in created().
  const instance={$options:{...options,render:createElement=>createElement('div')},$attrs:{},$:{},$createElement:h};
  for(const hook of options.beforeMount)hook.call(instance);
  assert.equal(instance.$.render.call(instance).type,'div');
  const cloned={...options};slotsModule.patchLegacyComponentSlots(cloned);
  assert.equal(cloned.beforeMount.length,1,'already inherited hooks must not be duplicated');
});
