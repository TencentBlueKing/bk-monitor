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

import { existsSync } from 'node:fs';
import { readdir, readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';

import {
  PLACEHOLDER,
  buildEntryUrl,
  loadMockConfig,
  normalizeBaseUrl,
  toAbsoluteUrl,
} from './mock-base-url.mjs';

import { WEB, MOCK_ROOT } from './context.mjs';

const require = createRequire(import.meta.url);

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

const EMPTY_OK = { result: true, data: {}, code: 0, message: '' };

export function loadE2eSettings(webRoot = WEB) {
  // Prefer V2 webpack e2e settings (127.0.0.1:8011). AAFE cjs needs e2e.devServer.url.
  const candidates = [
    path.join(webRoot, 'packages/web-v2/local.settings.e2e.js'),
    path.join(webRoot, 'local.settings.e2e.js'),
    path.join(webRoot, 'packages/web-v2/local.settings.e2e.aafe.cjs'),
    path.join(webRoot, 'local.settings.e2e.aafe.cjs'),
  ];
  const errors = [];
  for (const file of candidates) {
    if (!existsSync(file)) continue;
    try {
      const settings = require(file);
      const host = settings.host || process.env.AAFE_E2E_HOST || '127.0.0.1';
      const port = Number(settings.port || 8011);
      return {
        host,
        port,
        baseUrl: `http://${host}:${port}`,
        devProxyUrl: settings.devProxyUrl || '',
        file,
      };
    } catch (error) {
      errors.push(`${file}: ${error instanceof Error ? error.message : String(error)}`);
    }
  }
  throw new Error(
    [
      `local.settings.e2e(.aafe).js/cjs not loadable under ${webRoot}`,
      'Create packages/web-v2/local.settings.e2e.js or set BKLOG_MOCK_BASE_URL / AAFE_E2E_DEV_URL',
      ...errors,
    ].join('\n'),
  );
}

export function resolveE2eMockBaseUrl({ cliBaseUrl, env = process.env, config } = {}) {
  const e2e = loadE2eSettings();
  const envKey = config?.baseUrlEnv || 'BKLOG_MOCK_BASE_URL';
  return (
    normalizeBaseUrl(cliBaseUrl) ||
    normalizeBaseUrl(env[envKey]) ||
    e2e.baseUrl ||
    normalizeBaseUrl(config?.baseUrl)
  );
}

export function isApiUrl(url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return false;
  }
  return API_PREFIXES.some((prefix) => parsed.pathname.startsWith(prefix) || parsed.pathname.includes(prefix));
}

export function matchMockRecord(records, method, url) {
  let parsed;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  const methodName = String(method || 'GET').toUpperCase();
  const same = records.filter((item) => item.method === methodName && item.pathname === parsed.pathname);
  if (!same.length) return null;
  return same.find((item) => (item.search || '') === parsed.search) || same[same.length - 1];
}

export function serializeMockBody(body) {
  if (body == null) return JSON.stringify(EMPTY_OK);
  if (typeof body === 'string') return body;
  return JSON.stringify(body);
}

export async function loadMockScene({ scene = 'retrieve-default', baseUrl = '' } = {}) {
  const config = await loadMockConfig();
  const resolvedBaseUrl = normalizeBaseUrl(baseUrl) || resolveE2eMockBaseUrl({ config });
  const sceneDir = path.isAbsolute(scene) ? scene : path.join(MOCK_ROOT, scene);
  const manifestPath = path.join(sceneDir, 'manifest.json');
  if (!existsSync(manifestPath)) {
    throw new Error(`mock scene missing: ${sceneDir}`);
  }
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const records = [];
  const listed = Array.isArray(manifest.records) ? manifest.records : [];
  if (listed.length) {
    for (const item of listed) {
      const file = path.join(sceneDir, item.file);
      if (!existsSync(file)) continue;
      records.push(JSON.parse(await readFile(file, 'utf8')));
    }
  } else {
    // Older captures only drop JSON under responses/ without listing them in
    // manifest.records. Scan that directory so scenes stay loadable.
    const responsesDir = path.join(sceneDir, 'responses');
    if (existsSync(responsesDir)) {
      const files = (await readdir(responsesDir)).filter((name) => name.endsWith('.json')).sort();
      for (const name of files) {
        records.push(JSON.parse(await readFile(path.join(responsesDir, name), 'utf8')));
      }
    }
  }
  const entryUrl = toAbsoluteUrl(buildEntryUrl(manifest.entry, resolvedBaseUrl, 'relative'), resolvedBaseUrl);
  return {
    scene: manifest.scene || scene,
    sceneDir,
    manifest,
    records,
    baseUrl: resolvedBaseUrl,
    entryUrl,
    placeholder: PLACEHOLDER,
  };
}

export async function installMockRoutes(page, scene) {
  await page.route((url) => isApiUrl(String(url)), async (route) => {
    const request = route.request();
    const record = matchMockRecord(scene.records, request.method(), request.url());
    if (!record) {
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(EMPTY_OK),
      });
      return;
    }
    const contentType = record.headers?.['content-type'] || 'application/json';
    await route.fulfill({
      status: record.status || 200,
      contentType,
      headers: {
        'access-control-allow-origin': scene.baseUrl,
        'access-control-allow-credentials': 'true',
      },
      body: serializeMockBody(record.body),
    });
  });
}
