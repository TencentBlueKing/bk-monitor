const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const babel = require('@babel/core');
const vue = require('../src/trace/node_modules/vue');
const { renderToString } = require('../src/trace/node_modules/vue/server-renderer');

function compile(fileName) {
  const filename = path.resolve(__dirname, '../src/trace/pages/rum', fileName);
  const { code } = babel.transformSync(fs.readFileSync(filename, 'utf8'), {
    filename, configFile: false, babelrc: false,
    plugins: [
      [require('@babel/plugin-transform-typescript'), { isTSX: true }],
      require('@vue/babel-plugin-jsx'),
      [require('@babel/plugin-transform-modules-commonjs'), { noInterop: true }],
    ],
  });
  const run = new Function('require', 'exports', code);
  return (deps = {}) => {
    const exports = {};
    run(id => (id === 'vue' ? vue : deps[id] ?? { default: () => null }), exports);
    return exports;
  };
}

const request = compile('hooks/use-rum-request.ts')();
const load = compile('rum-app-config/components/storage-status.tsx');
const detail = { bk_biz_id: 1, app_name: 'demo' };
const initial = { es_storage_cluster: 1, es_retention: 3, es_number_of_replicas: 0, es_shards: 2, es_slice_size: 100 };
const upper = { es_retention: 7, es_number_of_replicas: 2, es_shards: 5 };
const clusters = [
  { storage_cluster_id: '1', setup_config: { retention_days_max: 7, number_of_replicas_max: 2, es_shards_max: 5 } },
  { storage_cluster_id: 2, storage_display_name: 'B', setup_config: { retention_days_max: 3, number_of_replicas_max: 0, es_shards_max: 2 } },
  { storage_cluster_id: 3 },
];

async function setup(t, values = {}, save = async () => {}) {
  const calls = [];
  const messages = [];
  const inputs = [];
  let dialog;
  const component = load({
    'bkui-vue': {
      Message: ({ message }) => messages.push(message),
      Dialog: (props, { slots }) => {
        dialog = props;
        return props.isShow ? slots.default() : null;
      },
      Input: props => { inputs.push(props); return vue.h('input', { value: props.modelValue }); },
    },
    'vue-i18n': { useI18n: () => ({ t: (key, params) => key.replace(/\{(\w+)\}/g, (_, k) => params[k]) }) },
    '../../hooks/use-rum-request': request,
    '../services/app-config': {
      getStorageInfoData: async () => ({ ...initial, ...values }),
      getIndicesInfoData: async () => [],
      getFieldInfoData: async () => [],
      updateAppStorageConfig: params => {
        calls.push(structuredClone(params));
        return save();
      },
    },
  }).default;
  const scope = vue.effectScope();
  t.after(() => scope.stop());
  const state = vue.proxyRefs(scope.run(() => component.setup({ detail, clusterList: clusters, clusterLoading: false })));
  await new Promise(resolve => setImmediate(resolve));
  async function render() {
    inputs.length = 0;
    const html = await renderToString(vue.h({ render: () => component.render.call(state) }));
    return { html, dialog, inputs };
  }
  return { state, change: state.handleFieldChange, calls, messages, render };
}

test('A 可保存到三项上限，逐次提交完整数值配置并回显', async t => {
  const { state, change, calls } = await setup(t);
  assert.equal(state.retentionDaysMax, 7);
  const expected = { ...initial };
  for (const [field, value] of Object.entries(upper)) {
    assert.ok((await change(String(value), field)).isPass);
    expected[field] = value;
    assert.deepEqual(calls.at(-1), { ...detail, span_datasource_config: expected });
    assert.deepEqual(state.storageData, expected);
  }
});

test('A 超限提示对应上限且不提交', async t => {
  const { change, calls } = await setup(t);
  for (const [field, max] of Object.entries(upper)) {
    const result = await change(max + 1, field);
    assert.equal(result.isPass, false);
    assert.ok(result.msg.includes(String(max)));
  }
  assert.equal(calls.length, 0);
});

test('切换 B 前按目标上限拦截，调整后按 B 校验，副本只允许 0', async t => {
  const { change, state, calls, messages } = await setup(t, upper);
  for (const field of ['es_retention', 'es_shards', 'es_number_of_replicas']) {
    const count = calls.length;
    const result = await change(2, 'es_storage_cluster');
    assert.equal(result.isPass, false);
    assert.ok((result.msg || messages.at(-1)).includes(String(initial[field])));
    assert.equal(calls.length, count);
    assert.ok((await change(String(initial[field]), field)).isPass);
  }
  assert.ok((await change(2, 'es_storage_cluster')).isPass);
  assert.equal(state.retentionDaysMax, 3);
  assert.deepEqual(calls.at(-1).span_datasource_config, { ...initial, es_storage_cluster: 2 });
  for (const field of Object.keys(upper)) assert.equal((await change(initial[field] + 1, field)).isPass, false);
  assert.equal(calls.length, 4);
  assert.ok((await change('0', 'es_number_of_replicas')).isPass);
  assert.equal(calls.at(-1).span_datasource_config.es_number_of_replicas, 0);
});

test('非数字和小数不能绕过校验', async t => {
  const { change, calls } = await setup(t);
  for (const field of Object.keys(upper)) {
    for (const value of ['abc', '1.5', '', '  ', '1e0', '-1']) assert.equal((await change(value, field)).isPass, false);
  }
  assert.equal(calls.length, 0);
});

test('历史配置缺分片时不能直接切换到 B', async t => {
  const { change, calls, state, messages } = await setup(t, { es_shards: undefined });
  await change(2, 'es_storage_cluster');
  assert.match(messages.at(-1), /分片数/);
  assert.equal(calls.length, 0);
  assert.equal(state.storageData.es_storage_cluster, 1);
  assert.ok((await change('2', 'es_shards')).isPass);
  assert.ok((await change(2, 'es_storage_cluster')).isPass);
  assert.deepEqual(calls.at(-1).span_datasource_config, { ...initial, es_storage_cluster: 2 });
});

test('多项缺失可在弹窗一次补齐，保存失败保留草稿，重试成功关闭', async t => {
  const { state, calls, change, render } = await setup(t, { es_retention: null, es_shards: undefined }, async () => {
    if (calls.length === 1) throw new Error('save failed');
  });
  await change(2, 'es_storage_cluster');
  const { html, dialog, inputs } = await render();
  assert.match(html, /集群 B/);
  assert.match(html, /最大0个/);
  assert.equal(inputs.length, 3);
  inputs[0]['onUpdate:modelValue']('3');
  inputs[1]['onUpdate:modelValue']('2');
  await dialog.onConfirm();
  assert.equal(state.storageData.es_storage_cluster, 1);
  const retry = await render();
  assert.ok(retry.dialog.isShow);
  assert.deepEqual(retry.inputs.map(i => i.modelValue), ['3', '2', 0]);
  await retry.dialog.onConfirm();
  assert.equal((await render()).dialog.isShow, false);
  assert.deepEqual(calls[1].span_datasource_config, { ...initial, es_storage_cluster: 2 });
});

test('原集群不可见时可取消调整，也可按目标上限调整后一次提交', async t => {
  const old = { ...initial, ...upper, es_storage_cluster: 99 };
  const { state, change, calls } = await setup(t, old);
  await change(2, 'es_storage_cluster');
  assert.ok(state.adjustment);
  state.updateAdjustment('es_retention', '3');
  state.cancelAdjustment();
  assert.equal(state.adjustment, null);
  assert.deepEqual(state.storageData, old);
  await change(2, 'es_storage_cluster');
  for (const field of Object.keys(upper)) state.updateAdjustment(field, String(initial[field]));
  state.updateAdjustment('es_number_of_replicas', '1');
  await state.confirmAdjustment();
  assert.equal(calls.length, 0);
  assert.ok(state.adjustment);
  state.updateAdjustment('es_number_of_replicas', '0');
  await state.confirmAdjustment();
  const expected = { ...initial, es_storage_cluster: 2 };
  assert.deepEqual(calls, [{ ...detail, span_datasource_config: expected }]);
  assert.deepEqual(state.storageData, expected);
  assert.equal(state.adjustment, null);
});

test('目标集群缺少配置时提示并拦截', async t => {
  const { change, messages, calls } = await setup(t);
  const result = await change(3, 'es_storage_cluster');
  assert.equal(result.isPass, false);
  assert.ok(result.msg || messages.at(-1));
  assert.equal(calls.length, 0);
});

test('切换请求未完成时禁止其他字段整组覆盖，失败后保留原值并可重试', async t => {
  const pending = Promise.withResolvers();
  const { state, change, calls } = await setup(t, {}, () => calls.length === 1 ? pending.promise : Promise.resolve());
  const switching = change(2, 'es_storage_cluster');
  const other = change(7, 'es_retention');
  const busy = state.saving;
  pending.reject(new Error('save failed'));
  const results = await Promise.all([switching, other]);
  assert.equal(calls.length, 1);
  assert.ok(busy);
  assert.ok(results.every(result => !result.isPass));
  assert.equal(state.saving, false);
  assert.deepEqual(state.storageData, initial);
  assert.ok((await change(2, 'es_storage_cluster')).isPass);
  assert.equal(calls.length, 2);
  assert.equal(state.storageData.es_storage_cluster, 2);
});
