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

import { cp, mkdir, rm, writeFile } from 'node:fs/promises';
import path from 'node:path';

import { chromium } from 'playwright';

import { PLACEHOLDER, loadMockConfig, resolveBaseUrl } from './mock-base-url.mjs';
import { WEB } from './context.mjs';
import { buildAiNativeCatalog, matchCoverage } from './ai-native-catalog.mjs';
import {
  DEFAULT_STORAGE,
  assertAuth,
  buildHashUrl,
  captureRecord,
  dedupeRecords,
  ensureStorageState,
  isApiRequest,
  parseSeedUrl,
  resolveDefaultResponseOutDir,
  resolveMirrorMockDir,
  seedQuery,
  writeRecords,
} from './capture-shared.mjs';
import { exploreRetrieval, waitRetrieveReady } from './explorers/retrieval.mjs';
import { exploreManage } from './explorers/manage.mjs';
import { exploreOther } from './explorers/other.mjs';

function usage() {
  return `Usage:
  node packages/e2e-skills/lib/mock-runner/capture-ai-native-mock.mjs \\
    --url=<seed-retrieve-url> [--base-url=<origin>] [--out=<dir>] [--storage-state=<file>] [--headed] [--full]

  Seed URL supplies spaceUid/bizId/indexId/base. Capture walks AI-Native modules+routes.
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
    settleMs: 6000,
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

function sceneBucket(routePath) {
  if (!routePath || routePath === '*' || routePath === '/*') return 'misc';
  if (routePath.startsWith('/retrieve')) return 'retrieval';
  if (routePath.startsWith('/manage/log-collection/collection-item')) return 'manage-collection';
  if (routePath.startsWith('/manage/log-collection/log-index-set')) return 'manage-index-sets';
  if (routePath.startsWith('/manage/clean')) return 'manage-cleaning';
  if (routePath.startsWith('/manage/archive')) return 'manage-archive';
  if (routePath.startsWith('/manage/log-extract') || routePath.startsWith('/manage/extract')) {
    return 'manage-extraction';
  }
  if (routePath.startsWith('/manage/cluster')) return 'manage-clusters';
  if (routePath.startsWith('/manage')) return 'manage-other';
  if (routePath.startsWith('/client-log')) return 'client-logs';
  if (routePath.startsWith('/template')) return 'template-manage';
  if (routePath.startsWith('/external-auth')) return 'external-auth';
  if (routePath.startsWith('/data_id')) return 'data-id';
  return routePath.replace(/^\/+/, '').replace(/[/:?&=]+/g, '-').slice(0, 48) || 'misc';
}

async function writeSceneBuckets(outDir, recordsByScene) {
  const scenes = {};
  for (const [scene, records] of Object.entries(recordsByScene)) {
    const deduped = dedupeRecords(records);
    const responsesDir = path.join(outDir, 'scenes', scene, 'responses');
    const files = await writeRecords(responsesDir, deduped);
    scenes[scene] = { count: deduped.length, files: files.length };
  }
  return scenes;
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  if (args.help) {
    process.stdout.write(`${usage()}\n`);
    process.exit(0);
  }
  if (!args.url) throw new Error('required --url=<seed-retrieve-url>');

  const mockConfig = await loadMockConfig();
  const baseUrl = resolveBaseUrl({ cliBaseUrl: args.baseUrl, config: mockConfig });
  const seed = parseSeedUrl(args.url);
  const origin = (args.baseUrl || baseUrl || seed.origin || '').replace(/\/+$/, '');
  if (!origin) throw new Error('baseUrl missing: set --base-url or include origin in --url');

  const outDir = resolveDefaultResponseOutDir(args.outDir);
  const storageState = ensureStorageState(args.storageState);
  const explored = [];
  const records = [];
  const recordsByScene = {};
  let currentScene = 'bootstrap';

  const markScene = (scene) => {
    currentScene = scene || 'misc';
    if (!recordsByScene[currentScene]) recordsByScene[currentScene] = [];
  };
  markScene('bootstrap');

  await rm(outDir, { recursive: true, force: true });
  await mkdir(outDir, { recursive: true });

  const catalog = await buildAiNativeCatalog({ seed });
  await writeFile(path.join(outDir, 'catalog.json'), `${JSON.stringify(catalog, null, 2)}\n`, 'utf8');

  const browser = await chromium.launch({ headless: !args.headed });
  const harPath = path.join(outDir, 'network.har');
  const context = await browser.newContext({
    storageState,
    recordHar: {
      path: harPath,
      mode: 'minimal',
      content: 'embed',
      urlFilter:
        /\/(?:api|search|field|clustering|bizs|databus|share|index_set|alert|rest|query-api|apm|fta|weixin|version_log|calendars|favorite|collectors|archive|extract|clean|pattern|report)\//,
    },
  });
  const page = await context.newPage();

  page.on('response', async (response) => {
    try {
      const request = response.request();
      if (!isApiRequest(response.url(), request.resourceType())) return;
      const record = await captureRecord(response);
      if (!record) return;
      records.push(record);
      if (!recordsByScene[currentScene]) recordsByScene[currentScene] = [];
      recordsByScene[currentScene].push(record);
    } catch {
      // ignore
    }
  });

  try {
    const seedUrl = buildHashUrl(
      origin,
      seed.indexSetId ? `/retrieve/${seed.indexSetId}` : seed.path || '/retrieve',
      seedQuery(seed),
    );
    await page.goto(seedUrl, { waitUntil: 'domcontentloaded', timeout: 60000 });
    await assertAuth(page, seedUrl);
    await waitRetrieveReady(page);
    await page.waitForTimeout(Math.min(args.settleMs, 4000));
    explored.push(`seed:${seedUrl.replace(origin, '')}`);

    if (args.full) {
      markScene('retrieval');
      await exploreRetrieval(page, { origin, seed, settleMs: args.settleMs, visited: explored });

      markScene('manage');
      await exploreManage(page, {
        origin,
        seed,
        settleMs: args.settleMs,
        visited: explored,
        routes: catalog.routes,
      });

      markScene('other');
      await exploreOther(page, {
        origin,
        seed,
        settleMs: args.settleMs,
        visited: explored,
        routes: catalog.routes,
      });

      // Navigate remaining static catalog routes not already covered
      const coveredPrefixes = [
        '/retrieve',
        '/manage/log-collection/collection-item',
        '/manage/log-collection/log-index-set',
        '/manage/clean',
        '/manage/archive',
        '/manage/log-extract',
        '/manage/extract',
        '/manage/cluster',
        '/manage/custom-report',
        '/manage/es-collection',
        '/manage/bk-data',
        '/manage/data-link',
        '/client-log-search',
        '/template-manage',
        '/external-auth',
        '/data_id',
      ];
      for (const route of catalog.routes) {
        if (route.unresolved) continue;
        const p = route.resolvedPath;
        if (coveredPrefixes.some((prefix) => p === prefix || p.startsWith(`${prefix}/`) || p.startsWith(prefix))) {
          continue;
        }
        const scene = sceneBucket(p);
        markScene(scene);
        try {
          await page.goto(buildHashUrl(origin, p, seedQuery(seed)), {
            waitUntil: 'domcontentloaded',
            timeout: 45000,
          });
          await page.waitForTimeout(Math.min(args.settleMs, 2500));
          explored.push(`catalog:route:${p}`);
        } catch (error) {
          explored.push(`catalog:route:${p}:skip:${error?.message || 'error'}`);
        }
      }
    } else {
      await page.waitForTimeout(args.settleMs);
    }

    const deduped = dedupeRecords(records);
    const mergedFiles = await writeRecords(path.join(outDir, 'responses'), deduped);
    const scenes = await writeSceneBuckets(outDir, recordsByScene);

    // Legacy-compatible retrieve scene alias for existing consumers
    if (seed.indexSetId) {
      const retrieveAlias = path.join(outDir, `retrieve-${seed.indexSetId}`);
      await mkdir(retrieveAlias, { recursive: true });
      const retrievalRecords = dedupeRecords(recordsByScene.retrieval || records);
      await writeRecords(path.join(retrieveAlias, 'responses'), retrievalRecords);
      await writeFile(
        path.join(retrieveAlias, 'manifest.json'),
        `${JSON.stringify(
          {
            scene: `retrieve-${seed.indexSetId}`,
            capturedAt: new Date().toISOString(),
            counts: { records: retrievalRecords.length },
          },
          null,
          2,
        )}\n`,
        'utf8',
      );
    }

    const coverage = matchCoverage(catalog, deduped);
    coverage.explored = explored;
    await writeFile(path.join(outDir, 'ai-native-coverage.json'), `${JSON.stringify(coverage, null, 2)}\n`, 'utf8');

    const index = {
      layout: 'flat',
      generatedAt: new Date().toISOString(),
      seed: {
        origin: PLACEHOLDER,
        path: seed.path,
        spaceUid: seed.spaceUid,
        bizId: seed.bizId,
        indexSetId: seed.indexSetId,
      },
      catalog: 'catalog.json',
      coverage: 'ai-native-coverage.json',
      scenes,
      responses: {
        dir: 'responses',
        count: deduped.length,
        files: mergedFiles.length,
      },
      explore: explored,
      counts: {
        records: records.length,
        deduped: deduped.length,
        ok: deduped.filter((item) => item.ok).length,
        failed: deduped.filter((item) => !item.ok).length,
      },
    };
    await writeFile(path.join(outDir, 'index.json'), `${JSON.stringify(index, null, 2)}\n`, 'utf8');
    await writeFile(
      path.join(outDir, 'config.json'),
      `${JSON.stringify(
        {
          baseUrl: PLACEHOLDER,
          capturedOrigin: seed.origin,
          storageState: path.relative(WEB, storageState),
        },
        null,
        2,
      )}\n`,
      'utf8',
    );
    await writeFile(
      path.join(outDir, 'README.md'),
      `# GLOBAL_SMOKE/response (flat)\n\nAI-Native full capture.\n\n- scenes/: per-domain buckets\n- responses/: merged deduped API responses\n- catalog.json / ai-native-coverage.json\n`,
      'utf8',
    );

    const mirror = resolveMirrorMockDir();
    if (mirror) {
      await mkdir(mirror, { recursive: true });
      await cp(outDir, path.join(mirror, 'ai-native-full'), { recursive: true, force: true });
      if (seed.indexSetId) {
        await cp(path.join(outDir, `retrieve-${seed.indexSetId}`), path.join(mirror, `retrieve-${seed.indexSetId}`), {
          recursive: true,
          force: true,
        });
      }
    }

    process.stdout.write(
      `${JSON.stringify(
        {
          ok: true,
          outDir,
          mirror: mirror ? path.join(mirror, 'ai-native-full') : null,
          counts: index.counts,
          scenes: Object.keys(scenes),
          exploreCount: explored.length,
          coverageModules: Object.keys(coverage.modules || {}).length,
        },
        null,
        2,
      )}\n`,
    );
  } finally {
    await context.close().catch(() => {});
    await browser.close().catch(() => {});
  }
}

main().catch((error) => {
  process.stderr.write(`${error instanceof Error ? error.stack || error.message : String(error)}\n`);
  process.exitCode = 1;
});
