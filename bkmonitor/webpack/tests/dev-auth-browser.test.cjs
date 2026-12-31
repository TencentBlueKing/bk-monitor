const assert = require('node:assert/strict');
const { once } = require('node:events');
const http = require('node:http');
const path = require('node:path');
const { test } = require('node:test');

const { chromium, expect } = require('@playwright/test');
const webpack = require('webpack');
const DevServer = require('webpack-dev-server');
const { resolveDevProxy } = require('../webpack/dev-proxy');

const loopback = '127.0.0.1';

for (const [upstream, domain, base] of [
  ['example.test', 'example.test', '/'],
  ['api.stage.example.test', 'stage.example.test', '/o/demo/'],
]) {
  test(`${upstream}: 401 → login_url → c_url, reload and reopen without another login`, t =>
    checkBrowserLogin(t, upstream, domain, base));
}

// 登录站、代理目标和开发页面用不同域名，共用本机回环地址，不加载个人配置。
async function checkBrowserLogin(t, upstream, domain, base) {
  let visits = 0;
  let posts = 0;
  let session = 0;
  let callback;
  let postOrigin;
  const backend = http.createServer((req, res) => {
    const url = new URL(req.url, target);
    if (url.pathname === '/login') {
      visits++;
      callback = url.searchParams.get('c_url');
      res.setHeader('Content-Type', 'text/html');
      return res.end('<a href="/finish">Sign in</a>');
    }
    if (url.pathname === '/finish') {
      return res.writeHead(302, { Location: callback, 'Set-Cookie': `sso=local; Domain=${domain}; Path=/; HttpOnly` }).end();
    }
    const reply = (status, data) => res.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify(data));
    const cookies = (req.headers.cookie || '').split('; ');
    if (!cookies.includes('sso=local')) return reply(401, { login_url: loginUrl });
    if (url.pathname === `${base}rest/v2/commons/context/enhanced/`) {
      // 每次初始化都更新会话，防止沿用上次的固定凭据也能通过测试。
      session++;
      res.setHeader('Set-Cookie', [
        `demo_sessionid=${session}; Domain=${upstream}; Path=${base}; HttpOnly`,
        'host_only=local; Path=/; HttpOnly',
      ]);
      return reply(200, { result: true, data: { CSRF_TOKEN: `local-${session}` } });
    }
    // 模拟没有把本地开发域名加入信任列表的后端，来源和会话需要分别校验。
    if (req.method === 'POST') {
      postOrigin = req.headers.origin;
      if (postOrigin !== new URL(target).origin || req.headers.host !== new URL(target).host) {
        return reply(403, { result: false, error_details: { code: 3300004, detail: 'Origin checking failed' } });
      }
    }
    if (req.method === 'POST' && url.pathname === `${base}rest/v2/iam/check_allowed_by_action_ids/` &&
        cookies.includes(`demo_sessionid=${session}`) && req.headers['x-csrftoken'] === `local-${session}`) {
      posts++;
      return reply(200, { result: true });
    }
    return reply(403, { result: false });
  });
  backend.listen(0, loopback);
  await once(backend, 'listening');
  t.after(() => backend.close());
  const port = backend.address().port;
  const target = `http://${upstream}:${port}${base}`;
  const loginUrl = `http://login.${domain}:${port}/login?app=monitor${base === '/' ? '' : '&c_url=old'}`;
  const agent = new http.Agent({
    lookup(name, options, done) {
      if (name !== upstream) return done(new Error('Unexpected target'));
      done(null, options.all ? [{ address: loopback, family: 4 }] : loopback, 4);
    },
  });
  t.after(() => agent.destroy());
  const { host, proxy } = resolveDevProxy({ devProxyUrl: target, proxy: { agent } });
  assert.equal(host, `appdev.${domain}`);
  const compiler = webpack({
    mode: 'development',
    entry: path.resolve(__dirname, '../src/monitor-api/axios/axios.ts'),
    plugins: [new webpack.DefinePlugin({ 'process.env.APP': JSON.stringify('pc') })],
    output: { filename: 'client.js', library: { type: 'window', name: 'monitorClient' } },
    resolve: { extensions: ['.ts', '.js', '.json'] },
    module: { rules: [{ test: /\.ts$/, loader: 'ts-loader', options: { transpileOnly: true, onlyCompileBundledFiles: true } }] },
    infrastructureLogging: { level: 'error' },
    stats: 'errors-only',
  });
  const server = new DevServer({
    host: loopback, port: 0, allowedHosts: [host], proxy: [proxy], static: false, setupExitSignals: false,
    client: false, hot: false, webSocketServer: false,
    setupMiddlewares(middlewares) {
      return [...middlewares, (req, res, next) => {
        if (req.path !== '/') return next();
        res.type('html').send(`<output>starting</output><script src="/client.js"></script><script>
          const client = window.monitorClient.default;
          client.get('rest/v2/commons/context/enhanced/?context_type=basic').then(result => {
            window.csrf_token = result.data.CSRF_TOKEN;
            return client.post('rest/v2/iam/check_allowed_by_action_ids/');
          }).then(() => document.querySelector('output').textContent = 'ready').catch(() => {});
        </script>`);
      }];
    },
  }, compiler);
  await server.start();
  t.after(async () => {
    await server.stop();
    await new Promise(resolve => compiler.close(resolve));
  });
  const browser = await chromium.launch({ args: [
    '--disable-background-networking', '--no-proxy-server',
    '--host-resolver-rules=MAP *.example.test 127.0.0.1, MAP * ~NOTFOUND, EXCLUDE 127.0.0.1',
  ] });
  t.after(() => browser.close());
  const context = await browser.newContext();
  const page = await context.newPage();
  const entry = `http://${host}:${server.server.address().port}/?bizId=24#/trace/example?type=a&tab=b`;
  await page.goto(entry);
  await page.waitForURL('**/login?**', { timeout: 8000 });
  assert.equal(new URL(page.url()).searchParams.get('app'), 'monitor');
  assert.equal(callback, entry);
  const post = page.waitForResponse(res => res.request().method() === 'POST', { timeout: 8000 });
  await page.getByRole('link', { name: 'Sign in' }).click();
  const response = await post;
  assert.equal(postOrigin, new URL(target).origin);
  assert.equal(response.status(), 200);
  await expect(page.locator('output')).toHaveText('ready');
  assert.equal(page.url(), entry);
  assert.equal(context.pages().length, 1);
  const cookies = await context.cookies(entry);
  assert.ok(cookies.some(c => c.name === 'demo_sessionid' && c.domain === `.${domain}` && c.path === '/' && c.httpOnly));
  assert.ok(cookies.some(c => c.name === 'host_only' && c.domain === host && c.httpOnly));
  await page.reload();
  await expect(page.locator('output')).toHaveText('ready');
  await page.close();
  const reopened = await context.newPage();
  await reopened.goto(entry);
  await expect(reopened.locator('output')).toHaveText('ready');
  assert.equal(visits, 1);
  assert.equal(posts, 3);
}
