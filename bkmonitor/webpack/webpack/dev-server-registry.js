const { randomUUID } = require('node:crypto');
const { once } = require('node:events');
const fs = require('node:fs');
const http = require('node:http');
const { isIPv6 } = require('node:net');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');
const colors = require('picocolors');

const { getFirstWatchBuild } = require('./ensure-apm-vue3-for-vue2');

const apps = ['pc', 'trace', 'apm', 'fta', 'external', 'mobile'];
const defaultPorts = { trace: 7002, apm: 7003, fta: 7004 };
const validPort = port => Number.isInteger(port) && port > 0 && port <= 65535;
const origin = (host, port) => new URL(`http://${isIPv6(host) ? `[${host}]` : host}:${port}`).origin;

// 选端口时就绑定最终的 HTTP Server。预探测后再释放会让两个并行启动的工作区选中同一个端口。
class DevHttpServer extends http.Server {
  async reserve(host, port) {
    super.listen({ host, port, exclusive: true });
    this.unref();
    await once(this, 'listening');
  }

  // webpack-dev-server 通过 server 工厂接管已绑定的实例，等它安装完中间件再接收请求。
  listen(options, ready) {
    if (!this.listening || Number(options.port) !== this.address().port) {
      throw new Error('Unexpected webpack-dev-server listen options');
    }
    this.ref();
    this.removeListener('request', starting);
    this.on('request', this.handler);
    process.nextTick(ready);
    return this;
  }
}

function createRegistry(directory, host, id) {
  fs.mkdirSync(directory, { recursive: true });
  function records() {
    const rows = [];
    for (const name of fs.readdirSync(directory)) {
      if (!name.endsWith('.json')) continue;
      const file = path.join(directory, name);
      const row = readJson(file);
      if (!row || !apps.includes(row.app) || !validPort(row.port) || name !== `${row.app}-${row.id}.json`) continue;
      if (!Number.isSafeInteger(row.pid) || row.pid <= 0) continue;
      try {
        process.kill(row.pid, 0);
      } catch (error) {
        if (error.code === 'ESRCH') fs.rmSync(file, { force: true });
        continue;
      }
      if (row.host === host) rows.push(row);
    }
    // 同一目录可同时跑两个主站。查询自身时优先返回当前实例，其他应用取最近启动且在线的实例。
    return rows.sort((a, b) => Number(b.id === id) - Number(a.id === id) || b.started - a.started);
  }

  async function find(app, rows = records()) {
    for (const row of rows) {
      if (row.app === app && (row.id === id || (await matchesInstance(host, row)))) return row.port;
    }
  }

  // 同一批并发资源共用一次主站身份检查，完成后不缓存，避免旧端口被复用时沿用授权。
  const checks = new Map();
  function isShellOrigin(source) {
    if (checks.has(source)) return checks.get(source);
    const shell = records().find(row => ['pc', 'external'].includes(row.app) && origin(host, row.port) === source);
    if (!shell) return false;
    const pending = matchesInstance(host, shell).finally(() => checks.delete(source));
    checks.set(source, pending);
    return pending;
  }

  function publish(server, app, port) {
    // 每个实例只删自己的文件，避免 nodemon 旧进程退出时删掉新进程的登记。
    const file = path.join(directory, `${app}-${id}.json`);
    const row = { app, id, host, port, pid: process.pid, started: Date.now() };
    fs.writeFileSync(`${file}.tmp`, JSON.stringify(row));
    fs.renameSync(`${file}.tmp`, file);
    const remove = () => fs.rmSync(file, { force: true });
    process.once('exit', remove);
    server.once('close', () => {
      process.off('exit', remove);
      remove();
    });
  }

  async function list() {
    const data = {};
    const rows = records();
    await Promise.all(
      apps.map(async app => {
        const port = await find(app, rows);
        if (port) data[app] = { port };
      })
    );
    return data;
  }

  return { find, isShellOrigin, list, publish };
}

// 仅使用当前进程配置的开发域名。即使异常退出后 PID 或端口被复用，也不能把另一个项目当作本项目。
function matchesInstance(host, { port, id }) {
  return new Promise(resolve => {
    const req = http.request({ host, port, method: 'HEAD', path: '/__dev__/identity', timeout: 1000 }, res => {
      res.resume();
      resolve(res.statusCode === 204 && res.headers['x-dev-instance'] === id);
    });
    req.on('timeout', () => req.destroy());
    req.on('error', () => resolve(false));
    req.end();
  });
}

function readJson(file) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch (error) {
    if (error.code !== 'ENOENT' && !(error instanceof SyntaxError)) throw error;
  }
}

async function reservePort(host, preferred, reserved, previous) {
  // nodemon 重启时旧进程可能还在退出，只对第一个候选短等一次。
  const candidates = previous ? [previous, previous, preferred] : [preferred, preferred];
  for (let port = preferred + 1; port <= Math.min(65535, preferred + 100); port++) {
    if (port !== previous && !reserved.has(port)) candidates.push(port);
  }
  for (const [index, port] of candidates.entries()) {
    if (index === 1) await delay(250);
    const server = new DevHttpServer(starting);
    try {
      await server.reserve(host, port);
      return server;
    } catch (error) {
      if (error.code !== 'EADDRINUSE') throw error;
    }
  }
  throw new Error(`No available development port for ${host} starting at ${preferred}`);
}

function starting(_req, res) {
  res.writeHead(503, { 'Retry-After': '1' }).end();
}

const corsHeaders = {
  'Access-Control-Allow-Methods': 'GET, POST, PUT, DELETE, PATCH, OPTIONS',
  'Access-Control-Allow-Headers':
    'traceparent, x-csrftoken, cookie, x-requested-with, source-app, authorization, content-type, accept, accept-encoding, accept-language, cache-control, pragma, origin, referer, user-agent, dnt',
  'Access-Control-Allow-Credentials': 'true',
};

async function createDevServer({
  app,
  host,
  port = 7001,
  appPorts = {},
  directory = path.resolve(__dirname, '../.cache/dev-server'),
  proxies = [],
  bridgeBuild = getFirstWatchBuild(),
}) {
  if (!apps.includes(app)) throw new Error(`Unknown development app: ${app}`);
  const ports = { pc: port, external: port, mobile: port, ...defaultPorts, ...appPorts };
  const reserved = new Set(apps.map(key => Number(ports[key])));
  if (![...reserved].every(validPort)) throw new Error('Invalid development port');
  const id = randomUUID();
  const registry = createRegistry(directory, host, id);
  const preferred = Number(ports[app]);
  const lastFile = path.join(directory, `${app}.last`);
  const last = readJson(lastFile);
  const restarting = last?.parent === process.ppid && last.host === host && last.preferred === preferred;
  const previous = restarting && validPort(last.port) && !reserved.has(last.port) ? last.port : undefined;
  const server = await reservePort(host, preferred, reserved, previous);
  const activePort = server.address().port;
  const listening = Promise.withResolvers();
  return {
    port: activePort,
    host,
    allowedHosts: [host],
    server: (_options, handler) => {
      server.handler = handler;
      return server;
    },
    onListening() {
      registry.publish(server, app, activePort);
      fs.writeFileSync(lastFile, JSON.stringify({ host, preferred, port: activePort, parent: process.ppid }));
      if (activePort !== preferred) console.info(`[dev] ${app} ${preferred} → ${activePort}`);
      listening.resolve();
    },
    proxy: proxies.map(proxy => ({
      ...proxy,
      onProxyRes(proxyRes, req, res) {
        proxy.onProxyRes?.(proxyRes, req, res);
        // 只保留本地中间件核验过的跨域响应头，避免代理上游覆盖主站来源。
        for (const key of Object.keys(proxyRes.headers)) {
          if (key.startsWith('access-control-allow-')) delete proxyRes.headers[key];
        }
        proxyRes.headers.vary = [proxyRes.headers.vary, 'Origin'].filter(Boolean).join(', ');
      },
    })),
    setupMiddlewares(middlewares, devServer) {
      setupStartupLog(
        devServer.compiler,
        server,
        registry,
        app,
        `${origin(host, activePort)}/`,
        listening.promise,
        bridgeBuild
      );
      const index = middlewares.findIndex(item => item.name === 'host-header-check');
      middlewares.splice(index + 1, 0, { name: 'dev-apps', middleware: devMiddleware(registry, host, id) });
      return middlewares;
    },
  };
}

function devMiddleware(registry, host, id) {
  return async (req, res, next) => {
    try {
      const { pathname, search } = new URL(req.url, 'http://localhost');
      if (pathname.startsWith('/__dev__/')) {
        res.setHeader('Cache-Control', 'no-store');
        if (pathname === '/__dev__/identity' && req.method === 'HEAD') {
          return res.writeHead(204, { 'X-Dev-Instance': id }).end();
        }
        if (pathname === '/__dev__/apps' && req.method === 'GET') {
          const data = await registry.list();
          return res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(data));
        }
        // 跨应用链接必须同步生成。到点击时再解析目标，浏览器跟随 302 时会保留原链接的 hash。
        const app = pathname.match(/^\/__dev__\/open\/(\w+)$/)?.[1];
        if (apps.includes(app) && req.method === 'GET') {
          const port = await registry.find(app);
          if (!port) return res.writeHead(503, { 'Content-Type': 'text/plain' }).end(`pnpm ${app}:dev`);
          return res.writeHead(302, { Location: `${origin(host, port)}/${search}` }).end();
        }
        return res.writeHead(404).end();
      }

      // 子应用可早于主站启动。按请求来源匹配当前工作区内仍在线的主站，禁止反射任意 Origin。
      const source = req.headers.origin;
      res.vary('Origin');
      if (source && source !== origin(host, req.socket.localPort) && (await registry.isShellOrigin(source))) {
        res.setHeader('Access-Control-Allow-Origin', source);
        for (const [key, value] of Object.entries(corsHeaders)) res.setHeader(key, value);
      }
      // axios 会添加 traceparent，预检不能转发给后端。
      if (req.method === 'OPTIONS') return res.writeHead(204).end();
      next();
    } catch (err) {
      next(err);
    }
  };
}

// 监听成功只代表端口已绑定。等首编、统计信息和服务表格都输出后，再单独留一行可点击的地址。
function setupStartupLog(compiler, server, registry, app, url, listening, bridgeBuild) {
  const name = 'DevServerStartupLog';
  let started = false;
  let printed = false;
  let pending;
  const printUrl = () => {
    if (pending) return;
    pending = setImmediate(() => {
      pending = undefined;
      if (server.listening) console.info(`\n${colors.green(`[dev] ${app}`)}  ${colors.bold(colors.cyan(url))}\n`);
    });
  };

  compiler.hooks.afterDone.tap(name, stats => {
    if (started || stats.hasErrors()) return;
    started = true;
    listening
      .then(() => registry.list())
      .then(data => {
        if (!server.listening) return;
        console.table(
          Object.fromEntries(
            apps
              .filter(key => data[key] || !['external', 'mobile'].includes(key))
              .map(key => [key, { port: data[key]?.port || '-', status: data[key] ? 'Running' : 'Not started' }])
          )
        );
      })
      .catch(error => console.warn('[dev]', error.message))
      .finally(() => {
        printed = true;
        printUrl();
      });
  });

  // 桥接包可能比宿主晚几十秒才输出产物清单。Webpack 文件缓存的警告也可能在首编后才出现。
  bridgeBuild?.then(() => {
    if (printed) printUrl();
  });
  compiler.hooks.infrastructureLog.tap(name, (source, type) => {
    if (printed && type === 'warn' && source.startsWith('webpack.cache.')) printUrl();
  });
}

module.exports = { createDevServer };
