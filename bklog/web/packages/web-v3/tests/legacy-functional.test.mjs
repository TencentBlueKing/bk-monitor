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
const slots = loadTypeScript(new URL('../src/platform/compat/tdesign/legacy-slot.ts', import.meta.url), {vue: Vue});
const { patchLegacyFunctionalContext } = loadTypeScript(new URL('../src/platform/compat/tdesign/legacy-functional.ts', import.meta.url), {vue: Vue, './legacy-slot.ts': slots});
test('compiled functional tree keeps props, node callbacks, slots and lazy fallback', async () => {
  const click = () => {};
  let received;
  const item = {
    functional: true,
    render(createElement, context) {
      received = context._c('div', { onClick: context.props.click }, [
        context._v(context._s(context.props.node.id)),
        context._t('default', () => [h('i', 'fallback')], { node: context.props.node }),
      ]);
      return received;
    },
  };
  const tree = { components: { item } };
  patchLegacyFunctionalContext(tree);
  const render = item.render;
  patchLegacyFunctionalContext(tree);
  assert.equal(item.render, render);
  const html = await renderToString(
    createSSRApp({
      render: () =>
        item.render(h, {
          props: { node: { id: 5 }, click },
          scopedSlots: { default: ({ node }) => [h('b', String(node.id))] },
        }),
    }),
  );
  assert.match(html, /5.*<b>5<\/b>/);
  assert.doesNotMatch(html, /fallback/);
  assert.equal(received.props.onClick, click);
});
