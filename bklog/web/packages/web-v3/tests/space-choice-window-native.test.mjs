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
import ts from 'typescript';
import { createRenderer, h, nextTick, shallowRef, ref } from 'vue';
import { loadTypeScript } from './helpers/load-typescript.mjs';

const source = path => new URL(`../src/shared/${path}`, import.meta.url);
const choice = loadTypeScript(source('global/bk-space-choice/space-choice-list.ts'));
const sorting = loadTypeScript(source('composables/use-list-sort.ts'));
const compiler = { jsx: ts.JsxEmit.ReactJSX, jsxImportSource: 'vue' };

function node(type, text = '') {
  return { type, text, props: {}, children: [], scrollTop: 0, clientHeight: choice.SPACE_CHOICE_VIEWPORT_HEIGHT };
}
const renderer = createRenderer({
  createElement: node,
  createText: text => node('#text', text),
  createComment: text => node('#comment', text),
  patchProp: (el, key, _old, value) => { el.props[key] = value; },
  insert(el, parent, anchor) {
    if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
    const index = anchor ? parent.children.indexOf(anchor) : -1;
    parent.children.splice(index < 0 ? parent.children.length : index, 0, el);
    el.parent = parent;
  },
  remove(el) {
    if (el.parent) el.parent.children.splice(el.parent.children.indexOf(el), 1);
    el.parent = null;
  },
  parentNode: el => el.parent,
  nextSibling: el => el.parent?.children[el.parent.children.indexOf(el) + 1] ?? null,
  setText: (el, text) => { el.text = text; },
  setElementText: (el, text) => { el.text = text; el.children = []; },
});
const findClass = (el, name) => [
  ...(el.props.class?.split(' ').includes(name) ? [el] : []),
  ...el.children.flatMap(child => findClass(child, name)),
];
const entry = (id, name = `Space ${id}`) => ({ id, name, space_uid: `synthetic-space-${id}`, space_id: String(id) });

test('exact results stay ahead of the common group, and keyboard indices omit its heading', () => {
  const fuzzy = entry(1, 'sample workspace');
  const exactId = entry(2);
  const exactName = entry(3, 'sample');
  const recentA = entry('4', 'sample A');
  const recentB = entry(5, 'sample B');
  const rows = [fuzzy, exactId, exactName, recentA, recentB].map(item => ({
    ...item, space_name: item.name, bk_biz_id: item.id === 2 ? 'sample' : '',
  }));
  const textFields = ['space_name', 'space_uid'];
  const idFields = ['bk_biz_id', 'space_id'];
  const search = sorting.default(rows, textFields, idFields);
  search.updateSearchText('sample');
  const result = choice.buildSpaceChoiceRows(search.sortList.value, [5, 2, 4], item =>
    sorting.isExactHiddenMatch(item, 'sample', idFields) || sorting.isExactSearchFieldMatch(item, 'sample', textFields));

  assert.equal(result.itemCount, 5);
  assert.equal(result.rowCount, 6);
  assert.deepEqual(Array.from({ length: 6 }, (_, index) => result.itemAtRow(index)?.id), [2, 3, undefined, 5, '4', 1]);
  assert.equal(result.groupTitleIndex, 2);
  assert.equal(result.lastCommonRowIndex, 4);
  assert.equal(result.rowIndexForItem(1), 1);
  assert.equal(result.rowIndexForItem(2), 3);
  assert.equal(result.itemAt(4).id, 1);
});

test('opening and reopening reuse prepared choices; store refresh and permission updates invalidate them', async () => {
  const allowed = { ...entry(1), permission: { view: true }, space_type_id: 'sample-type' };
  const denied = { ...entry(2), permission: { view: false }, space_type_id: 'sample-type' };
  const spaces = shallowRef([allowed, denied]);
  const store = { spaceListLoaded: true, isExternal: false, storage: { uid: allowed.space_uid, common: [] } };
  const displayedRows = [];
  let builds = 0;
  let focuses = 0;
  const listeners = new Map();
  const previousDocument = globalThis.document;
  const previousWindow = globalThis.window;
  globalThis.document = {
    addEventListener: (key, listener) => listeners.set(key, listener),
    removeEventListener: key => listeners.delete(key),
  };
  globalThis.window = {};
  const Empty = { render: () => null };
  const Input = {
    setup(_props, { expose }) {
      expose({ focus: () => { focuses++; } });
      return () => h('input');
    },
  };
  const List = {
    props: ['rows'],
    render() {
      displayedRows.push(this.rows);
      return h('div');
    },
  };
  const Picker = loadTypeScript(source('global/bk-space-choice/index.tsx'), {
    '@/app/state/domains/application-store': { useApplicationStore: () => store },
    '@/app/state/constant': { SPACE_TYPE_MAP: {} },
    '@/app/state/store.type.ts': { BK_LOG_STORAGE: { COMMON_SPACE_ID_LIST: 'common', BK_SPACE_UID: 'uid' } },
    '@/app/bootstrap/preload': { getAllSpaceList: () => assert.fail('already loaded') },
    '@/platform/http/index': {},
    '@/shared/composables/use-locale': () => ({ t: value => value }),
    '@/shared/composables/use-nav-menu': { useNavMenu: () => ({ mySpaceList: spaces }) },
    '@/shared/composables/use-user-configuration': { useUserConfiguration: () => ({}) },
    '@/shared/ui/loading/navigation-skeleton': Empty,
    '@/shared/global/overlay/use-overlay-z-index': { useOverlayZIndex: () => ref(1) },
    '../../lib/authority-map': { VIEW_BUSINESS: 'view' },
    '../../composables/use-list-sort': sorting,
    './list': List,
    './space-choice-list': {
      buildSpaceChoiceRows(...args) {
        builds++;
        return choice.buildSpaceChoiceRows(...args);
      },
    },
    './space-switch-route': {},
    'tdesign-vue-next': { Button: Empty, Dialog: Empty, Input },
    'vue-router': { useRouter: () => ({}), useRoute: () => ({}) },
  }, compiler).default;
  const root = node('root');
  const app = renderer.createApp({ render: () => h(Picker, { theme: 'light' }) });
  const toggle = () => findClass(root, 'menu-select-name')[0].props.onMousedown();
  try {
    app.mount(root);
    assert.equal(builds, 1);
    toggle();
    await nextTick();
    await nextTick();
    assert.equal(focuses, 1);
    assert.equal(displayedRows.at(-1).itemCount, 1);
    assert.equal(displayedRows.at(-1).itemAt(0), allowed);
    toggle();
    await nextTick();
    toggle();
    await nextTick();
    assert.equal(builds, 1);
    assert.equal(displayedRows.at(-1), displayedRows[0]);

    spaces.value = [{ ...allowed, permission: { view: false } }, { ...denied, permission: { view: true } }];
    await nextTick();
    assert.equal(builds, 2);
    assert.equal(displayedRows.at(-1).itemCount, 1);
    assert.equal(displayedRows.at(-1).itemAt(0).id, denied.id);
  } finally {
    app.unmount();
    if (previousDocument === undefined) delete globalThis.document;
    else globalThis.document = previousDocument;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('150,000 spaces mount only a bounded window, including after scrolling to the last result by keyboard', async () => {
  const count = 150_000;
  const rows = choice.buildSpaceChoiceRows(Array.from({ length: count }, (_, id) => entry(id)), [2]);
  let rowReads = 0;
  const result = shallowRef({
    ...rows,
    itemAtRow(index) {
      rowReads++;
      return rows.itemAtRow(index);
    },
  });
  const selectedIndex = ref(-1);
  const loading = ref(true);
  const received = [];
  const List = loadTypeScript(source('global/bk-space-choice/list.tsx'), {
    '@/app/state/domains/application-store': { useApplicationStore: () => ({ defaultBizId: 2 }) },
    '../../../app/state/constant': { SPACE_TYPE_MAP: {} },
    './space-choice-list': choice,
  }, compiler).default;
  const root = node('root');
  const app = renderer.createApp({
    render: () => h(List, {
      checked: 'synthetic-space-2',
      rows: result.value,
      selectedIndex: selectedIndex.value,
      loading: loading.value,
      onHandleClickMenuItem: item => received.push(item),
    }),
  });
  app.mount(root);
  try {
    assert.equal(findClass(root, 'list-skeleton').length, 1);
    assert.equal(rowReads, 0);

    loading.value = false;
    await nextTick();
    assert.equal(findClass(root, 'last-common-item')[0].props['data-id'], 2);
    assert.equal(findClass(root, 'checked')[0].props['data-id'], 2);
    assert.ok(rowReads > 0 && rowReads <= 16, `first render read ${rowReads} rows`);

    const [scroller] = findClass(root, 'list-scroller');
    rowReads = 0;
    scroller.scrollTop = 90_000 * choice.SPACE_CHOICE_ROW_HEIGHT;
    scroller.props.onScroll({ currentTarget: scroller });
    await nextTick();
    assert.ok(rowReads > 0 && rowReads <= 16, `scroll read ${rowReads} rows`);
    assert.ok(findClass(root, 'list-item').some(el => el.props['data-id'] === 90_000));

    rowReads = 0;
    selectedIndex.value = count - 1;
    await nextTick();
    const [selected] = findClass(root, 'keyboard-selected');
    assert.equal(selected.props['data-id'], count - 1);
    assert.equal(scroller.scrollTop, rows.rowCount * choice.SPACE_CHOICE_ROW_HEIGHT - scroller.clientHeight);
    assert.ok(rowReads <= 32, `keyboard jump read ${rowReads} rows`);
    selected.props.onClick();
    assert.equal(received[0], rows.itemAt(count - 1));

    selectedIndex.value = -1;
    result.value = choice.buildSpaceChoiceRows([entry(10), entry(11)], []);
    await nextTick();
    assert.equal(scroller.scrollTop, 0);
    assert.deepEqual(findClass(root, 'list-item').map(el => el.props['data-id']), [10, 11]);
    result.value = choice.buildSpaceChoiceRows([], []);
    await nextTick();
    assert.equal(findClass(root, 'list-empty').length, 1);
  } finally {
    app.unmount();
  }
});
