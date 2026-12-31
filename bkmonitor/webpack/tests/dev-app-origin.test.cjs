const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const ts = require('typescript');
const Vue = require('vue');

const flush = () => new Promise(setImmediate);
const compiled = new Map();

function setup(env = 'development') {
  const location = new URL('http://localhost:7205/?bizId=23#/home');
  const requests = [], responses = [], unloaded = [], timers = new Set();
  const window = {
    source_app: 'trace', site_url: '/monitor/', bk_paas_host: location.origin, bk_biz_id: 23,
    setTimeout: fn => (timers.add(fn), fn),
    clearTimeout: fn => timers.delete(fn),
  };
  const fetch = async (url, options) => {
    requests.push({ url, ...options });
    const response = await responses.shift();
    return response instanceof Response ? response : Response.json(response);
  };
  const deps = {
    vue: { default: Vue },
    '@blueking/bk-weweb': { unload: url => unloaded.push(url) },
    'monitor-common/utils/global-feature-map': { isAidevEmbed: () => false },
    'monitor-common/utils/url': { getUrlHashValue: key => ({ start_time: '101', end_time: '202' })[key] },
    '../components/dev-app-waiting/dev-app-waiting': {
      default: class {
        constructor({ propsData }) { Object.assign(this, propsData); }
        $mount() { this.$el = this; return this; }
        $destroy() { this.destroyed = true; }
        remove() { this.removed = true; }
      },
    },
  };
  function load(file) {
    if (!compiled.has(file)) {
      const source = fs.readFileSync(path.join(__dirname, '../src', file), 'utf8');
      const { outputText } = ts.transpileModule(source, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
      });
      compiled.set(file, new Function('require', 'exports', 'window', 'location', 'fetch', 'process', outputText));
    }
    const exports = {};
    compiled.get(file)(id => deps[id] || {}, exports, window, location, fetch, { env: { NODE_ENV: env } });
    return exports;
  }
  const origin = load('monitor-common/utils/app-origin.ts');
  deps['monitor-common/utils/app-origin'] = origin;
  const { waitForDevApp } = load('monitor-pc/utils/wait-for-dev-app.ts');
  const { getAppLink } = load('trace/utils/app-link.ts');
  const { ftaUrl } = load('monitor-pc/utils/index.ts');
  const vm = new Vue({ computed: { traceHost: () => origin.getAppOrigin('trace') } });
  vm.$store = { commit() {} };
  vm.$el = { prepend(el) { this.waiting = el; } };
  return { vm, window, requests, responses, timers, unloaded, getAppLink, ftaUrl, wait: () => waitForDevApp(vm, 'trace', 'rum') };
}

test('切换端口会更新 Vue2 缓存的 host，仅释放同一实例旧地址的微应用缓存', async () => {
  const { vm, window, requests, responses, unloaded, wait } = setup();
  const url = 'http://localhost:7210/?bizId=23#/trace/rum';
  window.__getAppOrInstance__ = id => id === 'rum' && { url };
  responses.push({ trace: { port: 7210 } }, { trace: { port: 7211, host: 'elsewhere.test' } });
  assert.equal(await wait(), true);
  assert.equal(vm.traceHost, 'http://localhost:7210');
  assert.deepEqual(unloaded, []);
  assert.equal(await wait(), true);
  assert.equal(vm.traceHost, 'http://localhost:7211');
  assert.deepEqual(unloaded, [url]);
  assert.equal(requests[0].url, '/__dev__/apps');
  assert.equal(requests[0].cache, 'no-store');
  assert.equal(requests[0].credentials, 'omit');
});

test('无有效端口时等待，查询失败可手动重试，自动检测成功后销毁提示并清理定时器', async () => {
  const { vm, timers, responses, wait } = setup();
  responses.push({ trace: { port: 65536 } }, new Response(null, { status: 503 }), { trace: { port: 7222 } });
  const ready = wait();
  await flush();
  const waiting = vm.$el.waiting;
  assert.equal(waiting.app, 'trace');
  assert.equal(waiting.failed, false);
  await waiting.retry();
  assert.equal(waiting.failed, true);
  assert.equal(timers.size, 1);
  await [...timers][0]();
  assert.equal(await ready, true);
  assert.equal(vm.traceHost, 'http://localhost:7222');
  assert.ok(waiting.destroyed && waiting.removed);
  assert.equal(timers.size, 0);
});

test('离开和销毁页面时取消在途查询，迟到的响应不能更新端口', async () => {
  for (const hook of ['hook:deactivated', 'hook:beforeDestroy']) {
    const { vm, timers, requests, responses, wait } = setup();
    const pending = Promise.withResolvers();
    responses.push(pending.promise);
    const ready = wait();
    vm.$emit(hook);
    assert.equal(await ready, false);
    assert.equal(requests[0].signal.aborted, true);
    pending.resolve({ trace: { port: 7222 } });
    await flush();
    assert.throws(() => vm.traceHost, /trace/);
    assert.equal(timers.size, 0);
  }
});

test('独立应用跨服务跳转保留业务、时间和 hash；应用内及嵌入态沿用当前地址', () => {
  const { window, getAppLink, ftaUrl } = setup();
  const base = 'http://localhost:7205/';
  assert.equal(getAppLink('#/apm/service?id=3'), base + '__dev__/open/apm?bizId=23#/service?id=3&from=101&to=202');
  assert.equal(getAppLink('#/k8s-new/list'), base + '__dev__/open/pc?bizId=23#/k8s-new/list');
  assert.equal(ftaUrl('#/event?id=7'), base + '__dev__/open/fta?bizId=23#/event?id=7');
  assert.equal(getAppLink('#/trace/rum'), base + '?bizId=23#/rum');
  window.source_app = 'apm';
  assert.equal(getAppLink('#/trace/rum'), base + '__dev__/open/trace?bizId=23#/rum');
  window.__POWERED_BY_BK_WEWEB__ = true;
  assert.equal(getAppLink('#/trace/rum'), base + '?bizId=23#/trace/rum');
});

test('生产环境保留原站点和部署路径，不请求端口注册表', async () => {
  const { vm, requests, getAppLink, ftaUrl, wait } = setup('production');
  assert.equal(await wait(), true);
  assert.equal(vm.traceHost, 'http://localhost:7205');
  assert.equal(getAppLink('#/apm/home'), 'http://localhost:7205/monitor/apm/?bizId=23#/home');
  assert.equal(ftaUrl('#/event'), 'http://localhost:7205/monitor/fta/?bizId=23#/event');
  assert.deepEqual(requests, []);
});
