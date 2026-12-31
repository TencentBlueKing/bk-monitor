const { isIP } = require('node:net');

const MONITOR_ROUTES = [
  '/apm',
  '/rest',
  '/fta',
  '/weixin',
  '/version_log',
  '/calendars',
  '/alert',
  '/query-api',
  '/ai_agent',
  '/ai_whale',
  '/rum',
];

function resolveDevProxy(local) {
  const target = local.proxy?.target || local.devProxyUrl;
  if (!target) return local;
  const url = new URL(target);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password || url.search || url.hash) {
    throw new Error('Invalid development proxy target');
  }

  // 登录站直接给浏览器写 Cookie，开发域名必须落在同一作用域内，不能靠代理扩大登录站的授权范围。
  const hostname = url.hostname.replace(/\.$/, '');
  const domain = hostname.includes('.') && !isIP(hostname) ? hostname.split('.').slice(-3).join('.') : '';
  const suggested = domain ? `appdev.${domain}` : 'localhost';
  const host = local.host || suggested;
  const normalized = host.toLowerCase().replace(/\.$/, '');
  const matches = domain && (normalized === domain || normalized.endsWith(`.${domain}`));
  if (domain && !matches) {
    console.warn(
      `[dev proxy] 本地域名 ${host} 不在 Cookie 作用域 ${domain} 内，可能无法共享登录态。建议使用 ${suggested} 并确认其指向本机。`
    );
  }

  const base = url.pathname.replace(/\/+$/, '');
  const localHost = isIP(host) === 6 ? `[${host}]` : host;
  const onProxyReq = local.proxy?.onProxyReq;
  return {
    ...local,
    host,
    devProxyUrl: target,
    proxy: {
      context: MONITOR_ROUTES,
      changeOrigin: true,
      ...local.proxy,
      target,
      onProxyReq(proxyReq, req, res) {
        const { host: requestHost, origin } = req.headers;
        const port = req.socket?.localPort;
        onProxyReq?.(proxyReq, req, res);
        // changeOrigin 只改 Host。仅转换当前开发服务的同源写请求，不能把外站请求变成可信来源。
        if (!origin || !port || !['POST', 'PUT', 'PATCH', 'DELETE'].includes(req.method)) return;
        const localUrl = new URL(`http://${localHost}:${port}`);
        if (requestHost === localUrl.host && origin === localUrl.origin) {
          proxyReq.setHeader('Origin', url.origin);
        }
      },
      // 仅改写上游明确设置的 Domain。无 Domain 的 Cookie 仍只属于当前主机。
      cookieDomainRewrite: matches ? domain : false,
      // 代理会为请求加上部署路径，返回的会话 Cookie 需映射回本地请求路径。
      ...(base && { cookiePathRewrite: { [base]: '/', [`${base}/`]: '/' } }),
    },
  };
}

module.exports = { resolveDevProxy };
