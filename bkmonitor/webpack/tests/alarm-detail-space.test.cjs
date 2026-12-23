const assert = require('node:assert/strict');
const test = require('node:test');
const { setImmediate: flush } = require('node:timers/promises');
const pinia = require('../src/trace/node_modules/pinia');
const vue = require('../src/trace/node_modules/vue');
const { setup: setupDirectory, space, transpile } = require('./helpers/space-directory-harness.cjs');

function setup(t, options = {}, fetchAlarmDetail = async (id, bk_biz_id) => ({ id, bk_biz_id })) {
  const known = { ...space(1, 'A'), id: 1, text: 'A' };
  const app = vue.reactive({ bizList: [known] });
  const window = { cc_biz_id: 1, space_list_page_supported: true, ...options };
  const { directory, normal } = setupDirectory(window);
  const selection = transpile('monitor-common/utils/space-selection.ts', { './space-directory': directory }, window);
  const { useAlarmCenterDetailStore } = transpile('trace/store/modules/alarm-center-detail.ts', {
    vue,
    pinia,
    '../../pages/alarm-center/typings': { AlarmType: { ALERT: 'alert', ACTION: 'action' } },
    './app': { useAppStore: () => app },
    '@/pages/alarm-center/services/detail-error': transpile('trace/pages/alarm-center/services/detail-error.ts', {}, window),
    '@/pages/alarm-center/services/alarm-detail': {
      fetchAlarmDetail,
      fetchActionDetail: async id => ({ id }),
    },
    'monitor-common/utils/space-directory': directory,
    'monitor-common/utils/space-selection': selection,
  }, window);
  const store = pinia.createPinia();
  const detail = useAlarmCenterDetailStore(store);
  t.after(() => pinia.disposePinia(store));
  async function open(id) {
    detail.bizId = id;
    detail.alarmId = 'alarm-' + id;
    await flush();
  }
  return { detail, open, requests: normal };
}

test('an off-page alarm shows its authorized space without blocking the detail', async t => {
  const { detail, open, requests } = setup(t);
  await open(1);
  assert.equal(detail.bizItem.text, 'A');
  assert.equal(requests.length, 0);
  await open(-2);
  assert.equal(detail.alarmDetail.bk_biz_id, -2);
  assert.equal(detail.loading, false);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].params.bk_biz_ids, '-2');
  assert.equal(requests[0].params.page_size, 1);
  const row = { ...space(-2, 'B'), space_type_id: 'bkci', space_id: 'project-b' };
  requests[0].resolve({ items: [row], next_cursor: null });
  await flush();
  assert.equal(detail.bizItem.text, 'B');
  assert.equal(detail.bizItem.space_id, 'project-b');
  detail.alarmId = 'another-alarm';
  await flush();
  assert.equal(requests.length, 1);
  detail.reset();
  assert.equal(detail.bizItem, undefined);
});

test('responses after switching or closing cannot overwrite the current space', async t => {
  const { detail, open, requests } = setup(t);
  await open(2);
  await open(3);
  requests[0].resolve({ items: [space(2)], next_cursor: null });
  await flush();
  assert.equal(detail.bizItem, undefined);
  detail.reset();
  requests[1].resolve({ items: [space(3)], next_cursor: null });
  await flush();
  assert.equal(detail.bizItem, undefined);
});

test('a missing or failed directory lookup preserves the alarm and placeholder', async t => {
  const { detail, open, requests } = setup(t);
  await open(2);
  requests[0].resolve({ items: [], next_cursor: null });
  await flush();
  assert.equal(detail.bizItem, undefined);
  assert.equal(detail.alertError, false);
  await open(3);
  requests[1].reject(new Error('unavailable'));
  await flush();
  assert.equal(detail.bizItem, undefined);
  assert.equal(detail.alarmDetail.bk_biz_id, 3);
  assert.equal(detail.alertError, false);
});

test('action records, share tokens and legacy hosts do not request a directory', async t => {
  const action = setup(t);
  action.detail.alarmType = 'action';
  action.detail.actionId = 'action';
  await action.open(2);
  assert.equal(action.requests.length, 0);
  const loadSpaceDirectory = t.mock.fn(async () => []);
  for (const options of [
    { token: 'test' },
    { __BK_WEWEB_DATA__: { token: 'test' } },
    { space_list_page_supported: false, loadSpaceDirectory },
  ]) {
    const { detail, open, requests } = setup(t, options);
    await open(2);
    assert.equal(detail.alarmDetail.bk_biz_id, 2);
    assert.equal(detail.bizItem, undefined);
    assert.equal(requests.length, 0);
  }
  assert.equal(loadSpaceDirectory.mock.callCount(), 0);
});

test('详情权限失败清除旧数据，重试可恢复，上一条告警的迟到响应不覆盖当前告警', async t => {
  let failure;
  let rejectPrevious;
  const { detail, open } = setup(t, {}, async (id, bk_biz_id) => {
    if (id === 'previous') return new Promise((_, reject) => { rejectPrevious = reject; });
    if (failure) throw failure;
    return { id, bk_biz_id };
  });
  await open(1);
  for (const error of [{ status: 403 }, { status: 499 }, { data: { code: '9900403' } }]) {
    failure = error;
    await detail.getAlertDetailData();
    assert.equal(detail.alertForbidden, true);
    assert.equal(detail.alertError, true);
    assert.equal(detail.alarmDetail, null);
    failure = undefined;
    await detail.getAlertDetailData();
    assert.equal(detail.alertForbidden, false);
    assert.equal(detail.alertError, false);
    assert.equal(detail.alarmDetail.id, 'alarm-1');
  }
  detail.alarmId = 'previous';
  await flush();
  detail.alarmId = 'current';
  await flush();
  rejectPrevious({ status: 403 });
  await flush();
  assert.equal(detail.alarmDetail.id, 'current');
  assert.equal(detail.alertForbidden, false);
  failure = { status: 500 };
  await detail.getAlertDetailData();
  assert.equal(detail.alertError, true);
  assert.equal(detail.alertForbidden, false);
  assert.equal(detail.loading, false);
});
