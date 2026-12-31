const Vue = require('vue');

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');

const flush = () => new Promise(resolve => setImmediate(resolve));
const h = (type, props, ...children) => ({ type, props, children });

function compile(fileName) {
  const source = readFileSync(path.join(__dirname, '../src/monitor-pc', fileName), 'utf8');
  const { outputText } = ts.transpileModule(source, {
    fileName,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      experimentalDecorators: true,
      useDefineForClassFields: false,
      jsx: ts.JsxEmit.React,
      jsxFactory: 'h',
    },
  });
  const evaluate = new Function('require', 'exports', 'h', 'window', outputText);
  return (dependencies = {}) => {
    const exports = {};
    evaluate(id => dependencies[id] ?? require(id), exports, h, globalThis);
    return exports;
  };
}

const utils = compile('components/monitor-ip-selector/utils.ts')();
const loadDialog = compile('pages/strategy-config/strategy-ipv6/strategy-ipv6.tsx');
const detail = id => ({
  7: { instance_type: 'SERVICE', node_type: 'SERVICE_TEMPLATE', target_detail: [{ bk_inst_id: id }] },
});

function openDialog(t, props = {}) {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const edits = [],
    events = [],
    messages = [],
    requests = [];
  const getters = Vue.observable({ bizId: 1 });
  const { default: StrategyIpv6 } = loadDialog({
    '../../../components/monitor-ip-selector/utils': utils,
    '../../../components/monitor-ip-selector/monitor-ip-selector': { default: 'MonitorIpSelector' },
    'monitor-common/utils': { deepClone: structuredClone },
    'monitor-api/modules/strategies': {
      getTargetDetail(params, { signal } = {}) {
        // 即使取消也允许最后返回，验证不支持取消的响应不会污染下一次打开。
        return new Promise((resolve, reject) => requests.push({ params, signal, resolve, reject }));
      },
      bulkEditStrategy: async params => edits.push(structuredClone(params)),
    },
  });
  const vm = new StrategyIpv6({
    propsData: { showDialog: true, strategyIds: ['7'], cachePanelRequests: true, ...props },
    beforeCreate() {
      this.$store = { getters };
      this.$t = text => text;
      this.$bkMessage = message => messages.push(message.theme);
    },
  });
  for (const event of ['save', 'change', 'closeDialog']) vm.$on(event, value => events.push([event, value]));
  t.after(() => vm.$destroy());
  const selector = () => vm.$options.render.call(vm).children[0]?.props;
  return { vm, selector, getters, requests, edits, messages, events };
}

test('closing and reopening cancels the previous detail without clearing the new loading state', async t => {
  const { vm, requests, messages, events } = openDialog(t);
  vm.showDialog = false;
  await Vue.nextTick();
  assert.equal(requests[0].signal?.aborted, true);
  vm.showDialog = true;
  await Vue.nextTick();
  requests[0].reject('');
  await flush();
  assert.equal(vm.loading, true);
  assert.deepEqual(messages, []);
  assert.deepEqual(events, []);
  vm.$destroy();
  assert.equal(requests[1].signal?.aborted, true);
  requests[1].resolve(detail(1));
  await flush();
  t.mock.timers.tick(100);
  assert.equal(vm.initialized, false);
});

test('business switch cancels old requests and ignores results arriving after the new detail', async t => {
  const { vm, getters, selector, requests } = openDialog(t);
  getters.bizId = 2;
  await Vue.nextTick();
  assert.equal(requests[0].signal?.aborted, true);
  assert.equal(requests.length, 2);
  assert.deepEqual(requests[1].params.strategy_ids, ['7']);
  requests[1].resolve(detail(22));
  await flush();
  requests[0].resolve(detail(11));
  await flush();
  t.mock.timers.tick(100);
  assert.equal(vm.loading, false);
  assert.equal(selector().value.service_template_list[0].id, 22);
  assert.equal(selector().originalValue.service_template_list[0].id, 22);
});

test('selecting another strategy while waiting for details invalidates the previous target', async t => {
  const { vm, selector, requests } = openDialog(t);
  vm.strategyIds = ['8'];
  await Vue.nextTick();
  assert.equal(requests[0].signal.aborted, true);
  assert.deepEqual(requests[1].params.strategy_ids, ['8']);
  requests[1].resolve({ 8: detail(38)[7] });
  requests[0].resolve(detail(37));
  await flush();
  t.mock.timers.tick(100);
  assert.equal(selector().value.service_template_list[0].id, 38);
});

test('the cached dialog preserves the service target field and selected IDs on save', async t => {
  const { selector, requests, edits, events } = openDialog(t);
  requests[0].resolve(detail(22));
  await flush();
  t.mock.timers.tick(100);
  const panel = selector();
  assert.equal(panel.showDialog, true);
  assert.equal(panel.countInstanceType, 'service_instance');
  assert.equal(panel.panelRequestSignal, requests[0].signal);
  assert.equal(panel.panelRequestSignal.aborted, false);
  panel.onTargetTypeChange('SET_TEMPLATE');
  await panel.onChange({ set_template_list: [{ id: 33 }] });
  assert.deepEqual(edits, [
    {
      id_list: ['7'],
      edit_data: {
        target: [
          [
            {
              field: 'service_set_template',
              method: 'eq',
              value: [{ bk_obj_id: 'SET_TEMPLATE', bk_inst_id: 33 }],
            },
          ],
        ],
      },
    },
  ]);
  assert.deepEqual(events, [['save', true]]);
  panel.onCloseDialog(false);
  assert.equal(panel.panelRequestSignal.aborted, true);
  assert.equal(selector(), undefined);
});

test('closing during initialization does not open a new strategy early or submit it to the server', async t => {
  const { vm, selector, requests, edits, events } = openDialog(t, {
    strategyIds: [],
    nodeType: 'TOPO',
    checkedNodes: [{ bk_obj_id: 'module', bk_inst_id: 8 }],
  });
  t.mock.timers.tick(50);
  const firstSignal = selector().panelRequestSignal;
  vm.showDialog = false;
  await Vue.nextTick();
  assert.equal(firstSignal.aborted, true);
  vm.showDialog = true;
  await Vue.nextTick();
  t.mock.timers.tick(50);
  assert.equal(vm.initialized, false);
  t.mock.timers.tick(50);
  const panel = selector();
  assert.equal(panel.showDialog, true);
  assert.equal(panel.panelRequestSignal.aborted, false);
  assert.equal(panel.value.node_list[0].instance_id, 8);
  const value = { node_list: [{ object_id: 'module', instance_id: 9 }] };
  await panel.onChange(value);
  assert.deepEqual(events, [['change', { value, nodeType: 'TOPO', objectType: 'HOST' }]]);
  assert.equal(requests.length + edits.length, 0);
});

test('missing detail closes the dialog and blocks edits without a valid target', async t => {
  const { vm, requests, messages, edits, events } = openDialog(t);
  requests[0].resolve({});
  await flush();
  assert.deepEqual(events, [['closeDialog', false]]);
  assert.deepEqual(messages, ['error']);
  await vm.handleIpChange({ node_list: [] });
  assert.equal(edits.length, 0);
});

test('other consumers of the dialog keep caching disabled by default', t => {
  const { selector } = openDialog(t, { strategyIds: [], cachePanelRequests: undefined });
  t.mock.timers.tick(100);
  assert.equal(selector().showDialog, true);
  assert.equal(selector().panelRequestSignal, undefined);
});
