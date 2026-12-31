const assert = require('node:assert/strict');
const { test } = require('node:test');

const { resolveDevProxy } = require('../webpack/dev-proxy');

test('the development host and Cookie scope use at most the last three hostname labels', () => {
  for (const [target, domain] of [
    ['https://xx.com', 'xx.com'],
    ['http://Test.XX.com:8080/o/demo/', 'test.xx.com'],
    ['https://api.test.xx.com', 'test.xx.com'],
    ['https://api.zone.test.xx.com./', 'test.xx.com'],
  ]) {
    const { host, proxy } = resolveDevProxy({ devProxyUrl: target });
    assert.equal(host, `appdev.${domain}`);
    assert.equal(proxy.cookieDomainRewrite, domain);
    assert.equal(proxy.target, target);
    assert.ok(proxy.context.includes('/rest'));
  }
});

test('an explicit host is retained and only a complete label boundary matches the domain', t => {
  const warn = t.mock.method(console, 'warn', () => {});
  const proxy = { target: 'https://api.test.xx.com', context: ['/custom'] };
  const settings = resolveDevProxy({ host: 'custom.test.xx.com', proxy, devProxyUrl: 'https://xx.com' });
  assert.equal(settings.host, 'custom.test.xx.com');
  assert.deepEqual(settings.proxy.context, ['/custom']);
  assert.equal(settings.proxy.cookieDomainRewrite, 'test.xx.com');
  assert.equal(warn.mock.callCount(), 0);
  for (const host of ['appdev.xx.com', 'not-test.xx.com']) {
    const config = resolveDevProxy({ host, proxy });
    assert.equal(config.host, host);
    assert.ok(!config.proxy.cookieDomainRewrite);
  }
  assert.equal(warn.mock.callCount(), 2);
  assert.match(warn.mock.calls[0].arguments[0], /appdev\.test\.xx\.com/);
});

test('local addresses do not create a shared domain and settings without a target keep the original defaults', () => {
  for (const devProxyUrl of ['http://localhost:8000', 'http://127.0.0.1', 'http://[::1]:8080']) {
    const config = resolveDevProxy({ devProxyUrl });
    assert.equal(config.host, 'localhost');
    assert.ok(!config.proxy.cookieDomainRewrite);
  }
  assert.deepEqual(resolveDevProxy({ port: 7101 }), { port: 7101 });
});

test('only same-origin development writes use the monitor target origin, without its deployment path', () => {
  const host = 'appdev.stage.example.test';
  const upstream = 'https://api.stage.example.test:8443';
  const address = `${host}:7101`;
  const source = `http://${address}`;
  const secondary = { target: 'https://logs.example.test' };
  const settings = resolveDevProxy({
    devProxyUrl: 'https://other.example.test/',
    proxy: {
      target: `${upstream}/o/demo/`,
      onProxyReq(request, req) {
        request.setHeader('X-Custom', 'kept');
        if (req.method === 'PUT' && req.headers.origin === source) request.removeHeader('Origin');
      },
    },
    logProxy: secondary,
    tenantProxy: secondary,
  });
  function forward(method, origin, requestHost = address, localPort = 7101) {
    const headers = { host: requestHost, origin };
    const sent = new Headers(origin === undefined ? {} : { origin });
    const request = { setHeader: (name, value) => sent.set(name, value), removeHeader: name => sent.delete(name) };
    settings.proxy.onProxyReq(request, { method, headers, socket: { localPort } });
    assert.equal(sent.get('X-Custom'), 'kept');
    assert.equal(headers.origin, origin);
    return sent.get('Origin');
  }
  for (const method of ['POST', 'PUT', 'PATCH', 'DELETE']) {
    assert.equal(forward(method, source), upstream);
  }
  for (const origin of ['null', 'https://other.example.test', `http://${host}:7102`, `https://${address}`, `http://${host}.invalid:7101`]) {
    assert.equal(forward('POST', origin), origin);
  }
  assert.equal(forward('POST', undefined), null);
  assert.equal(forward('POST', source, 'other.example.test:7101'), source);
  assert.equal(forward('POST', source, address, 7102), source);
  assert.equal(forward('POST', source, address, null), source);
  assert.equal(forward('POST', `http://${host}`, host, 80), upstream);
  assert.equal(forward('OPTIONS', source), source);
  assert.equal(forward('GET', source), source);
  assert.equal(settings.logProxy, secondary);
  assert.equal(settings.tenantProxy, secondary);
});
