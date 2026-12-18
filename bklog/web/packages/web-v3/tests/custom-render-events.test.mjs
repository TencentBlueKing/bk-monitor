/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { h } from 'vue';
const require = createRequire(import.meta.url);
const { parse } = require('@babel/parser');
const root = new URL('../src/features/retrieval/workbench/', import.meta.url);
// Execute the real render callbacks with native Vue3 h; do not invoke persistence handlers.
function method(file, name, dependencies = {}) {
  const source = readFileSync(new URL(file, root), 'utf8').match(/<script[^>]*>([\s\S]*?)<\/script>/)[1];
  const ast = parse(source, { sourceType: 'module', plugins: ['jsx'] });
  const options = ast.program.body.find(node => node.type === 'ExportDefaultDeclaration').declaration;
  const methods = options.properties.find(node => node.key?.name === 'methods').value;
  const member = methods.properties.find(node => node.key?.name === name);
  return new Function(
    'createVNode',
    ...Object.keys(dependencies),
    `return ({${source.slice(member.start, member.end)}}).${name}`,
  )(h, ...Object.values(dependencies));
}
for (const updated of [false, true]) {
  test(`field configuration ${updated ? 'result' : 'toolbar'} tab preserves props and operation events`, () => {
    const control = { props: ['configItem', 'hasMoreIcon'], render: () => null };
    const render = method(`result-comp/${updated ? 'update/' : ''}fields-setting.vue`, 'renderHeader', {
      fieldsSettingOperate: control,
    });
    const calls = [];
    const owner = {
      handleLeftOperateChange: (...args) => calls.push(['operate', ...args]),
      setPopperInstance: (...args) => calls.push(['popover', ...args]),
    };
    const row = { id: 17, name: 'test-config' };
    for (const index of [0, 1]) {
      const node = render.call(
        owner,
        () => {
          throw Error('legacy render helper must not be used');
        },
        row,
        index,
      );
      assert.equal(node.props.configItem, row);
      assert.equal(row.index, index);
      assert.equal(node.props.props, undefined);
      assert.equal(node.props.on, undefined);
      if (updated) assert.equal(node.props.hasMoreIcon, index !== 0);
      node.props.onOperateChange('click', row);
      if (!updated) node.props.onSetPopperInstance(false);
    }
    assert.equal(calls.filter(call => call[0] === 'operate').length, 2);
    assert.ok(calls.every(call => call[0] !== 'operate' || call[2] === row));
    if (!updated)
      assert.deepEqual(
        calls.filter(call => call[0] === 'popover'),
        [
          ['popover', false],
          ['popover', false],
        ],
      );
  });
}
test('clustering selection header forwards indeterminate and disabled states and selection event', () => {
  const render = method('search-result-panel/log-clustering/data-fingerprint.vue', 'renderHeader', {
    fingerSelectColumn: { render: () => null },
  });
  for (const value of [0, 1, 2]) {
    let selected;
    const node = render.call({
      checkValue: value,
      fingerList: value ? [{}] : [],
      handleSelectionChange: state => {
        selected = state;
      },
    });
    assert.equal(node.props.value, value);
    assert.equal(node.props.disabled, value === 0);
    node.props.onChange(true);
    assert.equal(selected, true);
    assert.equal(node.props.on, undefined);
  }
});
test('clustering owner and remark filters retain field state, toggle and submit callbacks', () => {
  const file = 'search-result-panel/log-clustering/data-fingerprint.vue';
  for (const kind of ['User', 'Remark']) {
    const calls = [];
    const key = kind === 'User' ? 'owner' : 'remark';
    const selected = ['all'];
    const options = [{ id: 'all', name: 'All' }];
    const state = {
      [key + 'Select']: selected,
      [key + 'List']: options,
      ownerLoading: true,
      ['handle' + kind + 'SelectChange']: value => calls.push(['selected', value]),
      ['handle' + kind + 'Submit']: value => calls.push(['submit', value]),
      ['handleToggle' + kind + 'Select']: value => calls.push(['toggle', value]),
    };
    const render = method(file, `render${kind}Header`, { ClusterFilter: { render: () => null } });
    const node = render.call(state, undefined, { column: { label: kind } });
    assert.equal(node.props.title, kind);
    assert.equal(node.props.select, selected);
    assert.equal(node.props.selectList, options);
    assert.equal(node.props.isActive, false);
    assert.equal(node.props.props, undefined);
    assert.equal(node.props.on, undefined);
    if (kind === 'Remark') {
      assert.equal(node.props.searchable, false);
      assert.equal(node.props.compact, true);
    } else assert.equal(node.props.loading, true);
    node.props.toggle(true);
    node.props.onSelected('one');
    node.props.onSubmit(['one']);
    assert.deepEqual(calls, [
      ['toggle', true],
      ['selected', 'one'],
      ['submit', ['one']],
    ]);
    state[key + 'Select'] = ['one'];
    assert.equal(render.call(state, undefined, { column: { label: kind } }).props.isActive, true);
  }
});

test('controlled clustering submits one normalized request per confirm, never on selection or close', () => {
  const file = 'search-result-panel/log-clustering/data-fingerprint.vue';
  const requests = [];
  let loads = 0;
  const state = {
    requestData: { owners: [], owner_config: 'all', remark_config: 'all' },
    getUserList: () => loads++,
    $emit: (...args) => requests.push(args),
  };
  const toggle = method(file, 'handleToggleUserSelect').bind(state);
  const select = method(file, 'handleUserSelectChange').bind(state);
  const submit = method(file, 'handleUserSubmit').bind(state);
  toggle(true);
  select(['all', 'no_owner', 'sample']);
  const draft = state.ownerSelect;
  toggle(false);
  assert.equal(loads, 1);
  assert.deepEqual(requests, []);
  assert.deepEqual(state.ownerSelect, ['all']);
  submit(draft);
  select(['sample', 'all']);
  submit(state.ownerSelect);
  method(file, 'handleRemarkSelectChange').call(state, ['all', 'remarked']);
  method(file, 'handleRemarkSubmit').call(state, state.remarkSelect);
  assert.deepEqual(requests, [
    ['handle-finger-operate', 'requestData', { owner_config: 'no_owner', owners: ['sample'] }, true],
    ['handle-finger-operate', 'requestData', { owner_config: 'all', owners: [] }, true],
    ['handle-finger-operate', 'requestData', { remark_config: 'remarked' }, true],
  ]);
});

test('index-set tag header binds Vue 3 events, retains numeric IDs and maps all to an empty filter', () => {
  const file = '../../index-sets/log-collection/collection-item/index.vue';
  const calls = [];
  const state = {
    filterLabelList: [{ id: 0, name: 'Sample' }], tagSelect: ['all'], tagsData: { tags: [] },
    handleFilterChange: value => calls.push([...value.tags]),
  };
  for (const name of ['handleTagSelectChange', 'handleTagSubmit', 'handleToggleTagSelect']) {
    state[name] = method(file, name).bind(state);
  }
  const render = method(file, 'renderTagsHeader', { ControlledHeaderFilter: { render: () => null } });
  const header = () => render.call(state, h, { column: { label: 'Tag' } }).props;
  header().toggle(true);
  header().onSelected(['all', 0]);
  assert.deepEqual(header().select, [0]);
  assert.equal(header().isActive, true);
  assert.deepEqual(calls, []);
  header().onSubmit(header().select);
  header().onSelected([0, 'all']);
  header().onSubmit(header().select);
  assert.deepEqual(calls, [[0], []]);
});
