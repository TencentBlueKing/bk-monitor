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

import { readFile, readdir } from 'node:fs/promises';
import path from 'node:path';

import { WEB } from './context.mjs';

const AI_NATIVE_ROOT = path.join(WEB, 'packages/web-v3/ai-native');
const SRC_ROOT = path.join(WEB, 'packages/web-v3/src');

const WRITE_URL =
  /\/(?:create|add|update|edit|delete|remove|destroy|enable|disable|start|stop|submit|save|upload|download|export|import)(?:\/|$)/i;

/** Static list routes preferred for first navigation (no dynamic params). */
const LIST_ROUTE_PRIORITY = [
  '/manage/log-collection/collection-item',
  '/manage/log-collection/log-index-set',
  '/manage/clean-list',
  '/manage/archive-repository',
  '/manage/archive-restore',
  '/manage/extract-package',
  '/manage/log-extract-task',
  '/manage/cluster-config',
  '/manage/custom-report',
  '/manage/es-collection',
  '/manage/bk-data-collection',
  '/manage/data-link-config',
  '/client-log-search',
  '/template-manage',
  '/external-auth',
  '/data_id',
];

function urlTemplateToPattern(urlTemplate) {
  const raw = String(urlTemplate || '').trim();
  if (!raw) return null;
  // Service templates omit runtime /api/v1 prefix; match both forms.
  let pathname = raw.split('?')[0];
  pathname = pathname.replace(/^\/api\/v\d+/, '');
  pathname = pathname.replace(/\/+$/, '/') || '/';
  if (!pathname.startsWith('/')) pathname = `/${pathname}`;
  const escaped = pathname
    .replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    .replace(/:[A-Za-z0-9_]+/g, '[^/]+');
  return new RegExp(`^(?:\\/api\\/v\\d+)?${escaped}?$`);
}

function extractServiceUrls(source) {
  const urls = [];
  const re = /\burl\s*:\s*(['"`])([^'"`]+)\1/g;
  let match;
  while ((match = re.exec(source))) {
    urls.push(match[2].trim());
  }
  return urls;
}

function routeNavigable(routePath) {
  if (!routePath) return false;
  if (routePath === '*' || routePath === '/*') return false;
  // Skip destructive / write flows
  if (/\/(?:add|create|edit|start|stop|field|storage|masking)(?:\/|$)/.test(routePath)) return false;
  return true;
}

function resolveRoutePath(routePath, seed) {
  let resolved = String(routePath || '');
  if (resolved.includes(':indexId')) {
    resolved = resolved.replace(':indexId?', seed.indexSetId || '').replace(':indexId', seed.indexSetId || '');
  }
  // Drop unresolved optional params
  resolved = resolved.replace(/\/:[A-Za-z0-9_]+\?/g, '');
  // Keep unresolved required params marked
  return resolved.replace(/\/+/g, '/').replace(/\/$/, '') || '/';
}

function hasUnresolvedParam(routePath) {
  return /:[A-Za-z0-9_]+/.test(routePath);
}

export async function buildAiNativeCatalog({ seed } = {}) {
  const modulesIndex = JSON.parse(await readFile(path.join(AI_NATIVE_ROOT, 'modules.json'), 'utf8'));
  const routes = JSON.parse(await readFile(path.join(AI_NATIVE_ROOT, 'routes.json'), 'utf8'));

  const modules = [];
  const apiTemplates = [];

  for (const item of modulesIndex) {
    const descriptorPath = path.join(AI_NATIVE_ROOT, item.descriptor.replace(/^ai-native\//, ''));
    let descriptor;
    try {
      descriptor = JSON.parse(await readFile(descriptorPath, 'utf8'));
    } catch {
      modules.push({ id: item.id, error: `missing:${item.descriptor}`, services: [], apis: [] });
      continue;
    }
    const services = Array.isArray(descriptor.services) ? descriptor.services : [];
    const apis = [];
    for (const serviceRel of services) {
      const servicePath = path.join(SRC_ROOT, serviceRel);
      let source = '';
      try {
        source = await readFile(servicePath, 'utf8');
      } catch {
        continue;
      }
      for (const url of extractServiceUrls(source)) {
        const pattern = urlTemplateToPattern(url);
        if (!pattern) continue;
        const api = {
          moduleId: descriptor.id,
          service: serviceRel,
          url,
          patternSource: pattern.source,
          writeLike: WRITE_URL.test(url),
        };
        apis.push(api);
        apiTemplates.push(api);
      }
    }
    modules.push({
      id: descriptor.id,
      purpose: descriptor.purpose || '',
      root: descriptor.root || '',
      entryPoints: descriptor.entryPoints || [],
      services,
      apiCount: apis.length,
      apis,
    });
  }

  const navigableRoutes = [];
  for (const route of routes) {
    const rawPath = route.path || route.localPath || '';
    if (!routeNavigable(rawPath)) continue;
    const resolved = resolveRoutePath(rawPath, seed || {});
    const unresolved = hasUnresolvedParam(resolved);
    navigableRoutes.push({
      name: route.name || '',
      path: rawPath,
      resolvedPath: resolved,
      unresolved,
      listPreferred: LIST_ROUTE_PRIORITY.includes(rawPath.replace(/\/:[^/]+/g, '').replace(/\/$/, '')),
      component: route.component || '',
    });
  }

  // Prefer list routes first, then static paths, then parameterized
  navigableRoutes.sort((a, b) => {
    const score = (r) => (r.listPreferred ? 0 : r.unresolved ? 2 : 1);
    return score(a) - score(b) || a.resolvedPath.localeCompare(b.resolvedPath);
  });

  return {
    generatedAt: new Date().toISOString(),
    aiNativeRoot: path.relative(WEB, AI_NATIVE_ROOT),
    moduleCount: modules.length,
    routeCount: navigableRoutes.length,
    apiTemplateCount: apiTemplates.length,
    modules,
    routes: navigableRoutes,
    apiTemplates,
    listRoutePriority: LIST_ROUTE_PRIORITY,
  };
}

export function matchCoverage(catalog, records) {
  const pathnames = records.map((item) => item.pathname || '');
  const byModule = {};
  for (const mod of catalog.modules) {
    if (!mod.apis?.length) continue;
    const matched = [];
    const missing = [];
    const blocked = [];
    for (const api of mod.apis) {
      let pattern;
      try {
        pattern = new RegExp(api.patternSource);
      } catch {
        missing.push({ id: api.url, reason: 'bad-pattern' });
        continue;
      }
      const hit = pathnames.find((pathname) => pattern.test(pathname));
      if (hit) matched.push({ url: api.url, pathname: hit });
      else if (api.writeLike) blocked.push({ url: api.url, reason: 'write-like-skipped' });
      else missing.push({ url: api.url });
    }
    byModule[mod.id] = {
      matched,
      missing,
      blocked,
      matchedCount: matched.length,
      missingCount: missing.length,
      blockedCount: blocked.length,
      apiCount: mod.apis.length,
    };
  }
  return {
    generatedAt: new Date().toISOString(),
    modules: byModule,
    uniquePathnames: [...new Set(pathnames)].sort(),
    recordCount: records.length,
  };
}

export async function listServiceFilesUnder(featureRoot) {
  const abs = path.join(SRC_ROOT, featureRoot);
  try {
    const entries = await readdir(abs, { withFileTypes: true });
    return entries.filter((e) => e.isFile() && e.name.endsWith('.ts')).map((e) => path.join(featureRoot, e.name));
  } catch {
    return [];
  }
}
