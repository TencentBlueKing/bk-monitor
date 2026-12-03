const assert = require('node:assert/strict');
const test = require('node:test');
const { setup, space, transpile } = require('./helpers/space-directory-harness.cjs');

const tick = () => new Promise(resolve => setImmediate(resolve));
const ids = page => page.items.map(row => row.id);
const business = id => ({ bk_biz_id: id, bk_biz_name: String(id) });

for (const delegated of [false, true]) {
  test(`a ${delegated ? 'hosted' : 'standalone'} selector keeps each legacy read within one search`, async () => {
    const host = setup();
    host.window.querySpaceDirectory = host.directory.querySpaceDirectory;
    const app = delegated ? setup({ rawWindow: host.window }) : host;
    const pager = new app.directory.SpaceDirectoryPager();
    const first = pager.reset({ pageSize: 1 });
    host.normal[0].resolve([space(1), space(2), space(3)]);
    await first;
    const other = new app.directory.SpaceDirectoryPager();
    const search = other.reset({ query: 'changed', pageSize: 1 });
    assert.equal(host.normal.length, 2);
    host.normal[1].resolve([space(4, 'changed'), space(5, 'changed')]);
    await search;
    await pager.next();
    await other.next();
    await pager.next();
    assert.deepEqual(ids(pager), [1, 2, 3]);
    assert.deepEqual(ids(other), [4, 5]);
    assert.equal(host.normal.length, 2);
    pager.close();
    const reopened = pager.reset({ pageSize: 1 });
    assert.equal(host.normal.length, 3);
    host.normal[2].resolve({ items: [space(7)], next_cursor: null });
    await reopened;
    assert.deepEqual(ids(pager), [7]);
    if (delegated) assert.equal(app.normal.length, 0);
  });
}

test('a navigation menu retries partial and failed pages and expires them on identity change', async () => {
  const h = setup(), menu = new h.directory.SpaceDirectoryMenu();
  menu.activate('page', {}, true);
  const partial = menu.load({});
  h.normal[0].resolve({ items: [space(7)], next_cursor: null, partial: true });
  await partial;
  menu.close();
  menu.activate('page', {}, true);
  const retry = menu.load({});
  h.normal[1].resolve({ items: [space(8)], next_cursor: 'tail' });
  await retry;
  const failed = menu.load({}, undefined, true);
  h.normal[2].reject(Error('unavailable'));
  await failed;
  const next = menu.load({}, undefined, true);
  assert.equal(h.normal[3].params.cursor, 'tail');
  h.normal[3].resolve({ items: [space(9)], next_cursor: null });
  await next;
  assert.deepEqual(ids(menu.pages), [8, 9]);
  h.window.bk_tenant_id = 'other';
  menu.activate('page', {}, true);
  assert.deepEqual(ids(menu.pages), []);
  assert.equal(menu.ready, false);
});

test('hosted and standalone menus share current reads but a return visit starts after its old read', async () => {
  const host = setup();
  host.window.querySpaceDirectory = host.directory.querySpaceDirectory;
  const child = setup({ rawWindow: host.window });
  const menu = new child.directory.SpaceDirectoryMenu();
  const sidebar = new host.directory.SpaceDirectoryMenu();
  const select = (picker, context) => {
    picker.activate(context, {}, true);
    return picker.load({});
  };
  const old = select(menu, 'A');
  const shared = select(sidebar, 'A');
  assert.equal(host.normal.length, 1);
  const other = select(menu, 'B');
  const current = select(menu, 'A');
  assert.equal(host.normal.length, 3);
  assert.equal(child.normal.length, 0);
  host.normal[2].resolve({ items: [space(81)], next_cursor: null });
  assert.equal(await current, true);
  host.normal[1].resolve({ items: [space(41)], next_cursor: null });
  host.normal[0].resolve({ items: [space(17)], next_cursor: null });
  assert.deepEqual(await Promise.all([old, other, shared]), [false, false, true]);
  assert.deepEqual(ids(menu.pages), [81]);
  assert.deepEqual(ids(sidebar.pages), [17]);
});

test('legacy directory pages rank the visible business ID before prefixes and match literal hash names', async () => {
  const h = setup(), pager = new h.directory.SpaceDirectoryPager();
  const rows = [space(101), space(-10, 'unrelated'), space(7, '工单 #100'), space(6, '#10'), space(10), space(110)];
  Object.assign(rows[1], { space_id: 'project', space_type_id: 'bkci', space_uid: 'bkci__project' });
  for (const [key, expected] of [['10', [10, 101, 7, 6, 110]], ['#10', [10, 6, 7]], ['-10', [-10]], ['bkci__project', [-10]]]) {
    const first = pager.reset({ query: key, pageSize: 1 });
    h.normal.at(-1).resolve(rows);
    await first;
    while (pager.hasMore) await pager.next();
    assert.deepEqual(ids(pager), expected, key);
  }
  assert.equal(h.normal.length, 4);
});

test('legacy and precomputed pinyin rank comma-separated names without changing their displayed punctuation', async () => {
  const { directory } = setup();
  const pinyin = require('bk-magic-vue/lib/utils/pinyin').default;
  const spaces = [space(1, '蓝,鲸专区'), space(2, '蓝,鲸'), space(3, '蓝，鲸')];
  const precomputed = spaces.map(row => {
    const syllables = pinyin.convertToPinyin(row.space_name, true, ',').split(',');
    return { ...row, py_text: syllables.join(''), pyf_text: syllables.map(part => part.charAt(0)).join('') };
  });
  for (const rows of [spaces, precomputed]) {
    for (const [query, names] of [
      ['lanjing', ['蓝,鲸', '蓝,鲸专区']],
      ['lj', ['蓝,鲸', '蓝,鲸专区']],
      ['蓝,鲸', ['蓝,鲸', '蓝,鲸专区']],
      ['蓝，鲸', ['蓝，鲸']],
      ['lan，jing', ['蓝，鲸']],
    ]) {
      const result = await directory.searchLocalSpaceRows(rows, { query }, { pinyin });
      assert.deepEqual(result.map(row => row.space_name), names, query);
    }
  }
});

test('a new child searches with its own reader when a scoped host only supports the older ranking', async () => {
  const calls = [];
  const hostQuery = Object.assign(async options => {
    calls.push(options);
    return { items: [space(101)], nextCursor: null };
  }, { supportsScopedLegacyPages: true });
  const app = setup({ rawWindow: { querySpaceDirectory: hostQuery, space_list_page_supported: true } });
  const pager = new app.directory.SpaceDirectoryPager();
  await pager.reset();
  const first = pager.reset({ query: '#10' });
  assert.equal(calls.length, 1);
  assert.equal(app.normal.length, 1);
  app.normal[0].resolve([space(101, '#10'), space(10)]);
  await first;
  assert.deepEqual(ids(pager), [10, 101]);
});

test('a large legacy search lets pending input run before reporting a late exact result', async t => {
  let clock = 0;
  t.mock.method(performance, 'now', () => clock += 8);
  const h = setup(), pager = new h.directory.SpaceDirectoryPager();
  const rows = Array.from({ length: 10000 }, (_, n) => space(100000 + n, '#10 slow'));
  rows.push(space(10));
  const search = pager.reset({ query: '#10', pageSize: 1 });
  let inputHandled = false;
  setTimeout(() => { inputHandled = true; }, 0);
  h.normal[0].resolve(rows);
  await search;
  assert.equal(inputHandled, true);
  assert.deepEqual(ids(pager), [10]);
});

test('a child rechecks permissions with its own API when the host can return a completed legacy reply', async () => {
  let hostReads = 0;
  const host = {
    space_list_page_supported: true,
    querySpaceDirectory: async () => {
      hostReads++;
      return { items: [space(1), space(2)], nextCursor: null };
    },
  };
  const app = setup({ rawWindow: host });
  const pager = new app.directory.SpaceDirectoryPager();
  assert.equal(app.normal.length, 0);
  const first = pager.reset({ pageSize: 1 });
  assert.equal(hostReads, 0);
  assert.equal(app.normal[0].params.mode, 'page');
  app.normal[0].resolve([space(1), space(2)]);
  await first;
  await pager.next();
  assert.deepEqual(ids(pager), [1, 2]);
  pager.close();
  const fresh = pager.reset({ pageSize: 1 });
  app.normal[1].resolve({ items: [space(9)], next_cursor: null });
  await fresh;
  assert.deepEqual(ids(pager), [9]);
  assert.equal(app.normal.length, 2);
  assert.equal(hostReads, 0);
});

test('an alert fallback expires on a new query and a fresh page can revoke the prior receipt', async () => {
  const h = setup();
  const pager = new h.directory.SpaceDirectoryPager(h.directory.queryAlertSpaceDirectory);
  const first = pager.reset({ pageSize: 1 });
  h.alerts[0].resolve({
    business_list: [1, 2, 3].map(business),
    business_with_permission: [business(1)],
    business_with_alert: [2, 3].map(business),
  });
  await first;
  await pager.next();
  assert.deepEqual(ids(pager), [2, 3]);
  assert.equal(h.alerts.length, 1);
  const refreshed = pager.reset({ query: '3' });
  assert.equal(h.alerts.length, 2);
  h.alerts[1].resolve({ items: [], next_cursor: null });
  await refreshed;
  assert.deepEqual(ids(pager), []);
});

test('all matching form values and further visible pages reuse the same legacy read', async () => {
  const h = setup();
  const { FormSpacePages } = transpile(
    'monitor-common/utils/space-selection.ts',
    { './space-directory': h.directory },
    h.window
  );
  const pages = new FormSpacePages(205);
  const first = pages.search();
  h.normal[0].resolve(Array.from({ length: 210 }, (_, i) => space(i + 1)));
  await first;
  assert.equal((await pages.allMatching()).length, 205);
  assert.equal(pages.items.length, 100);
  await pages.fetchPage();
  assert.equal(pages.items.length, 200);
  assert.equal(h.normal.length, 1);
});

test('an older client can hand a local offset back to the host without sending it to a paged server', async () => {
  const h = setup();
  const allowed = h.directory.querySpaceDirectory({ pageSize: 1, cursor: 'local:1' });
  assert.deepEqual(h.normal[0].params, { show_all: false, show_detail: false });
  h.normal[0].resolve([space(1), space(2)]);
  assert.deepEqual(ids(await allowed), [2]);
  const alerts = h.directory.queryAlertSpaceDirectory({ pageSize: 1, cursor: 'local:1' });
  assert.deepEqual(h.alerts[0].params, {});
  h.alerts[0].resolve({
    business_list: [1, 2].map(business),
    business_with_permission: [],
    business_with_alert: [1, 2].map(business),
  });
  assert.deepEqual(ids(await alerts), [2]);
});

test('an in-progress legacy cursor cannot read across identities', async () => {
  const h = setup(),
    pager = new h.directory.SpaceDirectoryPager();
  const first = pager.reset({ pageSize: 1 });
  h.normal[0].resolve([space(1), space(2)]);
  await first;
  h.window.uin = 'new actor';
  await assert.rejects(pager.next(), /identity changed/);
  assert.deepEqual(ids(pager), [1]);
  const refreshed = pager.reset({ pageSize: 1 });
  assert.deepEqual(ids(pager), []);
  h.normal[1].resolve({ items: [space(3)], next_cursor: null });
  await refreshed;
  assert.deepEqual(ids(pager), [3]);
});

test('a failed bookmark continuation keeps confirmed rows and another open retries the bookmarks', async () => {
  const h = setup(),
    pager = new h.directory.SpaceDirectoryPager();
  const saved = { spaceUids: ['bkcc__1', 'bkcc__2'] };
  const open = pager.reset({}, saved);
  h.normal[0].resolve({ items: [space(9)], next_cursor: null });
  await tick();
  h.normal[1].resolve({ items: [space(1)], next_cursor: 'more' });
  await tick();
  h.normal[2].reject(new Error('bookmarks unavailable'));
  await open;
  assert.equal(pager.partial, true);
  assert.deepEqual(ids(pager), [1, 9]);
  const retry = pager.reset({}, saved);
  h.normal[3].resolve({ items: [space(9)], next_cursor: null });
  await tick();
  h.normal[4].resolve({ items: [space(1), space(2)], next_cursor: null });
  await retry;
  assert.equal(pager.partial, false);
  assert.deepEqual(ids(pager), [1, 2, 9]);
});

test('all saved UID and ID batches are read, including sparse continuations', async () => {
  const h = setup(),
    pager = new h.directory.SpaceDirectoryPager();
  const saved = Array.from({ length: 205 }, (_, i) => i + 1);
  const search = pager.reset({}, { bkBizIds: saved, spaceUids: saved.map(i => `bkcc__${i + 205}`), includeDemo: true });
  h.normal[0].resolve({ items: [space(415)], next_cursor: 'listing' });
  await tick();
  let i = 1;
  const batches = { bk_biz_ids: [], space_uids: [] };
  let demos = 0;
  while (i < h.normal.length) {
    const { params, resolve } = h.normal[i++];
    const field = params.space_uids ? 'space_uids' : 'bk_biz_ids';
    const batch = params[field].split(',');
    if (!params.cursor) {
      batches[field].push(batch.length);
      if (params.include_demo) demos++;
      resolve({ items: [], next_cursor: 'bookmarks' });
    } else {
      assert.equal(params.cursor, 'bookmarks');
      resolve({ items: batch.map(key => space(Number(key.replace('bkcc__', '')))), next_cursor: null });
    }
    await tick();
  }
  await search;
  assert.deepEqual(batches, { bk_biz_ids: [100, 100, 5], space_uids: [100, 100, 5] });
  assert.equal(demos, 1);
  assert.deepEqual(ids(pager), [...saved, ...saved.map(id => id + 205), 415]);
  assert.equal(pager.nextCursor, 'listing');
});
