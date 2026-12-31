const assert = require('node:assert/strict');
const { once } = require('node:events');
const fs = require('node:fs');
const http = require('node:http');
const { createRequire } = require('node:module');
const os = require('node:os');
const path = require('node:path');
const { PassThrough } = require('node:stream');
const { test } = require('node:test');
const colors = require('picocolors');
const webpack = require('webpack');
const DevServer = require('webpack-dev-server');
const WebSocket = createRequire(require.resolve('webpack-dev-server'))('ws');

const { createDevServer } = require('../webpack/dev-server-registry');
const { forwardWatchOutput } = require('../webpack/ensure-apm-vue3-for-vue2');

const host = '127.0.0.1';
const origin = port => `http://${host}:${port}`;

async function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'monitor-dev-'));
  const cleanup = [];
  t.after(async () => {
    for (const stop of cleanup.reverse()) await stop();
    fs.rmSync(root, { recursive: true, force: true });
  });

  // 让上游占用首选端口，同时检查代理不会直接沿用上游的宽松跨域响应头。
  async function occupy(port = 0) {
    const server = http.createServer((req, res) => {
      if (req.url === '/__dev__/identity') return res.writeHead(204, { 'X-Dev-Instance': 'another-instance' }).end();
      res.writeHead(200, { 'Access-Control-Allow-Origin': '*' }).end('proxied');
    });
    server.listen(port, host);
    await once(server, 'listening');
    cleanup.push(() => new Promise(resolve => server.close(resolve)));
    return server.address().port;
  }

  let port = await occupy();
  while (port > 65520) port = await occupy();
  const appPorts = { trace: port + 1, apm: port + 2, fta: port + 3 };
  async function start(app, workspace = 'first', enableHmr = false, bridgeBuild) {
    const directory = path.join(root, workspace);
    const options = await createDevServer({
      app, host, port, appPorts, directory, bridgeBuild,
      proxies: [{ context: ['/rest'], target: origin(port), changeOrigin: true }],
    });
    const compiler = webpack({
      mode: 'development',
      entry: 'data:text/javascript,export default 1',
      output: { filename: 'bundle.js', path: path.join(root, 'dist') },
      infrastructureLogging: { level: 'error' },
      stats: 'errors-only',
    });
    const server = new DevServer({
      ...options,
      setupExitSignals: false,
      ...(enableHmr ? {} : { client: false, hot: false, webSocketServer: false }),
    }, compiler);
    async function stop() {
      if (!server.server) return;
      await server.stop();
      await new Promise(resolve => compiler.close(resolve));
    }
    cleanup.push(stop);
    await server.start();
    const actual = server.server.address().port;
    assert.equal(actual, options.port);
    const url = origin(actual);
    return { compiler, directory, port: actual, url, stop, apps: async () => (await fetch(`${url}/__dev__/apps`)).json() };
  }
  return { port, start, occupy };
}

test('首编统计和状态表之后输出实际地址，桥接包晚完成时在末尾补印，普通热更新不重复打印', async t => {
  const lines = [];
  t.mock.method(console, 'table', () => lines.push('table'));
  t.mock.method(console, 'info', value => lines.push(value.trim()));
  const { start, port } = await fixture(t);
  const vite = new PassThrough();
  const terminal = new PassThrough();
  terminal.on('data', chunk => lines.push(chunk.toString()));
  const pc = await start('pc', 'first', false, forwardWatchOutput(vite, terminal));
  assert.notEqual(pc.port, port);
  const link = `${colors.green('[dev] pc')}  ${colors.bold(colors.cyan(`${pc.url}/`))}`;
  await (await fetch(pc.url + '/bundle.js')).text();
  await t.waitFor(() => assert.equal(lines.at(-1), link));
  assert.equal(lines.at(-2), 'table');
  assert.equal(lines.filter(line => line === link).length, 1);
  // 模拟带颜色的 Vite 日志在子进程管道中分成两个数据块。
  vite.write('\x1b[36mbuilt in 66');
  vite.write('939ms.\x1b[0m\n');
  await t.waitFor(() => assert.equal(lines.at(-1), link));
  assert.equal(lines.slice(-3, -1).join(''), '\x1b[36mbuilt in 66939ms.\x1b[0m\n');
  vite.end('built in 345ms.\n');
  await t.waitFor(() => assert.equal(lines.at(-1), 'built in 345ms.\n'));
  const count = lines.length;
  pc.compiler.hooks.afterDone.call({ hasErrors: () => false });
  await new Promise(setImmediate);
  assert.equal(lines.length, count);
});

test('并发启动跳过其他应用预留端口，跨工作区不共用子应用，重启后读取新地址', async t => {
  const { port, start, occupy } = await fixture(t);
  const [pc, other] = await Promise.all([start('pc'), start('pc', 'second')]);
  assert.notEqual(pc.port, other.port);
  assert.ok(pc.port >= port + 4 && other.port >= port + 4);

  const apm = await start('apm');
  assert.deepEqual(await pc.apps(), { pc: { port: pc.port }, apm: { port: apm.port } });
  assert.deepEqual(await other.apps(), { pc: { port: other.port } });
  const secondPc = await start('pc');
  assert.notEqual(pc.port, secondPc.port);
  assert.equal((await pc.apps()).pc.port, pc.port);
  assert.equal((await secondPc.apps()).pc.port, secondPc.port);
  await secondPc.stop();
  const open = server => fetch(`${server.url}/__dev__/open/apm?bizId=1`, { redirect: 'manual' });
  assert.equal((await open(other)).status, 503);
  const name = fs.readdirSync(apm.directory).find(name => name.startsWith('apm-') && name.endsWith('.json'));
  const record = path.join(apm.directory, name);
  const stale = fs.readFileSync(record);
  await apm.stop();
  assert.ok(!fs.existsSync(record));
  assert.deepEqual(await pc.apps(), { pc: { port: pc.port } });
  // 模拟异常退出后 PID 和端口同时被复用。新服务即使也有身份接口，仍不能接管旧记录。
  await occupy(apm.port);
  fs.writeFileSync(record, stale);
  assert.equal((await open(pc)).status, 503);
  const next = await start('apm');
  assert.notEqual(next.port, apm.port);
  assert.deepEqual((await pc.apps()).apm, { port: next.port });
  const redirect = await open(pc);
  assert.equal(redirect.status, 302);
  assert.equal(redirect.headers.get('location'), `${next.url}/?bizId=1`);
});

test('子应用端口冲突后热更新客户端和 WebSocket 使用同一个实际端口', async t => {
  const { port, start, occupy } = await fixture(t);
  const pc = await start('pc');
  await occupy(port + 1);
  const trace = await start('trace', 'first', true);
  assert.notEqual(trace.port, port + 1);
  const bundle = await (await fetch(trace.url + '/bundle.js')).text();
  assert.ok(bundle.includes(`port=${trace.port}`));
  const socket = new WebSocket(`ws://${host}:${trace.port}/ws`, { origin: pc.url });
  try {
    const [event] = await once(socket, 'message', { signal: AbortSignal.timeout(5000) });
    assert.equal(JSON.parse(event).type, 'hot');
  } finally {
    socket.terminate();
  }
});

test('子应用先启动，资源、预检与代理响应只允许本工作区当前主应用跨域', async t => {
  const { start, occupy } = await fixture(t);
  const trace = await start('trace');
  assert.deepEqual(await trace.apps(), { trace: { port: trace.port } });
  const pc = await start('pc');
  const other = await start('pc', 'second');

  async function check(source, allowed) {
    for (const [method, route] of [['GET', '/bundle.js'], ['GET', '/rest/test'], ['OPTIONS', '/rest/test']]) {
      const response = await fetch(trace.url + route, { method, headers: { Origin: source.url } });
      const expected = allowed ? source.url : null;
      assert.equal(response.headers.get('access-control-allow-origin'), expected, `${method} ${route}`);
      if (method === 'OPTIONS') {
        assert.equal(response.status, 204);
        if (allowed) assert.match(response.headers.get('access-control-allow-headers'), /traceparent/i);
      } else {
        assert.equal(response.status, 200);
        const body = await response.text();
        if (route === '/rest/test') assert.equal(body, 'proxied');
      }
    }
  }
  await check(pc, true);
  await check(other, false);
  await pc.stop();
  await occupy(pc.port);
  const next = await start('pc');
  await check(pc, false);
  await check(next, true);
});
