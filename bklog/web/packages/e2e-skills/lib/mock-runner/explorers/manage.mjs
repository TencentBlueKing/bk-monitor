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

import {
  SKIP_TAP,
  buildHashUrl,
  clickFirstSafe,
  clickSafeTexts,
  seedQuery,
} from '../capture-shared.mjs';

const MANAGE_LIST_ROUTES = [
  { id: 'collection', path: '/manage/log-collection/collection-item', detailParam: 'collectorId' },
  { id: 'index-sets', path: '/manage/log-collection/log-index-set', detailParam: 'indexSetId' },
  { id: 'cleaning', path: '/manage/clean-list', detailParam: null },
  { id: 'archive', path: '/manage/archive-repository', detailParam: null },
  { id: 'archive-restore', path: '/manage/archive-restore', detailParam: null },
  { id: 'extraction', path: '/manage/log-extract-task', detailParam: null },
  { id: 'extract-package', path: '/manage/extract-package', detailParam: null },
  { id: 'clusters', path: '/manage/cluster-config', detailParam: null },
  { id: 'custom-report', path: '/manage/custom-report', detailParam: 'collectorId' },
  { id: 'es-collection', path: '/manage/es-collection', detailParam: 'indexSetId' },
  { id: 'bk-data', path: '/manage/bk-data-collection', detailParam: 'indexSetId' },
  { id: 'data-link', path: '/manage/data-link-config', detailParam: null },
];

async function settlePage(page, settleMs) {
  await page.waitForLoadState('domcontentloaded').catch(() => {});
  await Promise.race([
    page.waitForResponse(
      (response) =>
        ['xhr', 'fetch'].includes(response.request().resourceType()) &&
        /\/(?:api|databus|collectors|index_set|clean|archive|extract|pattern)\//.test(response.url()),
      { timeout: 12000 },
    ),
    page.waitForTimeout(Math.min(settleMs, 4000)),
  ]).catch(() => null);
  await page.waitForTimeout(Math.min(settleMs, 1500));
}

async function extractFirstId(page, paramName) {
  const hrefs = await page.locator('a[href*="#/manage"]').evaluateAll((nodes) =>
    nodes.map((n) => n.getAttribute('href') || ''),
  );
  const re = new RegExp(`/${paramName === 'collectorId' ? '(?:manage|detail|edit)' : 'manage'}/(\\d+)`, 'i');
  for (const href of hrefs) {
    const match = String(href).match(re) || String(href).match(/\/(\d+)(?:\?|$)/);
    if (match?.[1]) return match[1];
  }
  // Fallback: first numeric cell text
  const cell = page.locator('td .cell, td a, .bk-table-body td').first();
  if (await cell.count().catch(() => 0)) {
    const text = ((await cell.innerText().catch(() => '')) || '').trim();
    if (/^\d+$/.test(text)) return text;
  }
  return '';
}

async function openFirstDetail(page, origin, seed, listPath, paramName, settleMs, log) {
  if (!paramName) {
    await clickFirstSafe(page, ['tbody tr a', '.bk-table-body tr a', 'tbody tr'], {
      settleMs,
      label: `manage-row:${listPath}`,
      visited: log,
    });
    return;
  }
  const id = await extractFirstId(page, paramName);
  if (!id) {
    log.push(`manage:detail:${paramName}:missing`);
    return;
  }
  let detailPath = listPath;
  if (listPath.includes('collection-item')) {
    detailPath = `/manage/log-collection/collection-item/manage/${id}`;
  } else if (listPath.includes('log-index-set')) {
    detailPath = `/manage/log-collection/log-index-set/manage/${id}`;
  } else if (listPath.includes('custom-report')) {
    detailPath = `/manage/custom-report/detail/${id}`;
  } else if (listPath.includes('es-collection')) {
    detailPath = `/manage/es-collection/manage/${id}`;
  } else if (listPath.includes('bk-data-collection')) {
    detailPath = `/manage/bk-data-collection/manage/${id}`;
  } else {
    detailPath = `${listPath}/manage/${id}`;
  }
  try {
    await page.goto(buildHashUrl(origin, detailPath, seedQuery(seed)), {
      waitUntil: 'domcontentloaded',
      timeout: 60000,
    });
    await settlePage(page, settleMs);
    log.push(`manage:detail:${detailPath}`);
  } catch (error) {
    log.push(`manage:detail:skip:${error?.message || 'error'}`);
  }
}

/**
 * Manage-domain explorer: list pages + shallow detail + safe sidebar taps.
 */
export async function exploreManage(page, { origin, seed, settleMs = 2500, visited, routes } = {}) {
  const log = visited || [];
  const settle = Math.min(settleMs, 2500);

  const targets = MANAGE_LIST_ROUTES.filter((item) => {
    if (!routes?.length) return true;
    return routes.some((r) => (r.resolvedPath || r.path || '').startsWith(item.path));
  });

  for (const target of targets) {
    try {
      await page.goto(buildHashUrl(origin, target.path, seedQuery(seed)), {
        waitUntil: 'domcontentloaded',
        timeout: 60000,
      });
      await settlePage(page, settleMs);
      log.push(`manage:route:${target.path}`);

      // Safe sidebar / tab clicks
      await clickSafeTexts(
        page,
        ['详情', 'Detail', '查看', 'View', '设置', 'Settings', '基础信息', 'Basic'],
        { settleMs: settle, visited: log },
      );

      // Avoid destructive buttons
      const buttons = page.locator('button, .bk-button, a.bk-button');
      const count = Math.min(await buttons.count().catch(() => 0), 8);
      for (let i = 0; i < count; i += 1) {
        const btn = buttons.nth(i);
        const text = ((await btn.innerText().catch(() => '')) || '').trim();
        if (!text || SKIP_TAP.test(text)) continue;
        if (!/详情|查看|刷新|查询|搜索|展开|收起|更多|Detail|View|Refresh|Search|More/i.test(text)) continue;
        try {
          await btn.click({ timeout: 1500 });
          log.push(`manage:btn:${text}`);
          await page.waitForTimeout(settle);
          break;
        } catch {
          // next
        }
      }

      await openFirstDetail(page, origin, seed, target.path, target.detailParam, settleMs, log);
    } catch (error) {
      log.push(`manage:route:${target.path}:skip:${error?.message || 'error'}`);
    }
  }

  return log;
}

export { MANAGE_LIST_ROUTES };
