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

import assert from 'node:assert/strict';
import { test } from 'node:test';
import { ref } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const constants = loadTypeScript(new URL('../src/app/state/constant.ts', import.meta.url), {
  '@/platform/i18n/i18n': { t: key => key },
});
const { useSpaceSelector } = loadTypeScript(new URL('../src/shared/composables/use-space-selector.ts', import.meta.url), {
  '@/shared/composables/use-locale': () => ({ t: key => `translated:${key}` }),
  '@/app/state/constant': constants,
});
const h = (type, data, children) => ({ type, data, children });
const item = {
  bk_biz_id: 'a',
  is_use: true,
  space_full_code_name: 'Alpha',
  space_type_name: 'business',
  tags: [{ id: 'bkcc', name: '业务' }],
};

for (const { before, after, optionClass, checkClass } of [
  { before: [], after: ['a'], optionClass: 'space-code-option ', checkClass: false },
  { before: ['a'], after: [], optionClass: 'space-code-option is-selected', checkClass: 'bk-icon icon-check-1' },
]) {
  test(`space option renders the use mark, tag and check state, then toggles: selected=${!!before.length}`, () => {
    const ids = ref([...before]);
    const { virtualscrollSpaceList } = useSpaceSelector(ids);
    const tree = virtualscrollSpaceList(item, h);
    const { on, ...data } = tree.data;
    assert.deepEqual({ ...tree, data }, {
      type: 'div',
      data: { class: optionClass },
      children: [
        {
          type: 'div',
          data: { class: 'list-item-left' },
          children: [
            { type: 'span', data: { class: 'identify-icon is-use' }, children: undefined },
            { type: 'span', data: { class: 'code-name' }, children: ['Alpha', '（translated:正在使用）'] },
          ],
        },
        {
          type: 'div',
          data: { class: 'list-item-right' },
          children: [
            [
              {
                type: 'span',
                data: { class: 'list-item-tag light-theme', style: { color: '#63656E', backgroundColor: '#CDE8FB' } },
                children: '业务',
              },
            ],
            { type: 'span', data: { class: checkClass }, children: undefined },
          ],
        },
      ],
    });
    assert.deepEqual(ids.value, before);
    let stopped = 0;
    on.click({ stopPropagation: () => stopped++ });
    assert.equal(stopped, 1);
    assert.deepEqual(ids.value, after);
  });
}

test('unused spaces without a type keep other selections and omit the label suffix and tags', () => {
  const ids = ref(['b']);
  const { virtualscrollSpaceList } = useSpaceSelector(ids);
  const tree = virtualscrollSpaceList({ bk_biz_id: 'a', space_full_code_name: 'Alpha', is_use: false }, h);
  const [left, right] = tree.children;
  assert.equal(left.children[0].data.class, 'identify-icon not-use');
  assert.deepEqual(left.children[1].children, ['Alpha', '']);
  assert.equal(right.children[0], undefined);
  tree.data.on.click(new Event('click'));
  assert.deepEqual(ids.value, ['b', 'a']);
  tree.data.on.click(new Event('click'));
  assert.deepEqual(ids.value, ['b']);
});

for (const before of [[], ['a']]) {
  test(`single-space selection delegates and hides use and selection marks: selected=${!!before.length}`, () => {
    const ids = ref([...before]);
    const events = [];
    const hook = useSpaceSelector(ids, { spaceMultiple: false, isUseMark: false, onSelect: id => events.push(id) });
    const tree = hook.virtualscrollSpaceList(item, h);
    assert.equal(tree.data.class, 'space-code-option ');
    assert.equal(tree.children[0].children[0], false);
    assert.deepEqual(tree.children[0].children[1].children, ['Alpha', '']);
    assert.equal(tree.children[1].children[1], false);
    tree.data.on.click({ stopPropagation: () => events.push('stop') });
    assert.deepEqual(events, ['stop', 'a']);
    assert.deepEqual(ids.value, before);
  });
}

test('native Select honors explicit numeric selection, falls back to the ID and owns click handling', () => {
  const ids = ref(['a']);
  const { nativeSpaceOptions } = useSpaceSelector(ids);
  const [first, second] = nativeSpaceOptions([item, { bk_biz_id: '0' }], [0]);
  assert.deepEqual([first.value, first.label, second.value, second.label], ['a', 'Alpha', 0, '0']);
  assert.deepEqual(first.content().props, { class: 'space-code-option ' });
  assert.deepEqual(second.content().props, { class: 'space-code-option is-selected' });
  assert.deepEqual(ids.value, ['a']);
});
