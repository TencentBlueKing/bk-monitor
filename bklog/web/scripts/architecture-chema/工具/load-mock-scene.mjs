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
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { mockSource } from '../e2e-source.mjs';
import {
  PLACEHOLDER,
  buildEntryUrl,
  loadMockConfig,
  normalizeBaseUrl,
  toAbsoluteUrl,
} from './mock-base-url.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ARCH = path.resolve(HERE, '..');
const WEB = path.resolve(ARCH, '../..');
const MOCK_ROOT = mockSource();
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
  const settings = require(path.join(webRoot, 'local.settings.e2e.js'));
  const host = settings.host || 'appdev.woa.com';
  const port = Number(settings.port || 8011);
  return {
    host,
    port,
    baseUrl: `http://${host}:${port}`,
    devProxyUrl: settings.devProxyUrl || '',
  };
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

export function resolveSceneDir(root, scene) {
  if (path.isAbsolute(scene)) return scene;
  const direct = path.join(root, scene);
  const nested = path.join(root, 'scenes', scene);
  if (existsSync(path.join(direct, 'manifest.json'))) return direct;
  if (existsSync(path.join(nested, 'manifest.json'))) return nested;
  return direct;
}

export function mockSceneMissingMessage(scene, sceneDir, root = MOCK_ROOT) {
  const name = path.basename(String(scene || sceneDir));
  return [
    `mock scene missing: ${sceneDir}`,
    'Write a desensitized scene outside Git, then rerun.',
    `Expected manifest: ${path.join(root, name, 'manifest.json')}`,
    `or ${path.join(root, 'scenes', name, 'manifest.json')}`,
    `Hint: npm run e2e:capture:manage -- --scene=${name}`,
  ].join('\n');
}

export async function loadMockScene({ scene = 'retrieve-16176', baseUrl = '' } = {}) {
  const config = await loadMockConfig();
  const resolvedBaseUrl = normalizeBaseUrl(baseUrl) || resolveE2eMockBaseUrl({ config });
  const sceneDir = resolveSceneDir(MOCK_ROOT, scene);
  const manifestPath = path.join(sceneDir, 'manifest.json');
  if (!existsSync(manifestPath)) {
    throw new Error(mockSceneMissingMessage(scene, sceneDir));
  }
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const records = [];
  for (const item of manifest.records || []) {
    const file = path.join(sceneDir, item.file);
    if (!existsSync(file)) continue;
    records.push(JSON.parse(await readFile(file, 'utf8')));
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
