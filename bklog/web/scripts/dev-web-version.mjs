/* Copyright (C) 2021 THL A29 Limited, a Tencent company, MIT License. */
/**
 * Single local static server for dual-build switching.
 *
 * Does NOT start V2/V3 webpack/vite. Serves one HTML that loads
 * static/dist/{v2|v3} entry assets based on window.RUN_WEB_VERSION.
 *
 * Runtime window.* is NOT hand-filled here. The page calls the same API as
 * local Vite/webpack development: /api/v1/meta/index_html_environment/.
 * This server only proxies /api (etc.) using packages/web-v2/local.settings.js.
 *
 * Version resolution priority:
 *   1) URL query (?RUN_WEB_VERSION=V2|V3 or hash query #/...?RUN_WEB_VERSION=V2|V3)
 *   2) Injected window.RUN_WEB_VERSION (server runtime / index_html_environment / run-web-version.js)
 *
 * Usage:
 *   node scripts/dev-web-version.mjs
 *   node scripts/dev-web-version.mjs --build
 */
import { spawnSync } from 'node:child_process';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { existsSync, readFileSync, statSync, writeFileSync } from 'node:fs';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { assembleWebIndex } from './assemble-web-index.mjs';

const require = createRequire(import.meta.url);
const { createProxyMiddleware } = require('http-proxy-middleware');
const { loadLocalEnv, devHost } = require('../dev-env.js');

const scriptDir = dirname(fileURLToPath(import.meta.url));
const webRoot = resolve(scriptDir, '..');
const distRoot = resolve(process.env.BKLOG_DIST_ROOT || join(webRoot, '../static/dist'));
const port = Number(process.env.BKLOG_WEB_VERSION_DEV_PORT || 4190);
const forceBuild = process.argv.includes('--build') || process.env.BKLOG_WEB_VERSION_DEV_BUILD === '1';

loadLocalEnv(resolve(webRoot, '.env.local'));

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.ttf': 'font/ttf',
  '.map': 'application/json',
};

function run(command, args, cwd, env = process.env) {
  const result = spawnSync(command, args, { cwd, env, stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status || 1);
}

function loadLocalSettings() {
  const settingsPath = resolve(webRoot, 'packages/web-v2/local.settings.js');
  if (!existsSync(settingsPath)) {
    console.warn('[dev-web-version] missing packages/web-v2/local.settings.js; API proxy disabled');
    return { devProxyUrl: '', proxy: [] };
  }
  const previous = process.cwd();
  try {
    process.chdir(webRoot);
    delete require.cache[require.resolve(settingsPath)];
    return require(settingsPath);
  } finally {
    process.chdir(previous);
  }
}

function ensureBuilds() {
  const missing = !existsSync(join(distRoot, 'v2/index.html')) || !existsSync(join(distRoot, 'v3/index.html'));
  if (!forceBuild && !missing) return;

  console.log(`[dev-web-version] ${forceBuild ? 'force ' : ''}building V2 + V3 → static/dist/{v2,v3}`);
  run(
    process.env.PNPM || 'pnpm',
    ['--ignore-workspace', 'run', 'build'],
    join(webRoot, 'packages/web-v3'),
    { ...process.env, NODE_ENV: 'production', BKLOG_WEB_DIST_VERSION: 'v3' },
  );
  run('npm', ['run', 'build'], join(webRoot, 'packages/web-v2'), {
    ...process.env,
    NODE_ENV: 'production',
    BKLOG_WEB_DIST_VERSION: 'v2',
    MONITOR_APP: 'log',
  });
}

function localizeIndex() {
  assembleWebIndex(distRoot);
  const indexPath = join(distRoot, 'index.html');
  let html = readFileSync(indexPath, 'utf8');

  // Local static serve has no Django/Mako. Keep only static URL bootstrap;
  // full window.* comes from /api/v1/meta/index_html_environment/ in the page.
  const localBootstrap = `<script>window.BK_STATIC_URL = '/static/dist';</script>`;
  if (html.includes('<!--BKLOG_RUNTIME_ENV-->')) {
    html = html.replace('<!--BKLOG_RUNTIME_ENV-->', localBootstrap);
  } else if (/<script>\s*window\.SITE_URL[\s\S]*?<\/script>/.test(html)) {
    html = html.replace(/<script>\s*window\.SITE_URL[\s\S]*?<\/script>/, localBootstrap);
  } else {
    html = html.replace('</head>', `${localBootstrap}\n  </head>`);
  }

  html = html.replaceAll('${TITLE}', '日志平台').replaceAll('${BK_STATIC_URL}', '/static/dist');

  writeFileSync(indexPath, html);
  writeFileSync(join(distRoot, 'run-web-version.js'), "window.RUN_WEB_VERSION = window.RUN_WEB_VERSION || 'V3';\n");
}

function resolveFile(urlPath) {
  const clean = decodeURIComponent((urlPath || '/').split('?')[0]);
  if (clean === '/' || clean === '/index.html') return join(distRoot, 'index.html');
  if (clean.startsWith('/static/dist/')) return join(distRoot, clean.slice('/static/dist/'.length));
  if (clean.startsWith('/v2/') || clean.startsWith('/v3/')) return join(distRoot, clean.slice(1));
  return join(distRoot, clean.replace(/^\//, ''));
}

function createApiProxy(settings) {
  const target = String(settings.devProxyUrl || '').replace(/\/+$/, '');
  if (!target) return null;
  const proxyEntry = Array.isArray(settings.proxy) ? settings.proxy[0] : null;
  return createProxyMiddleware({
    target,
    changeOrigin: true,
    secure: proxyEntry?.secure !== false,
    context: proxyEntry?.context || ['/api', '/rest', '/version_log', '/alert', '/query-api'],
    headers: { ...(proxyEntry?.headers || {}) },
    on: {
      error(err, _req, res) {
        console.error('[dev-web-version] proxy error', err.message);
        if (res && !res.headersSent) {
          res.writeHead(502, { 'content-type': 'text/plain; charset=utf-8' });
          res.end(`Proxy error: ${err.message}`);
        }
      },
    },
  });
}

ensureBuilds();
const localSettings = loadLocalSettings();
localizeIndex();

if (!existsSync(join(distRoot, 'v2/index.html')) || !existsSync(join(distRoot, 'v3/index.html'))) {
  console.error('[dev-web-version] dist/v2 or dist/v3 still missing');
  process.exit(1);
}

const apiProxy = createApiProxy(localSettings);

createServer((req, res) => {
  const urlPath = (req.url || '/').split('?')[0];
  const isApi =
    urlPath === '/api' ||
    urlPath.startsWith('/api/') ||
    urlPath.startsWith('/rest/') ||
    urlPath.startsWith('/version_log') ||
    urlPath.startsWith('/alert') ||
    urlPath.startsWith('/query-api');

  if (apiProxy && isApi) {
    return apiProxy(req, res, () => {
      res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
      res.end(`Proxy miss: ${req.url}`);
    });
  }

  const file = resolveFile(req.url || '/');
  if (!existsSync(file) || !statSync(file).isFile()) {
    res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' });
    res.end(`Not found: ${req.url}`);
    return;
  }
  res.writeHead(200, {
    'content-type': MIME[extname(file)] || 'application/octet-stream',
    'cache-control': 'no-store',
  });
  res.end(readFileSync(file));
}).listen(port, '0.0.0.0', () => {
  const base = `http://${devHost()}:${port}`;
  console.log(`[dev-web-version] serving ${distRoot}`);
  console.log(`[dev-web-version] env via /api/v1/meta/index_html_environment/ → ${localSettings.devProxyUrl || '(no proxy)'}`);
  console.log(`[dev-web-version] ${base}/?RUN_WEB_VERSION=V3`);
  console.log(`[dev-web-version] ${base}/?RUN_WEB_VERSION=V2`);
});
