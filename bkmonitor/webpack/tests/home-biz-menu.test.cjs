const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const { setup, space } = require('./helpers/space-directory-harness.cjs');

const filename = 'src/monitor-pc/pages/home/new-home/components/home-biz-list.tsx';
const { outputText } = ts.transpileModule(readFileSync(path.join(__dirname, '..', filename), 'utf8'), {
  fileName: filename,
  compilerOptions: {
    module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019, experimentalDecorators: true,
    jsx: ts.JsxEmit.React, jsxFactory: 'h',
  },
});
const evaluate = new Function('require', 'exports', 'window', 'h', 'setTimeout', outputText);
const tick = () => new Promise(resolve => setImmediate(resolve));
const page = (items, next_cursor = null) => ({ items, next_cursor });
const makeRow = (id, name) => ({ ...space(id, name), id });

function findNode(node, match) {
  if (!node || typeof node !== 'object') return;
  if (match(node)) return node;
  return node.children?.flat(Infinity).map(child => findNode(child, match)).find(Boolean);
}

function fixture(props = {}) {
  const context = setup();
  const modules = {
    'vue-property-decorator': require('vue-property-decorator'),
    'vue-tsx-support': require('vue-tsx-support'),
    'monitor-common/utils/space-directory': context.directory,
    'monitor-common/utils/utils': { Debounce: () => () => {} },
    '../../../../common/constant': { SPACE_TYPE_MAP: {} },
    '../../../../components/biz-select/list': { default: 'space-rows', ETagsType: { BCS: 'bcs' } },
  };
  const result = {};
  const h = (type, props, ...children) => ({ type, props, children });
  evaluate(key => modules[key] || {}, result, context.window, h, () => {});
  const vm = new result.default({ propsData: { remote: true, ...props } });
  vm.$t = vm.$tc = value => value;
  vm.$store = { getters: { bizId: 2 } };
  context.window.cc_biz_id = 2;
  vm.$el = { getBoundingClientRect: () => ({ width: 380 }) };
  vm.$refs.homePopoverRef = { instance: { state: { isVisible: true }, popper: { querySelector: () => ({ style: {} }) } } };
  const menu = () => vm.$options.render.call(vm).children[0].props['tippy-options'];
  const groups = () => {
    const rows = findNode(vm.$options.render.call(vm), node => node.type === 'space-rows');
    return rows.props.list.map(group => [group.name, group.children.map(row => row.id)]);
  };
  const ids = () => groups().flatMap(([, values]) => values);
  return { vm, ...context, groups, ids, open: () => menu().onShow(), close: () => menu().onHide() };
}

test('recent alarms retains visible rows, outstanding work and cursor when Add business is reopened', async () => {
  const f = fixture();
  f.open();
  f.close();
  f.open();
  assert.equal(f.normal.length, 1);
  const first = Array.from({ length: 20 }, (_, i) => makeRow(i + 1));
  f.normal[0].resolve(page(first, 'second'));
  await tick();
  assert.equal(f.ids().length, 20);
  f.close();
  f.vm.excludeIds = [3];
  f.open();
  assert.deepEqual(f.ids(), first.map(r => r.id).filter(id => id !== 3));
  assert.equal(f.normal.length, 1);
  f.vm.handleScroll({ target: { scrollHeight: 100, clientHeight: 100, scrollTop: 0 } });
  assert.equal(f.normal[1].params.cursor, 'second');
  f.normal[1].reject(new Error('unavailable'));
  await tick();
  const retry = findNode(f.vm.$options.render.call(f.vm),
    node => node.type === 'button' && node.children.includes('部分空间未能确认，请重试'));
  assert.ok(retry);
  retry.props.onClick();
  assert.equal(f.normal[2].params.cursor, 'second');
  f.normal[2].resolve(page([makeRow(21)]));
  await tick();
  assert.equal(f.ids().at(-1), 21);
});

test('search keeps server relevance ahead of pins, and clearing it restores the grouped list synchronously', async () => {
  const f = fixture({ stickyList: ['bkcc__27'], excludeIds: [99] });
  f.vm.commonListIds = [18, 19];
  f.open();
  f.normal[0].resolve(page([makeRow(1), makeRow(27), makeRow(18), makeRow(19)]));
  await tick();
  for (const request of f.normal.slice(1)) request.resolve(page([]));
  await tick();
  assert.deepEqual(f.groups(), [['置顶', [27]], ['常用的', [18, 19]], ['', [1]]]);
  f.vm.handleBizSearch('  BJ  ');
  const req = f.normal.at(-1);
  assert.equal(req.params.query, 'bj');
  req.resolve(page([makeRow(99, '北京'), makeRow(88, '北郊'), makeRow(27, '北京市'), makeRow(19, '北郊项目')]));
  await tick();
  assert.deepEqual(f.groups(), [['', [88, 27, 19]]]);
  f.vm.handleBizSearch('late');
  const late = f.normal.at(-1);
  const count = f.normal.length;
  f.vm.handleBizSearch('');
  assert.deepEqual(f.ids(), [27, 18, 19, 1]);
  assert.equal(f.normal.length, count);
  late.resolve(page([makeRow(66)]));
  await tick();
  assert.deepEqual(f.ids(), [27, 18, 19, 1]);
});

test('a new business context does not reuse the previous Add business directory', async () => {
  const f = fixture();
  f.open(); f.normal[0].resolve(page([makeRow(17)])); await tick(); f.close();
  f.vm.$store.getters.bizId = f.window.cc_biz_id = 9;
  f.open();
  assert.deepEqual(f.ids(), []);
  assert.equal(f.normal.length, 2);
  f.normal[1].resolve(page([makeRow(81)])); await tick();
  assert.deepEqual(f.ids(), [81]);
});

test('a complete local menu ranks the displayed business ID and pinyin across default groups', () => {
  const data = [
    makeRow(27, '北京项目'), makeRow(7, '北京'), makeRow(77, '备用'),
    { ...makeRow(-7, '外部'), space_type_id: 'bkci', space_id: 'project-x', space_uid: 'bkci__project-x' },
  ];
  Object.assign(data[0], { py_text: 'beijingxiangmu', pyf_text: 'bjxm' });
  Object.assign(data[1], { py_text: 'beijing', pyf_text: 'bj' });
  const f = fixture({ remote: false, bizList: data, stickyList: [data[0].space_uid] });
  f.open();
  for (const [query, expected] of [['bj', [7, 27]], ['BEIJING', [7, 27]], ['7', [7, 27, 77]], ['#7', [7]], ['-7', [-7]], ['project-x', [-7]]]) {
    f.vm.handleBizSearch(query);
    assert.deepEqual(f.ids(), expected, query);
  }
  assert.equal(f.normal.length, 0);
});
