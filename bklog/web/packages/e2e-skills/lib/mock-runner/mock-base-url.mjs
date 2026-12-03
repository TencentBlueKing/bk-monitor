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
import { readdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { launchConfig } from '../e2e-launch.mjs';
import {
  caseDocsDir as resolveCaseDocsDir,
  casesDir as resolveCasesDir,
  mockSource as resolveMockSource,
} from '../e2e-source.mjs';
import { MOCK_ROOT } from './context.mjs';

const PLACEHOLDER = '{{baseUrl}}';

export { PLACEHOLDER };

function resolvedMockRoot() {
  return MOCK_ROOT || resolveMockSource();
}

export function normalizeBaseUrl(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  try {
    return new URL(raw).origin;
  } catch {
    return raw.replace(/\/+$/, '');
  }
}

export function originOf(url) {
  try {
    return new URL(url).origin;
  } catch {
    return '';
  }
}

export async function loadMockConfig(configPath) {
  const mockRoot = resolvedMockRoot();
  const defaultConfig = path.join(mockRoot, 'config.json');
  const target = configPath || defaultConfig;
  const file = path.isAbsolute(target) ? target : path.resolve(mockRoot, target);
  const launch = launchConfig();
  const raw = existsSync(file) ? JSON.parse(await readFile(file, 'utf8')) : {};
  return {
    baseUrl: normalizeBaseUrl(raw.baseUrl),
    baseUrlEnv: raw.baseUrlEnv || 'BKLOG_MOCK_BASE_URL',
    defaultScene: launch.defaultScene || raw.defaultScene || 'retrieve-default',
    task: launch.task || raw.task || null,
    scenes: { ...(raw.scenes || {}), ...(launch.scenes || {}) },
    casesDir: resolveCasesDir(),
    caseDocsDir: resolveCaseDocsDir(),
    mockSource: mockRoot,
    file,
  };
}

export function resolveBaseUrl({ cliBaseUrl, env = process.env, config } = {}) {
  const envKey = config?.baseUrlEnv || 'BKLOG_MOCK_BASE_URL';
  return (
    normalizeBaseUrl(cliBaseUrl) ||
    normalizeBaseUrl(env[envKey]) ||
    normalizeBaseUrl(config?.baseUrl) ||
    ''
  );
}

export function toRelativeUrl(url, capturedOrigin = '') {
  const raw = String(url || '');
  if (!raw) return raw;
  const origin = normalizeBaseUrl(capturedOrigin) || originOf(raw);
  if (origin && raw.startsWith(origin)) return raw.slice(origin.length) || '/';
  if (raw.startsWith(PLACEHOLDER)) return raw.slice(PLACEHOLDER.length) || '/';
  try {
    const parsed = new URL(raw);
    return `${parsed.pathname}${parsed.search}${parsed.hash}`;
  } catch {
    return raw;
  }
}

export function toAbsoluteUrl(url, baseUrl) {
  const origin = normalizeBaseUrl(baseUrl);
  const raw = String(url || '');
  if (!raw) return origin || raw;
  if (/^https?:\/\//i.test(raw)) {
    if (!origin) return raw;
    return `${origin}${toRelativeUrl(raw, originOf(raw))}`;
  }
  if (raw.startsWith(PLACEHOLDER)) {
    return origin ? `${origin}${raw.slice(PLACEHOLDER.length) || '/'}` : raw;
  }
  if (!origin) return raw.startsWith('/') ? raw : `/${raw}`;
  return new URL(raw.startsWith('/') ? raw : `/${raw}`, `${origin}/`).href;
}

export function withPlaceholder(url, capturedOrigin = '') {
  const relative = toRelativeUrl(url, capturedOrigin);
  if (!relative) return relative;
  if (relative.startsWith(PLACEHOLDER)) return relative;
  if (relative === '/') return PLACEHOLDER;
  return `${PLACEHOLDER}${relative.startsWith('/') ? relative : `/${relative}`}`;
}

export function isRewritableUrl(value, fromOrigin = '') {
  const raw = String(value || '');
  if (!raw) return false;
  if (raw.startsWith(PLACEHOLDER)) return true;
  if (/^https?:\/\//i.test(raw)) return true;
  const origin = normalizeBaseUrl(fromOrigin);
  return Boolean(origin && raw.startsWith(origin));
}

export function applyBaseUrl(value, { fromOrigin = '', toBaseUrl = '', mode = 'placeholder', key = '' } = {}) {
  if (value == null) return value;
  if (typeof value === 'string') {
    if (!isRewritableUrl(value, fromOrigin)) return value;
    if (mode === 'relative') return toRelativeUrl(value, fromOrigin);
    if (mode === 'absolute') return toAbsoluteUrl(value, toBaseUrl || fromOrigin);
    if (key === 'origin') return PLACEHOLDER;
    return withPlaceholder(value, fromOrigin);
  }
  if (Array.isArray(value)) {
    return value.map((item) => applyBaseUrl(item, { fromOrigin, toBaseUrl, mode }));
  }
  if (typeof value === 'object') {
    const out = {};
    for (const [nextKey, item] of Object.entries(value)) {
      out[nextKey] = applyBaseUrl(item, { fromOrigin, toBaseUrl, mode, key: nextKey });
    }
    return out;
  }
  return value;
}

export function rewriteOriginText(text, fromOrigin, toBaseUrl = PLACEHOLDER) {
  const source = String(text || '');
  const origin = normalizeBaseUrl(fromOrigin);
  const target = String(toBaseUrl || PLACEHOLDER);
  if (!source || !origin) return source;
  let next = source.split(origin).join(target);
  try {
    const host = new URL(origin).host;
    const targetHost = target === PLACEHOLDER ? PLACEHOLDER : new URL(target).host;
    if (host) next = next.split(host).join(targetHost);
  } catch {
    // keep origin-only rewrite
  }
  return next.replace(
    /("name"\s*:\s*"(?:cookie|set-cookie|authorization|x-csrftoken)"\s*,\s*"value"\s*:\s*")([^"]*)(")/gi,
    '$1$3',
  );
}

export async function rewriteSceneToConfigurable(sceneDir, capturedOrigin = '') {
  const manifestPath = path.join(sceneDir, 'manifest.json');
  const responsesDir = path.join(sceneDir, 'responses');
  const harPath = path.join(sceneDir, 'network.har');
  const config = await loadMockConfig();
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  const fromOrigin =
    normalizeBaseUrl(capturedOrigin) ||
    normalizeBaseUrl(manifest.capturedOrigin) ||
    originOf(manifest.entry?.url) ||
    normalizeBaseUrl(manifest.baseUrl) ||
    normalizeBaseUrl(config.baseUrl);

  const entry = {
    path: manifest.entry?.path || '',
    query: manifest.entry?.query || {},
    indexSetId: manifest.entry?.indexSetId || '',
    spaceUid: manifest.entry?.spaceUid || '',
    bizId: manifest.entry?.bizId || '',
  };
  manifest.entry = {
    url: buildEntryUrl(entry),
    origin: PLACEHOLDER,
    path: entry.path,
    query: entry.query,
    indexSetId: entry.indexSetId,
    spaceUid: entry.spaceUid,
    bizId: entry.bizId,
  };
  manifest.capturedOrigin = fromOrigin;
  manifest.baseUrl = PLACEHOLDER;
  manifest.baseUrlConfig = path.relative(sceneDir, config.file).replaceAll('\\', '/') || '../config.json';
  manifest.baseUrlEnv = config.baseUrlEnv;
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`, 'utf8');

  if (existsSync(responsesDir)) {
    const files = await readdir(responsesDir);
    for (const file of files) {
      if (!file.endsWith('.json')) continue;
      const full = path.join(responsesDir, file);
      const record = JSON.parse(await readFile(full, 'utf8'));
      const next = applyBaseUrl(record, { fromOrigin, mode: 'placeholder' });
      if (next.url && /^https?:\/\//i.test(next.url)) {
        next.url = `${next.pathname || ''}${next.search || ''}`;
      }
      if (next.origin && /^https?:\/\//i.test(next.origin)) next.origin = PLACEHOLDER;
      await writeFile(full, `${JSON.stringify(next, null, 2)}\n`, 'utf8');
    }
  }

  if (existsSync(harPath) && fromOrigin) {
    const har = await readFile(harPath, 'utf8');
    await writeFile(harPath, rewriteOriginText(har, fromOrigin), 'utf8');
  }

  return { sceneDir, fromOrigin, baseUrlConfig: manifest.baseUrlConfig };
}

export function buildEntryUrl(entry, baseUrl, mode = 'placeholder') {
  const hashPath = `${entry?.path || '/'}`.startsWith('/') ? entry.path : `/${entry.path || ''}`;
  const search = new URLSearchParams(entry?.query || {}).toString();
  const hash = search ? `${hashPath}?${search}` : hashPath;
  const relative = `/#${hash.startsWith('/') ? hash : `/${hash}`}`;
  if (mode === 'relative') return relative;
  if (mode === 'absolute') return toAbsoluteUrl(relative, baseUrl);
  return `${PLACEHOLDER}${relative}`;
}
