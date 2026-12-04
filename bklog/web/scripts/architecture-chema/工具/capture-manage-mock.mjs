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
import { fileURLToPath } from 'node:url';

import { chromium } from 'playwright';

import {
  PLACEHOLDER,
  applyBaseUrl,
  loadMockConfig,
  originOf,
  resolveBaseUrl,
  rewriteOriginText,
  toAbsoluteUrl,
} from './mock-base-url.mjs';
import { listYamlCases } from './select-mock-cases.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const DEFAULT_SCENE = 'manage-log-collection';
const DEFAULT_STORAGE = path.join(WEB, '.aafe/e2e/auth/mcp-local.json');
const DEFAULT_QUERY = {
  bizId: process.env.BKLOG_CAPTURE_BIZ_ID || '',
  spaceUid: process.env.BKLOG_CAPTURE_SPACE_UID || '',
};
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
  '/collectors',
  '/collector',
  '/archive',
  '/extract',
  '/clean',
  '/desensitize',
];
const SKIP_PATH = /hot-update|__webpack|sockjs|favicon|\.(?:js|css|map|png|jpe?g|gif|svg|ico|woff2?|ttf|eot)(?:\?|$)/i;
const SENSITIVE_HEADER = /^(cookie|set-cookie|authorization|x-csrftoken)$/i;
const SKIP_TAP = /删除|停用|停用|清空|下发|提交|确认|注销|销毁|remove|delete|destroy|disable/i;
const READY_SELECTORS = ['.manage-container', '.bk-log-navigation', '.biz-menu-select', '.v2-log-collection-main'];

function usage() {
  return `Usage:
  node .docs/architecture-chema/工具/capture-manage-mock.mjs [--url=<manage-url>] [--base-url=<origin>] [--out=<dir>] [--storage-state=<file>] [--headed]

  按 cases 里全部 /manage 与 /template-manage 入口采集 API，query 使用地址上的 bizId/spaceUid。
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
    settleMs: 2500,
  };
  for (const arg of argv) {
    if (arg === '--help' || arg === '-h') out.help = true;
    else if (arg === '--headed') out.headed = true;
    else if (arg.startsWith('--url=')) out.url = arg.slice('--url='.length);
    else if (arg.startsWith('--base-url=')) out.baseUrl = arg.slice('--base-url='.length);
    else if (arg.startsWith('--out=')) out.outDir = arg.slice('--out='.length);
    else if (arg.startsWith('--storage-state=')) out.storageState = arg.slice('--storage-state='.length);
    else if (arg.startsWith('--settle-ms=')) out.settleMs = Number(arg.slice('--settle-ms='.length)) || out.settleMs;
  }
  return out;
}

function parseSeedUrl(pageUrl, fallbackQuery = DEFAULT_QUERY) {
  const parsed = new URL(pageUrl);
  const hash = parsed.hash || '';
  const hashPath = hash.replace(/^#/, '');
  const [rawPath, rawQuery = ''] = hashPath.split('?');
  const query = { ...fallbackQuery, ...Object.fromEntries(new URLSearchParams(rawQuery)) };
  return {
    path: rawPath || '/manage/log-collection/collection-item/list',
    query,
    spaceUid: query.spaceUid || fallbackQuery.spaceUid,
    bizId: query.bizId || fallbackQuery.bizId,
    capturedOrigin: parsed.origin,
  };
}

function buildPageUrl(origin, entryPath, query) {
  const [pathname, extra = ''] = String(entryPath || '').split('?');
  const merged = new URLSearchParams(extra);
  for (const [key, value] of Object.entries(query || {})) {
    if (value && !merged.get(key)) merged.set(key, value);
  }
  const search = merged.toString();
  return `${origin.replace(/\/+$/, '')}/#${pathname}${search ? `?${search}` : ''}`;
}

function isManageEntry(entryPath) {
  const raw = String(entryPath || '');
  return raw.includes('/manage') || raw === '/template-manage' || raw.startsWith('/template-manage');
}

function collectEntryPlans(cases) {
  const map = new Map();
  for (const item of cases) {
    const entryPath = item.entry?.path;
    if (!isManageEntry(entryPath)) continue;
    if (!map.has(entryPath)) {
      map.set(entryPath, {
        path: entryPath,
        caseIds: [],
        waits: new Set(READY_SELECTORS),
        taps: new Set(),
      });
    }
    const plan = map.get(entryPath);
    plan.caseIds.push(item.id);
    for (const step of item.steps || []) {
      if (step.action === 'wait' && step.target === 'visible' && step.value) plan.waits.add(step.value);
      if (step.action === 'tap' && step.target && !SKIP_TAP.test(step.target)) plan.taps.add(step.target);
    }
  }
  return [...map.values()].sort((a, b) => a.path.localeCompare(b.path));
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
  return (
    String(value || '')
      .replace(/^\/+|\/+$/g, '')
      .replace(/[^A-Za-z0-9._-]+/g, '_')
      .replace(/_+/g, '_')
      .slice(0, 120) || 'root'
  );
}

function shortHash(value) {
  return createHash('sha1').update(String(value || '')).digest('hex').slice(0, 8);
}

function recordKey(record) {
  return [record.method, record.pathname, record.search, record.request?.bodyText || ''].join('\n');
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

async function waitAnyVisible(page, selectors, timeoutMs) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    for (const selector of selectors) {
      if (await page.locator(selector).first().isVisible().catch(() => false)) return selector;
    }
    await page.waitForTimeout(300);
  }
  return '';
}

async function explorePage(page, plan, settleMs) {
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  await waitAnyVisible(page, [...plan.waits], 20000);
  let clicked = 0;
  for (const selector of plan.taps) {
    if (clicked >= 6) break;
    const locator = page.locator(selector).filter({ visible: true }).first();
    if (!(await locator.isVisible().catch(() => false))) continue;
    await locator.click({ timeout: 1500 }).catch(() => null);
    clicked += 1;
    await page.waitForTimeout(400);
  }
  await page.waitForTimeout(settleMs);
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
  if (!args.url && (!DEFAULT_QUERY.bizId || !DEFAULT_QUERY.spaceUid)) {
    throw new Error('target URL missing: pass --url or set BKLOG_CAPTURE_BIZ_ID and BKLOG_CAPTURE_SPACE_UID');
  }
  const pageUrl =
    args.url ||
    toAbsoluteUrl(
      `/#/manage/log-collection/collection-item/list?bizId=${DEFAULT_QUERY.bizId}&spaceUid=${DEFAULT_QUERY.spaceUid}`,
      baseUrl,
    );
  const seed = parseSeedUrl(pageUrl);
  const origin = seed.capturedOrigin || baseUrl;
  const outDir = args.outDir
    ? path.isAbsolute(args.outDir)
      ? args.outDir
      : path.resolve(WEB, args.outDir)
    : path.join(ARCH, 'mock', DEFAULT_SCENE);
  const responsesDir = path.join(outDir, 'responses');
  const harPath = path.join(outDir, 'network.har');
  const storageState = path.isAbsolute(args.storageState)
    ? args.storageState
    : path.resolve(WEB, args.storageState);

  const allCases = await listYamlCases();
  const plans = collectEntryPlans(allCases);
  if (!plans.length) throw new Error('no manage cases found under .docs/architecture-chema/cases');

  const token = process.env.BKLOG_CAPTURE_TOKEN || '';
  const contextOptions = {
    recordHar: {
      path: harPath,
      mode: 'minimal',
      content: 'embed',
      urlFilter:
        /\/(?:api|search|field|clustering|bizs|databus|share|index_set|alert|rest|query-api|apm|fta|weixin|version_log|calendars|favorite|collectors?|archive|extract|clean|desensitize)\//,
    },
  };
  if (!token && !existsSync(storageState)) {
    throw new Error(`storageState missing: ${storageState}`);
  }
  if (!token && existsSync(storageState)) contextOptions.storageState = storageState;

  await rm(outDir, { recursive: true, force: true });
  await mkdir(responsesDir, { recursive: true });

  const records = [];
  const seen = new Set();
  const pageVisits = [];
  const browser = await chromium.launch({ headless: !args.headed });
  const context = await browser.newContext(contextOptions);
  if (token) {
    await context.addCookies([{ name: 'bk_token', value: token, url: origin }]);
  }
  const page = await context.newPage();

  page.on('response', async (response) => {
    try {
      const request = response.request();
      if (!isApiRequest(response.url(), request.resourceType())) return;
      const record = await captureRecord(response);
      if (!record) return;
      const key = recordKey(record);
      if (seen.has(key)) return;
      seen.add(key);
      records.push(record);
    } catch {
      // ignore failed body reads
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

    for (const plan of plans) {
      const url = buildPageUrl(origin, plan.path, seed.query);
      const started = records.length;
      await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 60000 });
      if (looksLoggedOut(page.url())) {
        throw new Error(`login-redirect entry=${plan.path}`);
      }
      await explorePage(page, plan, args.settleMs);
      const screenshotName = `${safeSegment(plan.path)}.png`;
      await page.screenshot({ path: path.join(outDir, screenshotName), fullPage: true }).catch(() => null);
      pageVisits.push({
        path: plan.path,
        url,
        cases: plan.caseIds.length,
        caseIds: plan.caseIds,
        records: records.length - started,
        screenshot: screenshotName,
      });
      process.stdout.write(`${plan.path} cases=${plan.caseIds.length} apis=+${records.length - started} total=${records.length}\n`);
    }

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

    const manifest = {
      scene: DEFAULT_SCENE,
      interceptReady: true,
      entry: {
        url: `${PLACEHOLDER}/#${seed.path}?${new URLSearchParams(seed.query).toString()}`,
        origin: PLACEHOLDER,
        path: seed.path,
        query: seed.query,
        spaceUid: seed.spaceUid,
        bizId: seed.bizId,
      },
      capturedAt: new Date().toISOString(),
      capturedOrigin: seed.capturedOrigin,
      baseUrl: PLACEHOLDER,
      baseUrlConfig: path.relative(outDir, mockConfig.file).replaceAll('\\', '/') || '../config.json',
      baseUrlEnv: mockConfig.baseUrlEnv,
      storageStateUsed: true,
      auth: {
        source: token ? 'mcp' : 'storageState',
        verified: true,
        api: '/api/v1/meta/mine/',
      },
      coverage: {
        caseDir: '.docs/architecture-chema/cases',
        cases: plans.reduce((sum, item) => sum + item.caseIds.length, 0),
        entries: pageVisits.length,
        pages: pageVisits,
      },
      counts: {
        records: records.length,
        ok: records.filter((item) => item.ok).length,
        failed: records.filter((item) => !item.ok).length,
      },
      har: 'network.har',
      screenshot: `${safeSegment(seed.path)}.png`,
      records: files,
    };
    await writeFile(path.join(outDir, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`, 'utf8');

    process.stdout.write(
      `${JSON.stringify(
        {
          ok: true,
          scene: manifest.scene,
          outDir: path.relative(WEB, outDir),
          pageHost: originOf(openedUrl),
          resolvedBaseUrl: origin,
          coverage: { cases: manifest.coverage.cases, entries: manifest.coverage.entries },
          counts: manifest.counts,
          interceptReady: true,
        },
        null,
        2,
      )}\n`,
    );
  } finally {
    await context.close().catch(() => {});
    await browser.close().catch(() => {});
  }

  if (existsSync(harPath) && seed.capturedOrigin) {
    const har = await readFile(harPath, 'utf8');
    await writeFile(harPath, rewriteOriginText(har, seed.capturedOrigin), 'utf8');
  }
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`);
  process.exitCode = 1;
});
