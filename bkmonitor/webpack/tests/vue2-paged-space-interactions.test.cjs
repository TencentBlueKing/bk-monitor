const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const text = value => value;
const tick = () => new Promise(resolve => setImmediate(resolve));
const space = (id, name = String(id)) => ({
  bk_biz_id: id,
  space_name: name,
  space_type_id: 'bkcc',
  space_id: String(id),
  space_uid: 'bkcc__' + id,
});
const page = (items = [], partial = false, next_cursor = null) => ({ items, partial, next_cursor });
const code = new Map();
function load(file, modules, win, schedule) {
  if (!code.has(file)) {
    const src = readFileSync(path.join(__dirname, '../src', file), 'utf8');
    const { outputText } = ts.transpileModule(src, {
      fileName: file,
      compilerOptions: {
        module: ts.ModuleKind.CommonJS,
        target: ts.ScriptTarget.ES2022,
        experimentalDecorators: true,
        jsx: ts.JsxEmit.React,
        jsxFactory: 'h',
      },
    });
    code.set(file, new Function('require', 'exports', 'window', 'h', 'setTimeout', outputText));
  }
  const exports = {};
  const h = (type, props, ...children) => ({ type, props, children: children.flat(Infinity) });
  code.get(file)(id => modules[id] || {}, exports, win, h, schedule);
  return exports;
}
function find(node, match) {
  if (node && match(node)) return node;
  return node?.children?.map(child => find(child, match)).find(Boolean);
}
function fixture(api, isSuperUser = false) {
  let idleId = 0;
  const idle = new Map();
  const win = {
    i18n: { tc: text },
    cc_biz_id: 3,
    space_list_page_supported: true,
    requestIdleCallback(callback) {
      idle.set(++idleId, callback);
      return idleId;
    },
    cancelIdleCallback(id) {
      idle.delete(id);
    },
  };
  const decorator = () => () => {};
  const emit = event => (_target, _key, descriptor) => {
    const method = descriptor.value;
    descriptor.value = function (...args) {
      const result = method.apply(this, args);
      this.$emit(event, result);
      return result;
    };
  };
  const calls = [];
  const timers = [];
  const query = kind => async params => {
    assert.equal(params.mode, 'page');
    calls.push({ kind, ...params });
    return api(params, kind);
  };
  const deps = {
    'vue-property-decorator': {
      Component: c => c,
      Emit: emit,
      Inject: decorator,
      Mixins: () => class {},
      Prop: decorator,
      Ref: decorator,
      Watch: decorator,
    },
    'vue-tsx-support': { Component: class {} },
    'monitor-common/utils': { Debounce: decorator },
    'monitor-common/utils/utils': { Debounce: decorator },
    'monitor-api/modules/commons': { listSpaces: query('allowed') },
    'monitor-api/modules/home': { bizWithAlertStatistics: query('alert') },
    'bk-magic-vue/lib/utils/pinyin': { default: { isSupported: () => false } },
    '../../common/constant': { SPACE_FIRST_CODE_COLOR_MAP: { default: {} }, SPACE_TYPE_MAP: { default: {} } },
    './utils': { SPACE_TYPE_MAP: { default: {} } },
  };
  const get = file =>
    load(
      file,
      deps,
      win,
      file === 'monitor-common/utils/space-directory.ts'
        ? setTimeout
        : (callback, delay) => timers.push({ callback, delay })
    );
  deps['monitor-common/utils/space-directory'] = get('monitor-common/utils/space-directory.ts');
  const List = get('monitor-pc/components/biz-select/list.tsx');
  deps['../biz-select/list'] = deps['./list'] = List;
  const BizSelect = get('monitor-pc/components/biz-select/biz-select.tsx');
  deps['../../components/biz-select/biz-select'] = BizSelect;
  const store = { getters: { bizList: [{ ...space(3), id: 3 }] }, state: { app: { isSuperUser } }, commit() {} };
  function create(C, props) {
    const c = new C();
    for (const key of Object.getOwnPropertyNames(C.prototype)) {
      if (key !== 'constructor' && typeof Object.getOwnPropertyDescriptor(C.prototype, key).value === 'function') {
        c[key] = c[key].bind(c);
      }
    }
    return Object.assign(c, { $store: store, $t: text, $tc: text, $nextTick: fn => fn() }, props);
  }
  const c = create(get('monitor-pc/components/space-select/space-select.tsx').default, {
    remote: true,
    value: [],
    currentSpace: null,
    multiple: true,
    spaceList: [],
    $bkPopover: () => ({}),
  });
  const warning = () =>
    find(c.render(), node => node.type === 'button' && node.children.includes('部分空间未能确认，请重试'));
  return {
    c,
    calls,
    idle,
    warning,
    dashboard() {
      deps['../../../components/biz-select/biz-select'] = BizSelect;
      const $route = { path: '/grafana', meta: {} };
      const aside = create(get('monitor-pc/pages/grafana/dashboard-container/dashboard-aside.tsx').default, {
        $route,
        authority: {},
        authorityMap: {},
        bizIdList: [],
        spaceStickyList: ['bkcc__7'],
      });
      store.getters.bizId = 3;
      const props = find(aside.render(), node => node.type === BizSelect.default).props;
      const selected = [];
      const select = create(BizSelect.default, {
        ...props,
        isShowCommon: true,
        commonListIds: [101],
        $route,
        $el: { getBoundingClientRect: () => ({ width: 380 }) },
        popoverRef: { instance: { hide() {}, popper: { querySelector: () => ({ style: {} }) } } },
        typeListRef: {},
        $emit: (_event, id) => selected.push(id),
      });
      const popup = () => find(select.render(), node => node.type === 'bk-popover').props['tippy-options'];
      const input = () => find(select.render(), node => node.type === 'bk-input').props;
      const apply = select.applyBizSearch;
      let flush = () => {};
      select.applyBizSearch = version => {
        flush = () => apply(version);
      };
      return {
        select,
        selected,
        open: () => popup().onShow(),
        close: () => popup().onHide(),
        type: key => input()['on-change'](key),
        flush: () => flush(),
        enter: () => input()['on-enter'](select.keyword),
        groups: () => select.bizListFilter.map(g => [g.name, g.children.map(row => row.id)]),
        button: label => find(select.render(), node => node.type === 'button' && node.children.includes(label)),
        loading: () => !!find(select.render(), node => node.props?.role === 'status'),
        blur: () => input()['on-blur'](),
        flushBlur: () => timers.filter(timer => timer.delay === 200).forEach(timer => timer.callback()),
      };
    },
    authorization(iam = {}) {
      const selections = [];
      deps['monitor-api/modules/iam'] = {
        getAuthorizerByBiz: async () => '',
        getAuthorizerList: async () => [],
        getByAction: async () => [],
        getExternalPermissionList: async params => {
          selections.push(params.bk_biz_id);
          return [];
        },
        ...iam,
      };
      const parent = create(get('monitor-pc/pages/authorization-list/authorization-list.tsx').default);
      const props = find(parent.render(), node => node.type === BizSelect.default).props;
      const select = create(BizSelect.default, {
        ...props,
        showBizList: true,
        stickyList: [],
        storage: { set() {} },
        popoverRef: { instance: { hide() {} } },
        $emit: (_event, value) => {
          props.onChange(value);
          if (select.value !== parent.bizId) {
            select.value = parent.bizId;
            select.valueChange();
          }
        },
      });
      const click = id => {
        const listProps = find(select.render(), node => node.type === List.default).props;
        const list = create(List.default, { ...listProps, $emit: (_event, value) => listProps.onSelected(value) });
        find(list.render(), node => node.props?.['data-space-id'] === id).props.onClick();
      };
      return { parent, select, click, selections };
    },
  };
}

test('the retry button rechecks only unresolved selected IDs even when they have cached names', async () => {
  let pass = 0;
  const f = fixture(params => {
    if (!params.bk_biz_ids) return page();
    if (pass === 0) return page([space(7, 'old'), space(8), space(9)]);
    if (pass === 1) return page([space(8), space(9)], true);
    if (pass === 2) throw new Error('unavailable');
    return page([space(7, 'new')], true);
  });
  f.c.value = [7, 8, 9];
  f.c.created();
  await tick();
  pass++;
  f.c.handleMousedown();
  await tick();
  for (const expectedWarning of [true, false]) {
    pass++;
    assert.ok(f.warning());
    const before = f.calls.length;
    f.warning().props.onClick();
    await tick();
    assert.deepEqual(
      f.calls.slice(before).map(call => call.bk_biz_ids),
      ['7']
    );
    assert.equal(!!f.warning(), expectedWarning);
  }
  assert.match(f.c.valueStr, /new/);
});

test('adding a page option during selected-ID verification preserves the retry for still-selected IDs', async () => {
  let pending;
  const { c, calls, warning } = fixture(params => {
    if (!params.bk_biz_ids) return page([space(8)]);
    return pending || page(params.bk_biz_ids.split(',').map(id => space(Number(id))));
  });
  c.value = [7, 9];
  c.created();
  await tick();
  let reject;
  pending = new Promise((_resolve, fail) => {
    reject = fail;
  });
  c.handleMousedown();
  await tick();
  c.handleSelectOption(c.pagination.data.find(row => row.id === 8));
  reject(new Error('verification failed'));
  pending = null;
  await tick();
  assert.ok(warning());
  const before = calls.length;
  warning().props.onClick();
  await tick();
  assert.deepEqual(
    calls.slice(before).map(call => call.bk_biz_ids),
    ['7,9']
  );
  assert.deepEqual(new Set(c.selectedRows.map(row => row.id)), new Set([7, 8, 9]));
  assert.ok(!warning());
});

test('a delayed verification updates retained IDs and leaves removed IDs and closed sessions alone', async () => {
  let pending;
  const { c } = fixture(params =>
    params.bk_biz_ids ? pending || page([space(7, 'old'), space(9)]) : page([space(8)])
  );
  c.value = [7, 9];
  c.$emit = () => {};
  c.created();
  await tick();
  let complete;
  pending = new Promise(resolve => {
    complete = resolve;
  });
  c.handleMousedown();
  await tick();
  c.handleSelectOption(c.pagination.data.find(row => row.id === 8));
  c.handleSelectOption(c.pagination.data.find(row => row.id === 9));
  complete(page([space(7, 'new'), space(9, 'removed')]));
  await tick();
  assert.deepEqual(new Set(c.selectedRows.map(row => row.id)), new Set([7, 8]));
  assert.match(c.valueStr, /new/);
  assert.ok(!c.localSpaceList.some(row => row.id === 9));
  pending = new Promise(resolve => {
    complete = resolve;
  });
  const lookup = c.resolveSelection(c.localValue, true);
  await c.handlePopoverHidden();
  complete(page([space(7, 'late')]));
  await lookup;
  assert.match(c.valueStr, /new/);
  assert.ok(!c.selectedRows.some(row => row.space_name === 'late'));
});

test('an incomplete alert lookup retries outstanding IDs through view permission before alert visibility', async () => {
  let adminGranted = false;
  const { c, calls, warning } = fixture((params, kind) => {
    if (!params.bk_biz_ids) return page();
    if (kind === 'allowed') return page(adminGranted ? [space(8)] : []);
    return page([{ bk_biz_id: 7, bk_biz_name: 'received', has_data: true }], true);
  });
  c.value = [7, 8];
  c.hasAuthApply = true;
  c.created();
  await tick();
  c.handleMousedown();
  await tick();
  assert.ok(warning());
  const before = calls.length;
  adminGranted = true;
  warning().props.onClick();
  await tick();
  assert.deepEqual(
    calls.slice(before).map(call => [call.kind, call.bk_biz_ids]),
    [['allowed', '8']]
  );
  assert.ok(!warning());
  assert.equal(c.localSpaceList.find(row => row.id === 7).noAuth, true);
  assert.equal(c.localSpaceList.find(row => row.id === 8).noAuth, undefined);
});

test('closing drops page rows and rendered options; reopening after a failed request cannot select an old result', async () => {
  let fail = false;
  const { c } = fixture(params => {
    if (params.bk_biz_ids) return page([space(8, 'selected')]);
    if (fail) throw new Error('unavailable');
    return page([space(7), space(8, 'selected')]);
  });
  c.value = [8];
  c.needAuthorityOption = true;
  c.created();
  await tick();
  c.handleMousedown();
  await tick();
  assert.deepEqual(
    c.pagination.data.map(row => row.id),
    [-1, 8, 7]
  );
  await c.handlePopoverHidden();
  assert.deepEqual(
    c.localSpaceList.map(row => row.id),
    [8]
  );
  assert.deepEqual(c.pagination.data, []);
  assert.equal(c.pagination.count, 0);
  assert.equal(c.valueStr, 'selected');
  fail = true;
  c.handleMousedown();
  await tick();
  assert.ok(c.pagination.data.some(row => row.id === -1));
  assert.equal(
    find(c.render(), node => node.props?.['data-space-id'] === 7),
    undefined
  );
  c.highlightId = 7;
  c.handleSearchEnter('');
  assert.deepEqual(c.localValue, [8]);
});

test('the alarm or incident option follows the active tab after closing and reopening the menu', async () => {
  const { c } = fixture(() => page());
  c.value = [-1];
  c.needAuthorityOption = true;
  c.needAlarmOption = true;
  c.created();
  c.handleMousedown();
  await tick();
  await c.handlePopoverHidden();
  c.needIncidentOption = true;
  c.handleWatchNeedIncidentOption();
  c.handleMousedown();
  await tick();
  assert.equal(c.pagination.data.find(row => row.id === -2).name, '-我有故障的空间-');
  c.value = [-2];
  c.valueChanged(c.value);
  await c.handlePopoverHidden();
  c.needIncidentOption = false;
  c.handleWatchNeedIncidentOption();
  assert.equal(c.valueStr, '-我有告警的空间-');
});

test('a remote search highlights its first match, accepts Enter, and retains the highlight on continuation', async () => {
  const { c } = fixture(params =>
    params.query ? (params.cursor ? page([space(13)]) : page([space(11), space(12)], false, 'tail')) : page([space(7)])
  );
  c.handleMousedown();
  await tick();
  c.handleSearchChange('pinyin');
  await tick();
  assert.equal(c.highlightId, 11);
  c.handleSearchEnter('pinyin');
  assert.deepEqual(c.localValue, [11]);
  await c.moveHighlight(1);
  await c.loadDirectory(true);
  assert.equal(c.highlightId, 12);
});

test('switching external authorization through All reads aggregate records and skips single-business settings', async () => {
  const calls = [];
  const stub =
    (name, result) =>
    async ({ bk_biz_id: id }) => {
      calls.push([name, id]);
      return result(id);
    };
  const { parent } = fixture(() => page(), true).authorization({
    getExternalPermissionList: stub('records', id => [{ scope: id }]),
    getApplyRecordList: stub('approval', id => [{ scope: id }]),
    getByAction: stub('resources', id => [{ uid: String(id) }]),
    getAuthorizerList: stub('roles', id => ['role-' + id]),
    getAuthorizerByBiz: stub('member', id => 'member-' + id),
  });
  parent.$store.getters.bizId = 2;
  parent.created();
  await tick();
  assert.deepEqual(parent.bizCMDBRoleList, ['role-2']);
  parent.showMemberSelect();
  parent.showDialog({ action_id: 'view_grafana' });
  parent.handleBizChange(0);
  await tick();
  assert.deepEqual(
    calls.filter(([, id]) => id === 0).map(([name]) => name),
    ['records', 'resources']
  );
  assert.deepEqual(parent.totalListData, [{ scope: 0 }]);
  assert.deepEqual(parent.resourceList, [{ uid: '0' }]);
  assert.deepEqual(parent.bizCMDBRoleList, []);
  assert.equal(parent.memberSelect, '');
  assert.equal(parent.memberValue, '');
  assert.equal(parent.isEditMember || parent.visible, false);
  assert.equal(parent.rowData, null);
  parent.handleAngleTabChange('approval');
  await tick();
  assert.ok(calls.some(([name, id]) => name === 'approval' && id === 0));
  parent.handleBizChange(2);
  await tick();
  assert.deepEqual(parent.bizCMDBRoleList, ['role-2']);
  assert.equal(parent.memberSelect, 'member-2');
  assert.deepEqual(parent.resourceList, [{ uid: '2' }]);
});

test('late external authorization responses cannot overwrite a newer visit to the same business', async () => {
  const delayed = {};
  const hold = key =>
    new Promise(resolve => {
      delayed[key] = resolve;
    });
  let visit = 0;
  const { parent } = fixture(() => page(), true).authorization({
    getAuthorizerList: () => (visit === 1 ? hold('roles') : Promise.resolve(['new-role'])),
    getAuthorizerByBiz: () => (visit === 1 ? hold('member') : Promise.resolve('new-member')),
    getByAction: () => (visit === 1 ? hold('resources') : Promise.resolve([{ uid: 'new' }])),
    getExternalPermissionList: () => (visit === 2 ? hold('records') : Promise.resolve([{ visit }])),
  });
  visit = 1;
  parent.handleBizChange(2);
  await tick();
  visit = 2;
  parent.handleBizChange(0);
  visit = 3;
  parent.handleBizChange(2);
  await tick();
  delayed.records([{ visit: 2 }]);
  await tick();
  assert.deepEqual(parent.totalListData, [{ visit: 3 }]);
  delayed.roles(['old-role']);
  delayed.member('old-member');
  delayed.resources([{ uid: 'old' }]);
  await tick();
  assert.deepEqual(parent.bizCMDBRoleList, ['new-role']);
  assert.equal(parent.memberSelect, 'new-member');
  assert.deepEqual(parent.resourceList, [{ uid: 'new' }]);
});

test('dashboard reopens the same grouped menu and cursor without requesting its saved rows again', async () => {
  let resolvePage;
  const first = new Promise(resolve => {
    resolvePage = resolve;
  });
  const f = fixture(p => {
    if (p.space_uids) return page([space(7)]);
    if (p.include_demo) return page([space(101), { ...space(8), is_demo: true }]);
    if (p.cursor) return page([space(4)]);
    return first;
  });
  const d = f.dashboard();
  assert.equal(f.calls.length, 0);
  d.open();
  d.close();
  d.open();
  assert.equal(d.loading(), true);
  resolvePage(page([space(3)], false, 'more'));
  await tick();
  const groups = [
    ['置顶', [7]],
    ['常用的', [101]],
    ['', [8, 3]],
  ];
  assert.deepEqual(d.groups(), groups);
  assert.equal(d.loading(), false);
  d.close();
  d.open();
  assert.deepEqual(d.groups(), groups);
  assert.equal(d.select.demo.id, 8);
  assert.equal(d.select.highlightId, 3);
  assert.equal(d.button('加载更多'), undefined);
  await d.select.loadDirectory(true);
  d.close();
  d.open();
  assert.deepEqual(d.groups().at(-1)[1], [8, 3, 4]);
  assert.deepEqual(
    f.calls.map(p => p.cursor || p.space_uids || p.bk_biz_ids || 'first'),
    ['first', '101', 'bkcc__7', 'more']
  );
});

test('used dashboard selectors prefetch the default directory together on a new route', async () => {
  const requests = [];
  const f = fixture(params => {
    if (params.space_uids || params.include_demo) return page();
    return new Promise(resolve => requests.push(resolve));
  });
  const first = f.dashboard();
  const second = f.dashboard();
  first.open();
  second.open();
  assert.equal(requests.length, 1);
  requests[0](page([space(7)]));
  await tick();
  first.select.handleSearchType('bkci');
  first.close();
  second.close();
  for (const d of [first, second]) {
    d.select.$route.path = '/next';
    d.select.refreshDirectoryContext();
    assert.deepEqual(d.select.pages.items, []);
    assert.equal(d.select.searchTypeId, '');
  }
  assert.equal(f.idle.size, 2);
  assert.equal(requests.length, 2);
  for (const callback of f.idle.values()) callback();
  f.idle.clear();
  assert.equal(requests.length, 3);
  assert.equal(f.calls.at(-1).type, undefined);
  first.open();
  second.open();
  assert.equal(requests.length, 3);
  assert.ok(first.loading() && second.loading());
  requests[2](page([space(81)]));
  requests[1](page([space(41)]));
  await tick();
  assert.deepEqual(first.groups(), [['', [81]]]);
  assert.deepEqual(second.groups(), first.groups());
});

test('external authorization continues to read on open after a closed context change', async () => {
  const f = fixture(() => page());
  const { select } = f.authorization();
  await select.loadDirectory();
  select.showBizList = false;
  select.menu.close();
  select.$store.getters.bizId = 8;
  select.refreshDirectoryContext();
  assert.equal(f.idle.size, 0);
});

test('dashboard input, type and late results cannot replace the current keyboard selection', async () => {
  let oldResult;
  const f = fixture(p => {
    if (p.query === 'old')
      return new Promise(resolve => {
        oldResult = resolve;
      });
    if (p.query) return page([space(10), space(101)]);
    return page(p.include_demo || p.space_uids ? [] : [space(3)]);
  });
  const d = f.dashboard();
  d.open();
  await tick();
  d.type('old');
  d.flush();
  d.type('10');
  assert.equal(d.loading(), true);
  d.enter();
  assert.deepEqual(d.selected, []);
  d.select.handleSearchType('bkcc');
  await tick();
  d.flush();
  await tick();
  oldResult(page([space(44)]));
  await tick();
  assert.deepEqual(
    f.calls.filter(p => p.query === '10').map(p => p.type),
    ['bkcc']
  );
  assert.deepEqual(d.groups(), [['', [10, 101]]]);
  d.enter();
  assert.deepEqual(d.selected, [10]);
  d.select.handleSearchType('bkcc');
  d.close();
  d.open();
  assert.deepEqual(d.groups(), [['', [3]]]);
});

test('a delayed blur from the previous popup cannot hide a newly opened dashboard menu', async () => {
  const d = fixture(() => page()).dashboard();
  let hides = 0;
  d.select.popoverRef.hideHandler = () => hides++;
  d.select.popoverRef.instance.state = { isVisible: true };
  d.open();
  d.blur();
  d.close();
  d.open();
  d.flushBlur();
  await tick();
  assert.equal(hides, 0);
});

test('a local dashboard menu ranks visible labels and clears the old keyboard target during debounce', async () => {
  const d = fixture(() => page()).dashboard();
  d.select.remote = false;
  d.select.bizList = [
    space(101),
    space(7, '工单 #100'),
    space(8, '#10'),
    space(10),
    { ...space(-10, 'other'), space_type_id: 'bkci', space_id: 'project', space_uid: 'bkci__project' },
  ].map(row => ({ ...row, id: row.bk_biz_id }));
  d.open();
  d.type('10');
  d.enter();
  assert.deepEqual(d.selected, []);
  d.flush();
  await tick();
  assert.deepEqual(d.groups(), [['', [10, 101, 7, 8]]]);
  d.type('#10');
  d.flush();
  await tick();
  assert.deepEqual(d.groups(), [['', [10, 8, 7]]]);
});

test('a local dashboard drops the pending ranking when its next input has a different exact business', async t => {
  let clock = 0;
  t.mock.method(performance, 'now', () => (clock += 8));
  const d = fixture(() => page()).dashboard();
  d.select.remote = false;
  d.select.bizList = [
    ...Array.from({ length: 512 }, (_, n) => space(1000 + n, '#10 example')),
    space(10),
    space(20),
  ].map(row => ({ ...row, id: row.bk_biz_id }));
  d.open();
  d.type('#10');
  const old = d.select.refreshLocalSearch(d.select.searchVersion);
  d.type('#20');
  await d.select.refreshLocalSearch(d.select.searchVersion);
  await old;
  assert.deepEqual(d.groups(), [['', [20]]]);
  d.enter();
  assert.deepEqual(d.selected, [20]);
});

test('a failed dashboard menu retries and route, business and pin changes invalidate completed rows', async () => {
  let rows = [space(21)],
    fail = true;
  const f = fixture(p => {
    if (p.include_demo || p.space_uids) return page();
    if (fail) throw Error('unavailable');
    return page(rows);
  });
  const d = f.dashboard();
  d.open();
  await tick();
  fail = false;
  await d.button('部分空间未能确认，请重试').props.onClick();
  assert.deepEqual(d.groups(), [['', [21]]]);
  for (const change of [
    () => {
      d.select.value = 4;
    },
    () => {
      d.select.stickyList = [];
    },
    () => {
      d.select.$route.path = '/next';
    },
  ]) {
    d.close();
    change();
    rows = [space(rows[0].bk_biz_id + 1)];
    d.open();
    assert.deepEqual(d.groups(), []);
    await tick();
    assert.deepEqual(d.groups(), [['', [rows[0].bk_biz_id]]]);
  }
});

for (const admin of [true, false]) {
  test(`external authorization filters and selects the parent's All option (administrator=${admin})`, async () => {
    const f = fixture(params => {
      if (params.query === 'qb') throw new Error('unavailable');
      return page(params.include_demo || params.query || params.type === 'bkci' ? [] : [space(7)]);
    }, admin);
    const { select, click, selections } = f.authorization();
    const ids = () => select.keyboardItems.map(row => row.id);
    await select.loadDirectory();
    assert.deepEqual(ids(), admin ? [0, 7] : [7]);
    if (admin) {
      click(0);
      assert.equal(select.bizName, '全部');
      assert.deepEqual(selections, [0]);
      assert.deepEqual(select.commonListIds, []);
    }
    for (const keyword of ['全部', 'ALL', 'qb', '0', 'other']) {
      select.handleBizSearch(keyword);
      await tick();
      assert.deepEqual(ids(), admin && keyword !== 'other' ? [0] : []);
    }
    select.handleBizSearch('');
    await tick();
    select.handleSearchType('bkci');
    await tick();
    assert.deepEqual(ids(), []);
    select.handleSearchType('bkcc');
    await tick();
    assert.deepEqual(ids(), admin ? [0, 7] : [7]);
    if (admin) {
      select.highlightId = 7;
      await select.moveHighlight(-1);
      select.handleSearchEnter('');
      assert.deepEqual(selections, [0, 0]);
    }
    assert.ok(f.calls.every(call => call.bk_biz_ids !== '0'));
  });
}

test('unlaid-out BizSelect list does not auto-paginate, and partial page exposes manual load more', async () => {
  const f = fixture(p => {
    if (p.include_demo || p.space_uids) return page();
    if (p.cursor === 'more') return page([space(22)]);
    return page([space(21)], true, 'more');
  });
  const d = f.dashboard();
  d.select.bizListRef = { clientHeight: 0, scrollHeight: 0 };
  d.open();
  await tick();
  assert.equal(f.calls.filter(c => c.cursor === 'more').length, 0);
  const moreBtn = d.button('加载更多');
  assert.ok(moreBtn, 'manual load more button should be visible on partial page with hasMore');
  await moreBtn.props.onClick();
  assert.equal(f.calls.filter(c => c.cursor === 'more').length, 1);
  assert.deepEqual(d.groups(), [['', [21, 22]]]);
});
