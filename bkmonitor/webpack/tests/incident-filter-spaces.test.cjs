const assert = require('node:assert/strict');
const test = require('node:test');
const vue = require('../src/trace/node_modules/vue');
const { loadComponent } = require('./helpers/incident-entry-harness.cjs');

const space = id => ({ id, bk_biz_id: id, name: String(id), space_name: String(id) });
const snapshot = ids => ({ current_snapshot: { bk_biz_ids: ids.map(id => ({ bk_biz_id: id })) } });

function setup(t, { ids, known, imports = {} }) {
  const store = vue.reactive({ bizList: known.map(space) });
  const window = { space_list: store.bizList };
  const detail = vue.shallowRef(snapshot(ids));
  const app = vue.createApp({});
  app.provide('incidentDetail', detail);
  const component = loadComponent('failure-handle/filter-search-main.tsx', {
    '../../../store/modules/app': { useAppStore: () => store },
    'monitor-api/modules/incident': {},
    '../../common/constant': {},
    './filter-search-input': {},
    'bkui-vue': {},
    ...imports,
  }, window);
  const scope = vue.effectScope();
  const state = scope.run(() => app.runWithContext(() => component.setup({}, { emit() {} })));
  t.after(() => scope.stop());
  function updateDirectory(ids) {
    window.space_list = ids.map(space);
    store.bizList = window.space_list;
  }
  return { detail, state, updateDirectory, options: () => state.spaceDataList.value.map(row => row.id) };
}

test('late directory updates the open incident filter without another snapshot', t => {
  const { updateDirectory, options } = setup(t, { ids: [1, 2, 3], known: [1] });
  assert.deepEqual(options(), [1]);
  updateDirectory([1, 2, 4]);
  assert.deepEqual(options(), [1, 2]);
});
