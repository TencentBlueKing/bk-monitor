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
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { PLACEHOLDER, applyBaseUrl } from './mock-base-url.mjs';
import { WEB, GLOBAL_SMOKE_DIR, MOCK_ROOT } from './context.mjs';

export const DEFAULT_STORAGE = path.join(WEB, '.aafe/e2e/auth/mcp-local.json');

export const API_PREFIXES = [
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
  '/pattern',
  '/report',
  '/notice/',
];

export const SKIP_PATH =
  /hot-update|__webpack|sockjs|favicon|\.(?:js|css|map|png|jpe?g|gif|svg|ico|woff2?|ttf|eot)(?:\?|$)/i;
export const SENSITIVE_HEADER = /^(cookie|set-cookie|authorization|x-csrftoken)$/i;
export const SKIP_TAP =
  /删除|停用|清空|下发|提交|确认|注销|销毁|启用|新建|创建|保存|remove|delete|destroy|disable|enable|create|save|submit/i;

export function parseSeedUrl(pageUrl) {
  const parsed = new URL(pageUrl);
  const hash = parsed.hash || '';
  const hashPath = hash.replace(/^#/, '');
  const [rawPath, rawQuery = ''] = hashPath.split('?');
  const query = Object.fromEntries(new URLSearchParams(rawQuery));
  const pathName = rawPath || parsed.pathname;
  const indexSetId = (pathName.match(/\/retrieve\/([^/?#]+)/) || [])[1] || query.indexId || '';
  return {
    origin: parsed.origin,
    path: pathName,
    query,
    indexSetId: String(indexSetId || ''),
    spaceUid: String(query.spaceUid || ''),
    bizId: String(query.bizId || query.bkBizId || ''),
  };
}

export function buildHashUrl(origin, routePath, query = {}) {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value == null || value === '') continue;
    params.set(key, String(value));
  }
  const q = params.toString();
  const normalized = routePath.startsWith('/') ? routePath : `/${routePath}`;
  return `${origin.replace(/\/+$/, '')}/#${normalized}${q ? `?${q}` : ''}`;
}

export function seedQuery(seed, extra = {}) {
  return {
    spaceUid: seed.spaceUid,
    bizId: seed.bizId,
    ...(seed.indexSetId ? { indexId: seed.indexSetId } : {}),
    ...extra,
  };
}

export function isApiRequest(url, resourceType, prefixes = API_PREFIXES) {
  if (resourceType && !['xhr', 'fetch'].includes(resourceType)) return false;
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  if (SKIP_PATH.test(parsed.pathname)) return false;
  return prefixes.some((prefix) => parsed.pathname.startsWith(prefix) || parsed.pathname.includes(prefix));
}

export function sanitizeHeaders(headers = {}) {
  const out = {};
  for (const [key, value] of Object.entries(headers)) {
    if (SENSITIVE_HEADER.test(key)) continue;
    out[key] = value;
  }
  return out;
}

export function safeSegment(value) {
  return (
    String(value || '')
      .replace(/^\/+|\/+$/g, '')
      .replace(/[^A-Za-z0-9._-]+/g, '_')
      .replace(/_+/g, '_')
      .slice(0, 120) || 'root'
  );
}

export function shortHash(value) {
  return createHash('sha1').update(String(value || '')).digest('hex').slice(0, 8);
}

export function recordFileName(record, index) {
  const seq = String(index + 1).padStart(3, '0');
  const bodyKey = record.request?.bodyText || record.search || '';
  return `${seq}-${record.method}-${safeSegment(record.pathname)}-${shortHash(bodyKey)}.json`;
}

export function looksLoggedOut(url) {
  return /(?:^|[/#?])(?:login|signin|sign-in|sso|cas|oauth|auth|passport)(?:[/?#]|$)/i.test(String(url || ''));
}

export async function readResponseBody(response) {
  const contentType = String(response.headers()['content-type'] || '');
  try {
    if (contentType.includes('application/json') || contentType.includes('+json')) {
      const text = await response.text();
      try {
        return { body: JSON.parse(text), bodyText: text };
      } catch {
        return { body: text, bodyText: text };
      }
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

export async function captureRecord(response) {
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
    headers: applyBaseUrl(sanitizeHeaders(response.headers()), {
      fromOrigin: capturedOrigin,
      mode: 'placeholder',
    }),
    request: {
      headers: applyBaseUrl(sanitizeHeaders(request.headers()), {
        fromOrigin: capturedOrigin,
        mode: 'placeholder',
      }),
      body: requestBody,
      bodyText: requestBodyText,
    },
    body,
    bodyText,
    capturedAt: new Date().toISOString(),
  };
}

export function attachCaptureListener(page, records, prefixes = API_PREFIXES) {
  page.on('response', async (response) => {
    try {
      const request = response.request();
      if (!isApiRequest(response.url(), request.resourceType(), prefixes)) return;
      const record = await captureRecord(response);
      if (record) records.push(record);
    } catch {
      // ignore canceled / opaque
    }
  });
}

export async function assertAuth(page, pageUrl) {
  const openedUrl = page.url();
  if (looksLoggedOut(openedUrl)) {
    throw new Error(`login-redirect pageUrl-host=${openedUrl}`);
  }
  const mine = await page.request.get(new URL('/api/v1/meta/mine/', pageUrl).href, { timeout: 20000 });
  if (mine.status() !== 200 || looksLoggedOut(mine.url())) {
    throw new Error(`auth-failed api=/api/v1/meta/mine/ status=${mine.status()}`);
  }
}

export function dedupeRecords(records) {
  const map = new Map();
  for (const record of records) {
    const key = `${record.method}:${record.pathname}`;
    const prev = map.get(key);
    const size = JSON.stringify(record.body ?? null).length;
    if (!prev || size >= prev._size) {
      map.set(key, { ...record, _size: size });
    }
  }
  return [...map.values()].map(({ _size, ...rest }) => rest);
}

export async function writeRecords(dir, records) {
  await mkdir(dir, { recursive: true });
  const files = [];
  for (const [index, record] of records.entries()) {
    const file = recordFileName(record, index);
    const payload = { ...record };
    delete payload.bodyText;
    if (payload.request) delete payload.request.bodyText;
    await writeFile(path.join(dir, file), `${JSON.stringify(payload, null, 2)}\n`, 'utf8');
    files.push({
      id: `${record.method} ${record.pathname}`,
      method: record.method,
      pathname: record.pathname,
      search: record.search,
      status: record.status,
      ok: record.ok,
      file: path.basename(file),
    });
  }
  return files;
}

export function resolveDefaultResponseOutDir(cliOut) {
  if (cliOut) return path.isAbsolute(cliOut) ? cliOut : path.resolve(WEB, cliOut);
  if (GLOBAL_SMOKE_DIR) return path.join(GLOBAL_SMOKE_DIR, 'response');
  if (MOCK_ROOT) return MOCK_ROOT;
  throw new Error('out dir unresolved: configure e2e.localMock.dataRoot or pass --out=');
}

export function resolveMirrorMockDir() {
  return MOCK_ROOT || null;
}

export async function clickSafeTexts(page, texts, { settleMs = 1500, visited } = {}) {
  const log = visited || [];
  for (const text of texts) {
    const loc = page.getByText(text, { exact: true }).first();
    if (!(await loc.count().catch(() => 0))) continue;
    const label = (await loc.innerText().catch(() => text)).trim();
    if (SKIP_TAP.test(label)) continue;
    try {
      await loc.click({ timeout: 2500 });
      log.push(text);
      await page.waitForTimeout(settleMs);
      return true;
    } catch {
      // continue
    }
  }
  return false;
}

export async function clickFirstSafe(page, selectors, { settleMs = 1500, label = 'click', visited } = {}) {
  const log = visited || [];
  for (const selector of selectors) {
    const loc = page.locator(selector).first();
    if (!(await loc.count().catch(() => 0))) continue;
    const text = ((await loc.innerText().catch(() => '')) || '').trim();
    if (text && SKIP_TAP.test(text)) continue;
    try {
      await loc.click({ timeout: 2500 });
      log.push(`${label}:${selector}`);
      await page.waitForTimeout(settleMs);
      return true;
    } catch {
      // continue
    }
  }
  return false;
}

export function ensureStorageState(storageState) {
  const file = path.isAbsolute(storageState) ? storageState : path.resolve(WEB, storageState);
  if (!existsSync(file)) throw new Error(`storageState missing: ${file}`);
  return file;
}
