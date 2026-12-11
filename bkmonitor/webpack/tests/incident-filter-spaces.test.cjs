const assert = require('node:assert/strict');
const test = require('node:test');
const vue = require('../src/trace/node_modules/vue');
const { flush, loadComponent } = require('./helpers/incident-entry-harness.cjs');
const { setup: setupDirectory, transpile } = require('./helpers/space-directory-harness.cjs');

const space = id => ({ id, bk_biz_id: id, name: String(id), space_name: String(id) });
const snapshot = ids => ({ current_snapshot: { bk_biz_ids: ids.map(id => ({ bk_biz_id: id })) } });

function setup(t, { ids, known, paged = false }) {
  const store = vue.reactive({ bizList: known.map(space) });
  const window = { space_list: store.bizList, space_list_page_supported: paged };
  const { directory, normal } = setupDirectory(window);
  const selection = transpile('monitor-common/utils/space-selection.ts', { './space-directory': directory }, window);
  const detail = vue.shallowRef(snapshot(ids));
  const app = vue.createApp({});
  app.provide('incidentDetail', detail);
  const component = loadComponent('failure-handle/filter-search-main.tsx', {
    '../../../store/modules/app': { useAppStore: () => store },
    'monitor-common/utils/space-directory': directory,
    'monitor-common/utils/space-selection': selection,
    'monitor-api/modules/incident': {},
    '../../common/constant': {},
    './filter-search-input': {},
    'bkui-vue': {},
  }, window);
  const scope = vue.effectScope();
  const state = scope.run(() => app.runWithContext(() => component.setup({}, { emit() {} })));
  t.after(() => scope.stop());
  function updateDirectory(ids) {
    window.space_list = ids.map(space);
    store.bizList = window.space_list;
  }
  return { detail, requests: normal, state, updateDirectory, options: () => state.spaceDataList.value.map(row => row.id) };
}

test('late directory updates the open incident filter without another snapshot', t => {
  const { updateDirectory, options, requests } = setup(t, { ids: [1, 2, 3], known: [1] });
  assert.deepEqual(options(), [1]);
  updateDirectory([1, 2, 4]);
  assert.deepEqual(options(), [1, 2]);
  assert.equal(requests.length, 0);
});

test('paged snapshot looks up only missing IDs in bounded batches and omits unauthorized spaces', async t => {
  const ids = Array.from({ length: 104 }, (_, index) => index + 1);
  const { requests, options } = setup(t, { ids, known: [1, 105], paged: true });
  assert.deepEqual(options(), [1]);
  assert.deepEqual(requests[0].params.bk_biz_ids.split(',').map(Number), ids.slice(1, 101));
  requests[0].resolve({ items: [space(3)], next_cursor: null });
  await flush();
  assert.equal(requests[1].params.bk_biz_ids, '102,103,104');
  requests[1].resolve({ items: [space(104)], next_cursor: null });
  await flush();
  assert.deepEqual(options(), [1, 3, 104]);
  assert.equal(requests.length, 2);
});

test('late permissions from the previous snapshot cannot replace the current options', async t => {
  const { requests, options, detail } = setup(t, { ids: [1, 2], known: [1, 3], paged: true });
  detail.value = snapshot([3, 4]);
  await flush();
  assert.deepEqual(options(), [3]);
  requests[1].resolve({ items: [space(4)], next_cursor: null });
  await flush();
  requests[0].resolve({ items: [space(2)], next_cursor: null });
  await flush();
  assert.deepEqual(options(), [3, 4]);
});

test('lookup failure preserves current authorized options and the original filter selection', async t => {
  const { requests, options, state } = setup(t, { ids: [2, 3], known: [1, 2], paged: true });
  requests[0].reject(new Error('directory unavailable'));
  await flush();
  assert.deepEqual(options(), [2]);
  assert.deepEqual(state.spaceFilter.value, [2, 3]);
});
