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

import assert from 'node:assert/strict';
import test from 'node:test';
import { h } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const Empty = { name: 'TEmpty' };
const { default: component } = loadTypeScript(
  new URL('../src/shared/ui/empty-status/log-illustrated-exception.ts', import.meta.url),
  {
    'tdesign-vue-next': { Empty },
    '@/shared/composables/use-locale': () => ({ t: text => `translated:${text}` }),
    ...Object.fromEntries(
      ['403', '404', '500', 'building', 'empty', 'login', 'search-empty'].map(type => [
        `@/shared/assets/exception/${type}.svg`,
        `${type}.svg`,
      ]),
    ),
  },
);

test('illustrated exception keeps project images, translations and scene sizes', () => {
  for (const [type, variant, image, text] of [
    ['empty', 'empty', 'empty', '暂无数据'],
    ['search-empty', 'empty', 'search-empty', '搜索无结果'],
    ['login', 'empty', 'login', '请先登录'],
    ['403', 'fail', '403', '无业务权限'],
    ['404', 'fail', '404', '页面不存在'],
    ['500', 'fail', '500', '服务异常'],
    ['503', 'maintenance', '500', '服务异常'],
    ['building', 'maintenance', 'building', '建设中'],
    ['unknown', 'empty', 'empty', '暂无数据'],
  ]) {
    const render = component.setup({ type, scene: 'part' }, { attrs: {}, slots: {} });
    const node = render();
    assert.equal(node.type, Empty);
    assert.equal(node.props.type, variant);
    assert.equal(node.props.size, 'medium');
    assert.equal(node.props.class, 'bk-exception bk-exception-part');
    assert.equal(node.children.title(), `translated:${text}`);
    assert.equal(node.children.image().props.src, `${image}.svg`);
    assert.equal(node.children.image().props.alt, '');
  }
});

test('page exception forwards attributes and renders caller actions instead of default text', () => {
  const action = h('button', { type: 'button' }, 'Continue');
  const node = component.setup(
    { type: '403', scene: 'page' },
    { attrs: { class: 'permission-required', 'data-testid': 'permission-exception' }, slots: { default: () => [action] } },
  )();
  assert.equal(node.props.size, 'large');
  assert.equal(node.props.class, 'bk-exception bk-exception-page permission-required');
  assert.equal(node.props['data-testid'], 'permission-exception');
  assert.equal(node.props['data-bklog-exception-layout'], 'illustrated');
  const title = node.children.title();
  assert.equal(title.props.class, 'bk-exception-text page-text');
  assert.deepEqual(title.children, [action]);
});
