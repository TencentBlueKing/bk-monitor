const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const { setup, space, transpile } = require('./helpers/space-directory-harness.cjs');

function compile(filename) {
  const { outputText } = ts.transpileModule(readFileSync(path.join(__dirname, '..', filename), 'utf8'), {
    fileName: filename,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2019, experimentalDecorators: true,
      jsx: ts.JsxEmit.React, jsxFactory: 'h',
    },
  });
  return new Function('require', 'exports', 'window', 'h', 'setTimeout', outputText);
}
const evaluate = compile('src/monitor-pc/pages/home/new-home/components/home-biz-list.tsx');
const evaluateList = compile('src/monitor-pc/components/biz-select/list.tsx');
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const tick = () => new Promise(resolve => setImmediate(resolve));
const page = (items, next_cursor = null) => ({ items, next_cursor });
const makeRow = (id, name) => ({ ...space(id, name), id });

function findNode(node, match) {
  if (!node || typeof node !== 'object') return;
  if (match(node)) return node;
  return node.children?.flat(Infinity).map(child => findNode(child, match)).find(Boolean);
}

function fixture(props = {}, realTimers = false) {
  const context = setup();
  const idle = new Map();
  let nextIdle = 0;
  context.window.requestIdleCallback = callback => {
    idle.set(++nextIdle, callback);
    return nextIdle;
  };
  context.window.cancelIdleCallback = key => idle.delete(key);
  const Vue = require('vue');
  const store = Vue.observable({ getters: { bizId: 2, userName: 'fixture', isSuperUser: false } });
  const route = Vue.observable({ path: '/home' });
  const modules = {
    'vue-property-decorator': require('vue-property-decorator'),
    'vue-tsx-support': require('vue-tsx-support'),
    'monitor-common/utils/space-directory': context.directory,
    'monitor-common/utils/utils': realTimers ? transpile('monitor-common/utils/utils.js', {}, context.window) : { Debounce: () => () => {} },
    '../../../../common/constant': { SPACE_TYPE_MAP: {} },
    '../../mixins/userStoreConfig': { default: require('vue') },
    '../../common/constant': { SPACE_TYPE_MAP: {} },
  };
  const result = {};
  const h = (type, props, ...children) => ({ type, props, children });
  const resolve = key => modules[key] || {};
  const list = {};
  evaluateList(resolve, list, context.window, h, setTimeout);
  modules['../../../../components/biz-select/list'] = list;
  evaluate(resolve, result, context.window, h, realTimers ? setTimeout : () => {});
  const vm = new result.default({
    propsData: { remote: true, ...props },
    beforeCreate() {
      this.$store = store;
      this.$route = route;
    },
  });
  vm.$t = vm.$tc = value => value;
  context.window.cc_biz_id = 2;
  vm.$el = { getBoundingClientRect: () => ({ width: 380 }) };
  vm.$refs.homePopoverRef = { instance: { state: { isVisible: true }, popper: { querySelector: () => ({ style: {} }) } } };
  const menu = () => vm.$options.render.call(vm).children[0].props['tippy-options'];
  const listProps = () => findNode(vm.$options.render.call(vm), node => node.type === list.default).props;
  const groups = () => listProps().list.map(group => [group.name, group.children.map(row => row.id)]);
  const content = () => list.default.options.render.call({ ...listProps(), $t: vm.$t, $tc: vm.$tc });
  const status = () => {
    if (findNode(content(), node => node.props?.role === 'status')) return 'loading';
    if (findNode(content(), node => node.props?.type === 'search-empty')) return 'empty';
    return 'rows';
  };
  const ids = () => groups().flatMap(([, values]) => values);
  return { vm, ...context, idle, groups, ids, status, open: () => menu().onShow(), close: () => menu().onHide() };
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

test('a complete local menu ranks the displayed business ID and pinyin across default groups', async () => {
  const data = [
    makeRow(27, '北京项目'), makeRow(7, '北京'), makeRow(77, '备用'),
    makeRow(8, '#7'),
    { ...makeRow(-7, '外部'), space_type_id: 'bkci', space_id: 'project-x', space_uid: 'bkci__project-x' },
  ];
  Object.assign(data[0], { py_text: 'beijingxiangmu', pyf_text: 'bjxm' });
  Object.assign(data[1], { py_text: 'beijing', pyf_text: 'bj' });
  const f = fixture({ remote: false, bizList: data, stickyList: [data[0].space_uid] });
  f.open();
  for (const [query, expected] of [['bj', [7, 27]], ['BEIJING', [7, 27]], ['7', [7, 27, 77, 8]], ['#7', [7, 8]], ['-7', [-7]], ['project-x', [-7]]]) {
    f.vm.handleBizSearch(query);
    await tick();
    assert.deepEqual(f.ids(), expected, query);
  }
  assert.equal(f.normal.length, 0);
});


test('Add business shows loading until the first response and throughout the real search debounce and request', async () => {
  const f = fixture({}, true);
  f.open();
  assert.equal(f.status(), 'loading');
  f.normal[0].resolve(page([makeRow(17, '北京')]));
  await tick();
  assert.equal(f.status(), 'rows');
  f.vm.handleBizSearch('none');
  assert.equal(f.status(), 'loading');
  assert.equal(f.normal.length, 1);
  await wait(320);
  assert.equal(f.normal.length, 2);
  assert.equal(f.status(), 'loading');
  f.normal[1].resolve(page([]));
  await tick();
  assert.equal(f.status(), 'empty');
  f.vm.handleBizSearch('stale');
  f.vm.handleBizSearch('');
  assert.equal(f.status(), 'rows');
  await wait(320);
  assert.equal(f.normal.length, 2);
});

test('a delayed blur and focus apply only to the opening that scheduled them', async () => {
  const f = fixture({}, true);
  let hides = 0, focuses = 0;
  f.vm.$refs.homePopoverRef.hideHandler = () => { hides++; f.close(); };
  f.vm.$refs.menuSearchInput = { focus: () => focuses++ };
  f.open();
  f.vm.handleSearchBlur();
  f.close();
  f.open();
  f.normal[0].resolve(page([makeRow(17)]));
  await wait(225);
  assert.equal(hides, 0);
  assert.equal(focuses, 1);
  assert.equal(f.vm.showBizList, true);
  f.vm.handleSearchBlur();
  await wait(225);
  assert.equal(hides, 1);
  assert.equal(f.vm.showBizList, false);
});

test('recent alarms invalidates only used directories and joins idle reads after a scope change', async () => {
  const f = fixture();
  f.vm.$store.getters.bizId = 7;
  await tick();
  assert.equal(f.idle.size, 0);
  assert.equal(f.normal.length, 0);
  f.open();
  f.normal[0].resolve(page([makeRow(17)]));
  await tick();
  f.close();
  f.vm.$store.getters.bizId = 8;
  await tick();
  assert.deepEqual(f.vm.pages.items.map(row => row.id), []);
  assert.deepEqual(f.ids(), []);
  assert.equal(f.normal.length, 1);
  assert.equal(f.idle.size, 1);
  const runIdle = () => {
    const [callback] = f.idle.values();
    f.idle.clear();
    callback();
  };
  runIdle();
  assert.equal(f.normal.length, 2);
  f.open();
  assert.equal(f.normal.length, 2);
  f.normal[1].resolve(page([makeRow(81)]));
  await tick();
  assert.deepEqual(f.ids(), [81]);
  f.close();
  f.vm.$store.getters.isSuperUser = true;
  await tick();
  assert.equal(f.idle.size, 1);
  const obsoleteIdle = [...f.idle.values()][0];
  f.open();
  assert.equal(f.normal.length, 3);
  assert.equal(f.idle.size, 0);
  obsoleteIdle();
  assert.equal(f.normal.length, 3);
  f.close();
  f.vm.$route.path = '/other';
  await tick();
  runIdle();
  f.open();
  assert.equal(f.normal.length, 4);
  f.normal[3].resolve(page([makeRow(91)]));
  await tick();
  f.normal[2].resolve(page([makeRow(41)]));
  await tick();
  assert.deepEqual(f.ids(), [91]);
  f.close();
  f.vm.$store.getters.bizId = 10;
  await tick();
  assert.equal(f.idle.size, 1);
  const onIdle = [...f.idle.values()][0];
  f.vm.$destroy();
  onIdle();
  assert.equal(f.normal.length, 4);
});
