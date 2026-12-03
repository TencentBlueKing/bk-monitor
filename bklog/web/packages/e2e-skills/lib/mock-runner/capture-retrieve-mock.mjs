/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { chromium } from 'playwright';

import {
  PLACEHOLDER,
  applyBaseUrl,
  buildEntryUrl,
  loadMockConfig,
  originOf,
  resolveBaseUrl,
  rewriteOriginText,
  toAbsoluteUrl,
} from './mock-base-url.mjs';

import { HERE, ARCH, WEB, CASES_DIR, MOCK_ROOT, REPO, PLAYWRIGHT_BIN, assertDocsReady, loadCompileCaseToSpec, loadParseCaseYaml } from './context.mjs';
const DEFAULT_ENTRY = {
  path: process.env.BKLOG_E2E_ENTRY_PATH || '/retrieve',
  query: {
    spaceUid: process.env.BKLOG_E2E_SPACE_UID || '',
    bizId: process.env.BKLOG_E2E_BIZ_ID || '',
  },
};
const DEFAULT_STORAGE = path.join(WEB, '.aafe/e2e/auth/mcp-local.json');
const API_PREFIXES = [
  '/api/',
  '/search/',
  '/field/',
  '/clustering',
  '/bizs/',
  '/databus/',
  '/share/',
  '/index_set/',
  '/alert',
  '/rest/',
  '/query-api/',
  '/apm/',
  '/fta/',
  '/weixin/',
  '/version_log/',
  '/calendars/',
  '/favorite',
];
const SKIP_PATH = /hot-update|__webpack|sockjs|favicon|\.(?:js|css|map|png|jpe?g|gif|svg|ico|woff2?|ttf|eot)(?:\?|$)/i;
const SENSITIVE_HEADER = /^(cookie|set-cookie|authorization|x-csrftoken)$/i;

function usage() {
  return `Usage:
  node packages/e2e-skills/lib/mock-runner/capture-retrieve-mock.mjs [--url=<retrieve-url>] [--base-url=<origin>] [--out=<dir>] [--storage-state=<file>] [--headed]

  baseUrl 优先级：--base-url > BKLOG_MOCK_BASE_URL > mock/config.json
`;
}

function parseArgs(argv) {
  const out = {
    url: '',
    baseUrl: '',
    outDir: '',
    storageState: DEFAULT_STORAGE,
    headed: false,
    help: false,
    settleMs: 8000,
    full: true,
  };
  for (const arg of argv) {
    if (arg === '--help' || arg === '-h') out.help = true;
    else if (arg === '--headed') out.headed = true;
    else if (arg === '--full') out.full = true;
    else if (arg === '--no-full') out.full = false;
    else if (arg.startsWith('--url=')) out.url = arg.slice('--url='.length);
    else if (arg.startsWith('--base-url=')) out.baseUrl = arg.slice('--base-url='.length);
    else if (arg.startsWith('--out=')) out.outDir = arg.slice('--out='.length);
    else if (arg.startsWith('--storage-state=')) out.storageState = arg.slice('--storage-state='.length);
    else if (arg.startsWith('--settle-ms=')) out.settleMs = Number(arg.slice('--settle-ms='.length)) || out.settleMs;
  }
  return out;
}

function parseEntry(pageUrl) {
  const parsed = new URL(pageUrl);
  const hash = parsed.hash || '';
  const hashPath = hash.replace(/^#/, '');
  const [rawPath, rawQuery = ''] = hashPath.split('?');
  const query = Object.fromEntries(new URLSearchParams(rawQuery));
  const pathName = rawPath || parsed.pathname;
  const indexSetId = (pathName.match(/\/retrieve\/([^/?#]+)/) || [])[1] || query.indexId || '';
  return {
    path: pathName,
    query,
    indexSetId,
    spaceUid: query.spaceUid || '',
    bizId: query.bizId || query.bkBizId || '',
    capturedOrigin: parsed.origin,
  };
}

function persistEntry(entry) {
  return {
    url: buildEntryUrl(entry),
    origin: PLACEHOLDER,
    path: entry.path,
    query: entry.query,
    indexSetId: entry.indexSetId,
    spaceUid: entry.spaceUid,
    bizId: entry.bizId,
  };
}

function sceneId(entry) {
  return entry.indexSetId ? `retrieve-${entry.indexSetId}` : 'retrieve';
}

function resolveOutDir(cliOut, entry) {
  if (cliOut) return path.isAbsolute(cliOut) ? cliOut : path.resolve(WEB, cliOut);
  if (MOCK_ROOT) return path.join(MOCK_ROOT, sceneId(entry));
  if (ARCH) return path.join(ARCH, 'mock', sceneId(entry));
  throw new Error('mock out dir unresolved: configure e2e.localMock.dataRoot or pass --out=');
}

function isApiRequest(url, resourceType) {
  if (resourceType && !['xhr', 'fetch'].includes(resourceType)) return false;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (SKIP_PATH.test(parsed.pathname)) return false;
  return API_PREFIXES.some((prefix) => parsed.pathname.startsWith(prefix) || parsed.pathname.includes(prefix));
}

function sanitizeHeaders(headers = {}) {
  const out = {};
  for (const [key, value] of Object.entries(headers)) {
    if (SENSITIVE_HEADER.test(key)) continue;
    out[key] = value;
  }
  return out;
}

function safeSegment(value) {
  return String(value || '')
    .replace(/^\/+|\/+$/g, '')
    .replace(/[^A-Za-z0-9._-]+/g, '_')
    .replace(/_+/g, '_')
    .slice(0, 120) || 'root';
}

function shortHash(value) {
  return createHash('sha1').update(String(value || '')).digest('hex').slice(0, 8);
}

function recordFileName(record, index) {
  const seq = String(index + 1).padStart(3, '0');
  const bodyKey = record.request?.bodyText || record.search || '';
  return `${seq}-${record.method}-${safeSegment(record.pathname)}-${shortHash(bodyKey)}.json`;
}

function looksLoggedOut(url) {
  return /(?:^|[/#?])(?:login|signin|sign-in|sso|cas|oauth|auth|passport)(?:[/?#]|$)/i.test(String(url || ''));
}

async function readResponseBody(response) {
  const contentType = String(response.headers()['content-type'] || '');
  try {
    if (contentType.includes('application/json') || contentType.includes('+json')) {
      return { body: await response.json(), bodyText: await response.text() };
    }
    const text = await response.text();
    if (!text) return { body: null, bodyText: '' };
    try {
      return { body: JSON.parse(text), bodyText: text };
    } catch {
      return { body: text, bodyText: text };
    }
  } catch {
    return { body: null, bodyText: '' };
  }
}

async function captureRecord(response) {
  const request = response.request();
  const url = response.url();
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  const { body, bodyText } = await readResponseBody(response);
  let requestBody = null;
  let requestBodyText = '';
  try {
    requestBodyText = request.postData() || '';
    if (requestBodyText) {
      try {
        requestBody = JSON.parse(requestBodyText);
      } catch {
        requestBody = requestBodyText;
      }
    }
  } catch {
    requestBody = null;
  }
  const capturedOrigin = parsed.origin;
  return {
    method: request.method().toUpperCase(),
    url: `${parsed.pathname}${parsed.search}`,
    origin: PLACEHOLDER,
    pathname: parsed.pathname,
    search: parsed.search,
    status: response.status(),
    ok: response.ok(),
    resourceType: request.resourceType(),
    headers: applyBaseUrl(sanitizeHeaders(response.headers()), { fromOrigin: capturedOrigin, mode: 'placeholder' }),
    request: {
      headers: applyBaseUrl(sanitizeHeaders(request.headers()), { fromOrigin: capturedOrigin, mode: 'placeholder' }),
      body: requestBody,
      bodyText: requestBodyText,
    },
    body,
    bodyText,
    capturedAt: new Date().toISOString(),
  };
}

/** AI-Native features/retrieval service URL templates → pathname matchers for coverage. */
const AI_NATIVE_RETRIEVAL_APIS = [
  { id: 'retrieve.search', pattern: /\/search\/index_set\/[^/]+\/search\/?/ },
  { id: 'retrieve.fields', pattern: /\/search\/index_set\/[^/]+\/fields\/?/ },
  { id: 'retrieve.histogram', pattern: /\/search\/index_set\/[^/]+\/aggs\/date_histogram\/?/ },
  { id: 'retrieve.terms', pattern: /\/search\/index_set\/[^/]+\/aggs\/terms\/?/ },
  { id: 'retrieve.config', pattern: /\/search\/index_set\/[^/]+\/config\/?/ },
  { id: 'retrieve.history', pattern: /\/search\/index_set\/[^/]+\/history\/?/ },
  { id: 'retrieve.context', pattern: /\/search\/index_set\/[^/]+\/context\/?/ },
  { id: 'retrieve.tail_f', pattern: /\/search\/index_set\/[^/]+\/tail_f\/?/ },
  { id: 'retrieve.operators', pattern: /\/search\/index_set\/operators\/?/ },
  { id: 'retrieve.index_set_list', pattern: /\/search\/index_set\/?$/ },
  { id: 'field.topk', pattern: /\/field\/index_set\/fetch_topk_list\/?/ },
  { id: 'field.stats_info', pattern: /\/field\/index_set\/statistics\/info\/?/ },
  { id: 'field.stats_graph', pattern: /\/field\/index_set\/statistics\/graph\/?/ },
  { id: 'favorite.list', pattern: /\/search\/favorite\/?/ },
  { id: 'favorite.list_by_group', pattern: /\/search\/favorite\/list_by_group\/?/ },
  { id: 'favorite.group', pattern: /\/search\/favorite_group\/?/ },
  { id: 'clustering.config', pattern: /\/clustering_config\/[^/]+\/config\/?/ },
  { id: 'clustering.pattern_search', pattern: /\/pattern\/[^/]+\/search\/?/ },
  { id: 'clustering.group_fields', pattern: /\/pattern\/[^/]+\/group_fields\/?/ },
  { id: 'graph.chart', pattern: /\/search\/index_set\/[^/]+\/chart\/?/ },
  { id: 'graph.generate_sql', pattern: /\/search\/index_set\/[^/]+\/generate_sql\/?/ },
  { id: 'union.search', pattern: /\/search\/index_set\/union_search\/?/ },
  { id: 'meta.mine', pattern: /\/api\/v1\/meta\/mine\/?/ },
  { id: 'bizs', pattern: /\/bizs\/?/ },
];

function buildAiNativeCoverage(records) {
  const pathnames = records.map((item) => item.pathname || '');
  const matched = [];
  const missing = [];
  for (const api of AI_NATIVE_RETRIEVAL_APIS) {
    const hit = pathnames.find((pathname) => api.pattern.test(pathname));
    if (hit) matched.push({ id: api.id, pathname: hit });
    else missing.push({ id: api.id });
  }
  return {
    module: 'features/retrieval',
    source: 'packages/web-v3/ai-native/modules/features-retrieval.json',
    matched,
    missing,
    uniquePathnames: [...new Set(pathnames)].sort(),
  };
}

async function waitRetrieveReady(page) {
  const selectors = [
    '.v3-bklog-root',
    '.search-bar-row',
    '.v3-bklog-toolbar',
    '.bklog-v3-root',
    '.retrieve-v3',
    '[class*="retrieve"]',
    '#app',
  ];
  let found = false;
  for (const selector of selectors) {
    try {
      await page.waitForSelector(selector, { timeout: 8000, state: 'attached' });
      found = true;
      break;
    } catch {
      // try next
    }
  }
  if (!found) {
    await page.waitForLoadState('domcontentloaded').catch(() => {});
  }
  await Promise.race([
    page.waitForResponse(
      (response) =>
        /\/(?:search\/index_set|api\/v1|favorite|clustering_config|bizs)\//.test(response.url()) &&
        ['xhr', 'fetch'].includes(response.request().resourceType()),
      { timeout: 20000 },
    ),
    page.waitForTimeout(8000),
  ]).catch(() => null);
}

/**
 * Drive V3 retrieval feature points from AI-Native RouteQueryTab + common panels
 * so mock capture covers origin / clustering / graph / grep / favorite / fields.
 */
async function exploreRetrievalFeatures(page, { settleMs = 2500 } = {}) {
  const visited = [];
  const clickText = async (texts) => {
    for (const text of texts) {
      const loc = page.getByText(text, { exact: true }).first();
      if (await loc.count().catch(() => 0)) {
        try {
          await loc.click({ timeout: 3000 });
          visited.push(text);
          await page.waitForTimeout(settleMs);
          return true;
        } catch {
          // continue
        }
      }
    }
    return false;
  };

  // Result tabs (workspace/index.type.tsx RouteQueryTab)
  await clickText(['原始日志', 'Original Log']);
  await clickText(['日志聚类', 'Log Clustering']);
  await clickText(['图表分析', 'Chart Analysis']);
  await clickText(['Grep模式', 'Grep', 'Grep模式']);

  // Favorite / fields / history side panels when visible
  await clickText(['收藏', 'Favorite']);
  await clickText(['字段', 'Fields', '字段过滤']);
  await clickText(['历史', 'History', '检索历史']);

  // Field stats / topk often triggered from field list; best-effort open first field chip
  const fieldItem = page.locator('.field-item, .field-list-item, .bklog-field-item, [class*="field-filter"] .item').first();
  if (await fieldItem.count().catch(() => 0)) {
    try {
      await fieldItem.click({ timeout: 2000 });
      visited.push('field-item');
      await page.waitForTimeout(settleMs);
    } catch {
      // ignore
    }
  }

  // Open first log row context / expand if available
  const logRow = page.locator('.origin-log-list .list-item, .log-row, .bklog-result-row, tr.is-row').first();
  if (await logRow.count().catch(() => 0)) {
    try {
      await logRow.click({ timeout: 2000 });
      visited.push('log-row');
      await page.waitForTimeout(Math.min(settleMs, 2000));
      await clickText(['上下文', 'Context', '实时日志', 'Real-time']);
    } catch {
      // ignore
    }
  }

  // Return to origin for a stable final screenshot
  await clickText(['原始日志', 'Original Log']);
  return visited;
}

function withTab(pageUrl, tab) {
  const parsed = new URL(pageUrl);
  const hash = parsed.hash || '#/';
  const [rawPath, rawQuery = ''] = hash.replace(/^#/, '').split('?');
  const params = new URLSearchParams(rawQuery);
  params.set('tab', tab);
  parsed.hash = `#${rawPath}?${params.toString()}`;
  return parsed.toString();
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }

  const mockConfig = await loadMockConfig();
  const baseUrl = resolveBaseUrl({ cliBaseUrl: args.baseUrl, config: mockConfig });
  if (!baseUrl && !args.url) {
    throw new Error('baseUrl missing: set --base-url, BKLOG_MOCK_BASE_URL, or mock/config.json');
  }
  const pageUrl = args.url || toAbsoluteUrl(buildEntryUrl(DEFAULT_ENTRY, baseUrl, 'relative'), baseUrl);
  const entry = parseEntry(pageUrl);
  const outDir = resolveOutDir(args.outDir, entry);
  const responsesDir = path.join(outDir, 'responses');
  const harPath = path.join(outDir, 'network.har');
  const storageState = path.isAbsolute(args.storageState)
    ? args.storageState
    : path.resolve(WEB, args.storageState);

  if (!existsSync(storageState)) {
    throw new Error(`storageState missing: ${storageState}`);
  }

  await rm(outDir, { recursive: true, force: true });
  await mkdir(responsesDir, { recursive: true });

  const records = [];
  const browser = await chromium.launch({ headless: !args.headed });
  const context = await browser.newContext({
    storageState,
    recordHar: {
      path: harPath,
      mode: 'minimal',
      content: 'embed',
      urlFilter:
        /\/(?:api|search|field|clustering|bizs|databus|share|index_set|alert|rest|query-api|apm|fta|weixin|version_log|calendars|favorite)\//,
    },
  });
  const page = await context.newPage();

  page.on('response', async (response) => {
    try {
      const request = response.request();
      if (!isApiRequest(response.url(), request.resourceType())) return;
      const record = await captureRecord(response);
      if (record) records.push(record);
    } catch {
      // ignore failed body reads (canceled / opaque)
    }
  });

  try {
    await page.goto(pageUrl, { waitUntil: 'domcontentloaded', timeout: 60000 });
    const openedUrl = page.url();
    if (originOf(openedUrl) !== originOf(pageUrl) || looksLoggedOut(openedUrl)) {
      throw new Error(`login-redirect pageUrl-host=${originOf(openedUrl)}`);
    }

    const mine = await page.request.get(new URL('/api/v1/meta/mine/', pageUrl).href, { timeout: 20000 });
    if (mine.status() !== 200 || looksLoggedOut(mine.url())) {
      throw new Error(`auth-failed api=/api/v1/meta/mine/ status=${mine.status()}`);
    }

    await waitRetrieveReady(page);
    await page.waitForTimeout(Math.min(args.settleMs, 5000));

    let explored = [];
    if (args.full) {
      // Tab deep-links from AI-Native RouteQueryTab
      for (const tab of ['origin', 'clustering', 'graph_analysis', 'grep']) {
        try {
          await page.goto(withTab(pageUrl, tab), { waitUntil: 'domcontentloaded', timeout: 60000 });
          await waitRetrieveReady(page);
          await page.waitForTimeout(Math.min(args.settleMs, 4000));
          explored.push(`tab:${tab}`);
        } catch {
          explored.push(`tab:${tab}:skip`);
        }
      }
      const clicked = await exploreRetrievalFeatures(page, { settleMs: Math.min(args.settleMs, 2500) });
      explored = [...explored, ...clicked.map((item) => `ui:${item}`)];
    } else {
      await page.waitForTimeout(args.settleMs);
    }

    const screenshot = path.join(outDir, 'retrieve.png');
    await page.screenshot({ path: screenshot, fullPage: true });

    const files = [];
    for (const [index, record] of records.entries()) {
      const file = recordFileName(record, index);
      const payload = { ...record };
      delete payload.bodyText;
      if (payload.request) delete payload.request.bodyText;
      await writeFile(path.join(responsesDir, file), `${JSON.stringify(payload, null, 2)}\n`, 'utf8');
      files.push({
        id: `${record.method} ${record.pathname}`,
        method: record.method,
        pathname: record.pathname,
        search: record.search,
        status: record.status,
        ok: record.ok,
        file: `responses/${file}`,
      });
    }

    const aiNativeCoverage = buildAiNativeCoverage(records);
    await writeFile(
      path.join(outDir, 'ai-native-coverage.json'),
      `${JSON.stringify(aiNativeCoverage, null, 2)}\n`,
      'utf8',
    );

    const manifest = {
      scene: sceneId(entry),
      interceptReady: false,
      entry: persistEntry(entry),
      capturedAt: new Date().toISOString(),
      capturedOrigin: entry.capturedOrigin,
      baseUrl: PLACEHOLDER,
      baseUrlConfig: path.relative(outDir, mockConfig.file).replaceAll('\\', '/') || '../config.json',
      baseUrlEnv: mockConfig.baseUrlEnv,
      storageStateUsed: true,
      auth: {
        source: 'mcp',
        verified: true,
        api: '/api/v1/meta/mine/',
      },
      explore: explored,
      aiNative: {
        module: 'features/retrieval',
        coverageFile: 'ai-native-coverage.json',
        matched: aiNativeCoverage.matched.length,
        missing: aiNativeCoverage.missing.length,
      },
      counts: {
        records: records.length,
        ok: records.filter((item) => item.ok).length,
        failed: records.filter((item) => !item.ok).length,
      },
      har: 'network.har',
      screenshot: 'retrieve.png',
      records: files,
    };
    await writeFile(path.join(outDir, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`, 'utf8');

    process.stdout.write(
      `${JSON.stringify(
        {
          ok: true,
          scene: manifest.scene,
          outDir,
          pageHost: originOf(openedUrl),
          resolvedBaseUrl: baseUrl,
          counts: manifest.counts,
          explore: explored,
          aiNative: manifest.aiNative,
          interceptReady: false,
        },
        null,
        2,
      )}\n`,
    );
  } finally {
    await context.close().catch(() => {});
    await browser.close().catch(() => {});
  }

  if (existsSync(harPath) && entry.capturedOrigin) {
    const har = await readFile(harPath, 'utf8');
    await writeFile(harPath, rewriteOriginText(har, entry.capturedOrigin), 'utf8');
  }
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
