const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const Vue = require('../src/apm/node_modules/vue');
const Vuex = require('../src/apm/node_modules/vuex');
const decorators = require('../src/apm/node_modules/vuex-module-decorators');

Vue.use(Vuex);

// 执行真实的 Vuex 动作及响应字段转换，仅隔离网络请求和全局提示。
function load(file, imports = {}) {
  const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
  const { outputText, diagnostics } = ts.transpileModule(source, {
    fileName: file,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, experimentalDecorators: true },
    reportDiagnostics: true,
  });
  assert.deepEqual(diagnostics, []);
  const result = {};
  new Function('require', 'exports', 'window', outputText)(id => {
    assert.ok(Object.hasOwn(imports, id), id);
    return imports[id];
  }, result, { i18n: { t: key => key } });
  return result;
}

const utils = load('monitor-common/utils/utils.js');
const actions = load('apm/pages/home/authority-map.ts');
const { VIEW_AUTH, MANAGE_AUTH } = actions;

function createAuthority() {
  const requests = [];
  const messages = [];
  const store = new Vuex.Store({
    strict: true,
    getters: {
      bizId: () => -7,
      bizList: () => [{ id: 1, text: 'other' }, { id: -7, text: 'current' }],
    },
  });
  const request = api => params => {
    const pending = Promise.withResolvers();
    requests.push({ api, params, ...pending });
    return pending.promise;
  };
  const { default: authority } = load('apm/store/modules/authority.ts', {
    '@store/store': { default: store },
    'vuex-module-decorators': decorators,
    'monitor-common/utils/utils': utils,
    'monitor-api/utils': { bkMessage: message => messages.push(message) },
    '../../pages/home/authority-map': actions,
    'monitor-api/modules/iam': {
      getAuthorityApplyInfo: request('instance'),
      getAuthorityDetail: request('space'),
    },
  });
  return { authority, requests, messages };
}

function response(id, ancestors = []) {
  return {
    apply_url: 'https://iam.example.test/apply?ref=' + id,
    authority_list: {
      actions: [{
        related_resource_types: [{
          id: 'apm_application',
          type_name: 'APM',
          instances: [[...ancestors, { type: 'apm_application', id: String(id), name: 'app-' + id }]],
        }],
      }],
    },
  };
}

test('申请查看和管理权限时传应用 ID，保留已有空间路径和原始 IAM 链接', async () => {
  const { authority, requests } = createAuthority();
  const pending = authority.getAppAuthorityDetail({ actionId: [VIEW_AUTH, MANAGE_AUTH], applicationId: 42 });
  assert.equal(requests[0].api, 'instance');
  assert.deepEqual(requests[0].params.action_ids, [VIEW_AUTH, MANAGE_AUTH]);
  assert.deepEqual(requests[0].params.resources, [{ type: 'apm_application', id: '42' }]);
  const data = response(42, [{ type: 'space', id: '-7', name: 'server-space' }]);
  requests[0].resolve(data);
  await pending;
  assert.equal(authority.showDialog, true);
  assert.equal(authority.applyUrl, data.apply_url);
  const resource = authority.authorityDetail.actions[0].relatedResourceTypes[0];
  assert.equal(resource.typeName, 'APM');
  assert.deepEqual(resource.instances[0].map(node => node.name), ['server-space', 'app-42']);
});

test('只返回应用时补当前空间，先点的应用晚返回也不能改写弹窗或链接', async () => {
  const { authority, requests } = createAuthority();
  const first = authority.getAppAuthorityDetail({ actionId: VIEW_AUTH, applicationId: 11 });
  const second = authority.getAppAuthorityDetail({ actionId: MANAGE_AUTH, applicationId: '12' });
  assert.deepEqual(requests[1].params.action_ids, [MANAGE_AUTH]);
  assert.deepEqual(requests[1].params.resources, [{ type: 'apm_application', id: '12' }]);
  requests[1].resolve(response(12));
  await second;
  requests[0].resolve(response(11));
  await first;
  const nodes = authority.authorityDetail.actions[0].relatedResourceTypes[0].instances[0];
  assert.deepEqual(nodes.map(node => node.name), ['current', 'app-12']);
  assert.equal(authority.applyUrl, response(12).apply_url);
  assert.equal(authority.loading, false);
});

test('V3 返回的空间占位名仅替换为匹配的空间名，保留后端链接', async () => {
  const { authority, requests } = createAuthority();
  const pending = authority.getAppAuthorityDetail({ actionId: VIEW_AUTH, applicationId: 31 });
  const data = response(31, [{ type: 'space', id: '-7', name: 'space,-7' }]);
  requests[0].resolve(data);
  await pending;
  const nodes = authority.authorityDetail.actions[0].relatedResourceTypes[0].instances[0];
  assert.deepEqual(nodes.map(node => node.name), ['current', 'app-31']);
  assert.equal(authority.applyUrl, data.apply_url);
});

test('缺 ID、接口失败、空链接或实例不匹配时均不提供错误申请入口', async () => {
  const { authority, requests, messages } = createAuthority();
  const apply = applicationId => authority.getAppAuthorityDetail({ actionId: VIEW_AUTH, applicationId });
  const first = apply(21);
  requests[0].resolve(response(21));
  await first;
  authority.setShowAuthortyDialog(false);
  for (const invalid of [null, '', undefined]) await apply(invalid);
  assert.equal(requests.length, 1);
  for (const result of [
    null,
    { ...response(22), apply_url: '' },
    { ...response(22), authority_list: { actions: [{ related_resource_types: [] }] } },
    response(21),
    response(22, [{ type: 'space', id: '1', name: 'other' }]),
  ]) {
    const next = apply(22);
    assert.equal(authority.showDialog, false);
    assert.equal(authority.applyUrl, '');
    if (result) requests.at(-1).resolve(result);
    else requests.at(-1).reject(new Error('offline'));
    await next;
    assert.equal(authority.showDialog, false);
    assert.equal(authority.applyUrl, '');
    assert.equal(authority.loading, false);
  }
  assert.ok(messages.length);
});

test('通用表格发起的其他业务权限仍走原空间接口', async () => {
  const { authority, requests } = createAuthority();
  const previous = authority.getAppAuthorityDetail({ actionId: VIEW_AUTH, applicationId: 42 });
  const pending = authority.getAppAuthorityDetail({ actionId: 'view_business_v2', applicationId: 11 });
  assert.equal(requests[1].api, 'space');
  assert.deepEqual(requests[1].params, { action_ids: ['view_business_v2'] });
  requests[1].resolve({ authority_list: { actions: [] }, apply_url: '/business' });
  await pending;
  requests[0].resolve(response(42));
  await previous;
  assert.equal(authority.applyUrl, '/business');
});
