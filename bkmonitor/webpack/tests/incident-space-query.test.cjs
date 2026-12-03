const assert = require('node:assert/strict');
const test = require('node:test');
const { transpile } = require('./helpers/space-directory-harness.cjs');

test('late space names for an empty incident result leave the newer rows and total intact', async () => {
  let releaseNames;
  let startLookup;
  const started = new Promise(resolve => {
    startLookup = resolve;
  });
  const names = new Promise(resolve => {
    releaseNames = resolve;
  });
  const decorator = () => () => {};
  const Event = transpile(
    'fta-solutions/pages/event/event.tsx',
    {
      'vue-property-decorator': {
        Component: Object.assign(() => component => component, { registerHooks() {} }),
        Mixins: () =>
          class {
            $store = { getters: { bizId: 1, bizList: [] } };
          },
        Prop: decorator,
        Ref: decorator,
        Watch: decorator,
        InjectReactive: decorator,
      },
      'vue-tsx-support': { ofType: () => ({ convert: component => component }) },
      'monitor-ui/mixins/authorityMixin': { default: () => ({}) },
      'monitor-common/utils': { docCookies: { getItem: () => 'en' } },
      'monitor-common/utils/utils': { random: () => 'key' },
      'monitor-pc/i18n/dayjs': { getDefaultTimezone: () => 'UTC' },
      './utils': { INIT_COMMON_FILTER_DATA: [] },
      'lodash/difference': { default: require('lodash/difference') },
      'lodash/intersection': { default: require('lodash/intersection') },
      'monitor-common/utils/space-selection': {
        resolveSelectedSpaces() {
          startLookup();
          return names;
        },
      },
    },
    { i18n: { tc: value => value } }
  ).default;
  const vm = Object.assign(new Event(), {
    $nextTick: async () => {},
    searchType: 'incident',
    isRouteBack: true,
    bizIds: [11],
    handleGetIncidentList() {
      return this.bizIds.includes(11)
        ? { list: [], total: 0, greyed_spaces: [], apiType: 'incident' }
        : { list: [{ id: 'new-incident' }], total: 42, greyed_spaces: [12], apiType: 'incident' };
    },
  });
  const firstQuery = vm.handleGetTableData(false, false, false);
  await started;
  vm.bizIds = [12];
  await vm.handleGetTableData(false, false, false);
  const emptyState = vm.incidentEmptyData;
  releaseNames([]);
  await firstQuery;
  assert.deepEqual(
    vm.tableData.map(row => row.id),
    ['new-incident']
  );
  assert.equal(vm.pagination.count, 42);
  assert.equal(vm.incidentEmptyData, emptyState);
});
