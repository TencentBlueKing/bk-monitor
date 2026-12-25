const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const ts = require('typescript');

const file = path.join(__dirname, '../src/trace/components/ai-whale/chat-client.ts');
const { outputText } = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const client = {};
const deps = {
  '@blueking/chat-helper': { resolveRequestValue: value => value, useChatHelper: options => options },
  'monitor-common/utils/utils': { getCookie: () => '', random: size => 'f'.repeat(size) },
};
new Function('require', 'exports', 'window', outputText)(id => deps[id], client, {});

test('新会话编号可识别正业务和负空间，旧编号没有业务信息', () => {
  for (const id of [1001, -42, Number.MAX_SAFE_INTEGER, Number.MIN_SAFE_INTEGER]) {
    const code = client.createSessionCode(id);
    assert.ok(code.length <= 64);
    assert.equal(client.getSessionBizId(code), id);
  }
  assert.equal(client.getSessionBizId('monitor-' + 'a'.repeat(32)), null);
  assert.equal(client.getSessionBizId('other-10-' + 'a'.repeat(32)), null);
});

test('无效业务和失效的会话上下文在请求发送前被拒绝', () => {
  let id;
  let active = true;
  const { interceptors } = client.createAiWhaleChatHelper({ getBizId: () => id, isActive: () => active });
  for (id of ['', ' ', '3e2', '1.5', '12abc', true, undefined, null, 0, -1, Infinity, 2 ** 53]) {
    assert.throws(() => interceptors.request({ url: 'session/' }));
  }
  id = -42;
  active = false;
  assert.throws(() => interceptors.request({ url: 'session/' }));
});

test('列表、删会话、写消息和流式回答都使用相同的整数业务', () => {
  const { interceptors } = client.createAiWhaleChatHelper({ getBizId: () => ' -42 ' });
  const send = (url, method, data) => interceptors.request({ url, method, data, params: { bk_biz_id: 13, page: 2 } });
  for (const request of [
    send('session/', 'GET'),
    send('session/example/', 'DELETE'),
    send('session_content/', 'POST', { role: 'user', session_code: 'example' }),
    send('chat_completion/', 'POST', { session_code: 'example' }),
  ]) {
    assert.deepEqual(request.params, { bk_biz_id: -42, page: 2 });
  }
});

test('按用户分页的历史列表兼容完整元数据、仅总数和旧版数组', () => {
  const { interceptors } = client.createAiWhaleChatHelper({ getBizId: () => 10 });
  const read = (meta, params = { page: 2, page_size: 20 }) => {
    const response = interceptors.response({
      config: { method: 'GET', url: 'session/', params },
      data: { data: [{ session_code: 'example' }], _meta: meta },
    });
    const { page, num_pages, count } = response.data.data;
    return [page, num_pages, count];
  };
  assert.deepEqual(read({ count: 45 }), [2, 3, 45]);
  assert.deepEqual(read({ count: 0 }, { page: 1, page_size: 20 }), [1, 1, 0]);
  assert.deepEqual(read({ count: 45, num_pages: 5, page: 3 }), [3, 5, 45]);
  assert.deepEqual(read(undefined, {}), [1, 1, 1]);
});

test('部署子路径下上传、历史回放和重新签发的文件地址一致，路径只编码一次', () => {
  const app = {};
  new Function('require', 'exports', 'window', 'process', outputText)(
    id => deps[id], app, { site_url: '/monitor/' }, { env: { NODE_ENV: 'production' } }
  );
  const { interceptors } = app.createAiWhaleChatHelper({ getBizId: () => 10 });
  const path = '/ai_whale/chat/session/demo/pv_files/content/?path=logs%2Fdemo.log&bk_biz_id=10';
  const read = (url, data) => interceptors.response({
    config: { method: 'GET', url }, data: { code: 0, data },
  }).data.data;
  const upload = read('session/demo/pv_files/upload/', { results: [{ download_url: path }] });
  const history = read('session_content/content/', [{ role: 'user', content: [{ type: 'binary', url: path }] }]);
  const access = read('session/demo/pv_files/download_url/', { download_url: path, preview_url: path });
  for (const url of [upload.results[0].download_url, history[0].content[0].url, access.download_url, access.preview_url])
    assert.equal(url, '/monitor' + path);
  const invalid = read('session/demo/pv_files/download_url/', { download_url: 'javascript:void(0)' });
  assert.equal(invalid.download_url, undefined);
});
